"""Private linux_namespace_v1 sandbox worker.

This process starts only after `unshare` has created the required namespaces.

It constructs the sandbox filesystem, enters the chroot, changes cwd to the
disposable `/workspace`, sanitizes the environment, and directly execs the
Controller-approved argv without a shell.
"""

from __future__ import annotations

import argparse
import ctypes
import fcntl
import os
import shutil
import socket
import struct
import subprocess
import sys
from pathlib import Path


class _SandboxEnvironmentUnavailable(RuntimeError):
    """Required writable verification environment cannot be constructed."""


def _mount(
    *arguments: str,
) -> None:
    completed = subprocess.run(
        (
            "mount",
            *arguments,
        ),
        check=False,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )

    if completed.returncode != 0:
        message = (
            completed.stderr.strip()
            or completed.stdout.strip()
            or (f"mount failed with exit {completed.returncode}")
        )

        raise RuntimeError(message)


def _copy_runtime_configuration(
    root: Path,
) -> None:
    etc = root / "etc"
    etc.mkdir(
        parents=True,
        exist_ok=True,
    )

    for filename in (
        "ld.so.cache",
        "ld.so.conf",
    ):
        source = Path("/etc") / filename

        if not source.is_file():
            continue

        destination = etc / filename

        shutil.copyfile(
            source,
            destination,
        )

        destination.chmod(0o644)

    source_directory = Path("/etc/ld.so.conf.d")

    if not source_directory.is_dir():
        return

    destination_directory = etc / "ld.so.conf.d"

    shutil.copytree(
        source_directory,
        destination_directory,
        symlinks=True,
        copy_function=(shutil.copyfile),
        dirs_exist_ok=True,
    )


def _write_sandbox_name_service_configuration(
    root: Path,
) -> None:
    """Write deterministic local-only localhost resolution for the chroot."""

    etc = root / "etc"
    etc.mkdir(
        parents=True,
        exist_ok=True,
    )

    (etc / "hosts").write_text(
        "127.0.0.1 localhost\n"
        "::1 localhost ip6-localhost ip6-loopback\n",
        encoding="utf-8",
    )
    (etc / "hosts").chmod(0o644)

    (etc / "nsswitch.conf").write_text(
        "hosts: files\n",
        encoding="utf-8",
    )
    (etc / "nsswitch.conf").chmod(0o644)


def _enable_loopback_interface() -> None:
    """Bring up ``lo`` in the isolated network namespace or fail closed."""

    siocgifflags = 0x8913
    siocsifflags = 0x8914
    iff_up = 0x1

    with socket.socket(
        socket.AF_INET,
        socket.SOCK_DGRAM,
    ) as control_socket:
        request = struct.pack(
            "16sH14x",
            b"lo",
            0,
        )
        response = fcntl.ioctl(
            control_socket.fileno(),
            siocgifflags,
            request,
        )
        _, flags = struct.unpack(
            "16sH14x",
            response,
        )

        if flags & iff_up:
            return

        fcntl.ioctl(
            control_socket.fileno(),
            siocsifflags,
            struct.pack(
                "16sH14x",
                b"lo",
                flags | iff_up,
            ),
        )


def _mount_runtime_tree(
    root: Path,
) -> None:
    usr = root / "usr"
    usr.mkdir(
        parents=True,
        exist_ok=True,
    )

    _mount(
        "--rbind",
        "/usr",
        str(usr),
    )

    _mount(
        "-o",
        "remount,bind,ro,nosuid,nodev",
        str(usr),
    )

    for name in (
        "bin",
        "sbin",
        "lib",
        "lib64",
    ):
        source = Path("/") / name

        destination = root / name

        if source.is_symlink():
            destination.symlink_to(os.readlink(source))
            continue

        if not source.is_dir():
            continue

        destination.mkdir(
            parents=True,
            exist_ok=True,
        )

        _mount(
            "--rbind",
            str(source),
            str(destination),
        )

        _mount(
            "-o",
            "remount,bind,ro,nosuid,nodev",
            str(destination),
        )


def _mount_devices(
    root: Path,
) -> None:
    device_root = root / "dev"

    device_root.mkdir(
        parents=True,
        exist_ok=True,
    )

    for name in (
        "null",
        "zero",
        "random",
        "urandom",
    ):
        source = Path("/dev") / name

        destination = device_root / name

        destination.touch()

        _mount(
            "--bind",
            str(source),
            str(destination),
        )


def _parse_bind_ro(
    raw: str,
) -> tuple[
    str,
    str,
]:
    source, separator, target = raw.partition(":")

    if (
        not separator
        or not source
        or not target
        or ":" in target
    ):
        raise RuntimeError(
            f"invalid --bind-ro value: {raw!r}"
        )

    if not Path(source).is_absolute():
        raise RuntimeError(
            f"--bind-ro source must be absolute: {source!r}"
        )

    if not Path(target).is_absolute():
        raise RuntimeError(
            f"--bind-ro target must be absolute: {target!r}"
        )

    return (
        source,
        target,
    )


def _mount_copy_on_write_bindings(
    root: Path,
    bindings: list[
        tuple[
            str,
            str,
        ]
    ],
) -> None:
    """Expose immutable host dependencies through sandbox-local writable COW."""

    reserved_targets = {
        "/",
        "/tmp",
        "/proc",
        "/dev",
        "/etc",
        "/usr",
        "/workspace",
    }

    cow_root = root / ".cow"
    cow_root.mkdir(
        parents=True,
        exist_ok=True,
    )

    for index, (source, target) in enumerate(
        bindings
    ):
        if target in reserved_targets:
            raise RuntimeError(
                f"copy-on-write bind target is reserved: {target}"
            )

        if not Path(source).is_dir():
            raise RuntimeError(
                "copy-on-write bind source is not a directory: "
                f"{source}"
            )

        mountpoint = root / Path(
            target
        ).relative_to("/")

        mountpoint.mkdir(
            parents=True,
            exist_ok=True,
        )

        binding_root = (
            cow_root
            / f"binding-{index:04d}"
        )
        upper = binding_root / "upper"
        work = binding_root / "work"

        upper.mkdir(
            parents=True,
            exist_ok=True,
        )
        work.mkdir(
            parents=True,
            exist_ok=True,
        )

        try:
            _mount(
                "-t",
                "overlay",
                "-o",
                (
                    f"lowerdir={source},"
                    f"upperdir={upper},"
                    f"workdir={work},"
                    "nosuid,nodev"
                ),
                "overlay",
                str(mountpoint),
            )
            continue

        except RuntimeError as overlay_error:
            try:
                shutil.copytree(
                    source,
                    mountpoint,
                    symlinks=True,
                    dirs_exist_ok=True,
                )

            except OSError as copy_error:
                raise _SandboxEnvironmentUnavailable(
                    "writable dependency preparation failed "
                    f"for {target}: "
                    f"overlay={overlay_error}; "
                    f"copy={copy_error}"
                ) from copy_error


def _mount_read_only_bindings(
    root: Path,
    bindings: list[
        tuple[
            str,
            str,
        ]
    ],
) -> None:
    """Mount Controller-verified read-only environment surfaces.

    Bindings are verification-environment state, never Product State. Each
    mount is read-only, nosuid, and nodev. Nothing here installs, downloads,
    or mutates dependencies.
    """

    reserved_targets = {
        "/",
        "/tmp",
        "/proc",
        "/dev",
        "/etc",
        "/usr",
        "/workspace",
    }

    for source, target in bindings:
        if target in reserved_targets:
            raise RuntimeError(
                f"read-only bind target is reserved: {target}"
            )

        if not Path(source).is_dir():
            raise RuntimeError(
                f"read-only bind source is not a directory: {source}"
            )

        mountpoint = root / Path(
            target
        ).relative_to("/")

        mountpoint.mkdir(
            parents=True,
            exist_ok=True,
        )

        _mount(
            "--rbind",
            source,
            str(mountpoint),
        )

        _mount(
            "-o",
            "remount,bind,ro,nosuid,nodev",
            str(mountpoint),
        )


def _construct_filesystem(
    *,
    root: Path,
    workspace: Path,
    read_only_bindings: list[
        tuple[
            str,
            str,
        ]
    ],
    copy_on_write_bindings: list[
        tuple[
            str,
            str,
        ]
    ],
) -> None:
    _mount(
        "--make-rprivate",
        "/",
    )

    _mount(
        "-t",
        "tmpfs",
        "-o",
        "mode=755,nosuid,nodev",
        "tmpfs",
        str(root),
    )

    for directory in (
        "workspace",
        "tmp",
        "proc",
        "dev",
        "etc",
        "usr",
    ):
        (root / directory).mkdir(
            parents=True,
            exist_ok=True,
        )

    _mount_runtime_tree(root)

    _copy_runtime_configuration(root)

    _write_sandbox_name_service_configuration(root)

    _mount_devices(root)

    sandbox_workspace = root / "workspace"

    _mount(
        "--bind",
        str(workspace),
        str(sandbox_workspace),
    )

    _mount(
        "-o",
        "remount,bind,rw,nosuid,nodev",
        str(sandbox_workspace),
    )

    _mount(
        "-t",
        "tmpfs",
        "-o",
        "mode=1777,nosuid,nodev",
        "tmpfs",
        str(root / "tmp"),
    )

    _mount(
        "-t",
        "proc",
        "-o",
        "nosuid,nodev,noexec",
        "proc",
        str(root / "proc"),
    )

    # Environment bindings mount last so later filesystem construction
    # can never mask a verified environment mountpoint.
    _mount_copy_on_write_bindings(
        root,
        copy_on_write_bindings,
    )

    _mount_read_only_bindings(
        root,
        read_only_bindings,
    )


_PR_CAPBSET_DROP = 24
_PR_SET_SECUREBITS = 28
_PR_SET_NO_NEW_PRIVS = 38
_PR_CAP_AMBIENT = 47
_PR_CAP_AMBIENT_CLEAR_ALL = 4

_SECBIT_NOROOT = 1 << 0
_SECBIT_NOROOT_LOCKED = 1 << 1
_SECBIT_NO_SETUID_FIXUP = 1 << 2
_SECBIT_NO_SETUID_FIXUP_LOCKED = 1 << 3

_LINUX_CAPABILITY_VERSION_3 = 0x20080522


class _CapabilityHeader(ctypes.Structure):
    _fields_ = [
        ("version", ctypes.c_uint32),
        ("pid", ctypes.c_int),
    ]


class _CapabilityData(ctypes.Structure):
    _fields_ = [
        ("effective", ctypes.c_uint32),
        ("permitted", ctypes.c_uint32),
        ("inheritable", ctypes.c_uint32),
    ]


def _prctl(
    libc: ctypes.CDLL,
    option: int,
    arg2: int = 0,
    arg3: int = 0,
    arg4: int = 0,
    arg5: int = 0,
) -> None:
    result = libc.prctl(
        option,
        arg2,
        arg3,
        arg4,
        arg5,
    )

    if result == 0:
        return

    error_number = ctypes.get_errno()

    raise OSError(
        error_number,
        os.strerror(error_number),
    )


def _clear_capability_sets(
    libc: ctypes.CDLL,
) -> None:
    header = _CapabilityHeader(
        version=_LINUX_CAPABILITY_VERSION_3,
        pid=0,
    )

    data = (_CapabilityData * 2)()

    result = libc.capset(
        ctypes.byref(header),
        ctypes.cast(
            data,
            ctypes.POINTER(_CapabilityData),
        ),
    )

    if result == 0:
        return

    error_number = ctypes.get_errno()

    raise OSError(
        error_number,
        os.strerror(error_number),
    )


def _drop_process_privileges() -> None:
    """Permanently remove namespace-root privileges before candidate exec."""
    libc = ctypes.CDLL(
        None,
        use_errno=True,
    )

    libc.prctl.restype = ctypes.c_int
    libc.capset.restype = ctypes.c_int

    securebits = (
        _SECBIT_NOROOT
        | _SECBIT_NOROOT_LOCKED
        | _SECBIT_NO_SETUID_FIXUP
        | _SECBIT_NO_SETUID_FIXUP_LOCKED
    )

    _prctl(
        libc,
        _PR_SET_SECUREBITS,
        securebits,
    )

    _prctl(
        libc,
        _PR_CAP_AMBIENT,
        _PR_CAP_AMBIENT_CLEAR_ALL,
    )

    capability_limit = int(
        Path("/proc/sys/kernel/cap_last_cap").read_text(encoding="utf-8").strip()
    )

    for capability in range(capability_limit + 1):
        _prctl(
            libc,
            _PR_CAPBSET_DROP,
            capability,
        )

    _prctl(
        libc,
        _PR_SET_NO_NEW_PRIVS,
        1,
    )

    _clear_capability_sets(libc)


def _sandbox_environment() -> dict[str, str]:
    return {
        "PATH": ("/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"),
        "HOME": "/tmp",
        "TMPDIR": "/tmp",
        "LANG": "C.UTF-8",
        "LC_ALL": "C.UTF-8",
    }


def _parse_arguments() -> argparse.Namespace:
    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--root",
        required=True,
    )

    parser.add_argument(
        "--workspace",
        required=True,
    )

    parser.add_argument(
        "--bind-ro",
        action="append",
        default=[],
        dest="read_only_bindings",
    )

    parser.add_argument(
        "--bind-cow",
        action="append",
        default=[],
        dest="copy_on_write_bindings",
    )

    parser.add_argument(
        "argv",
        nargs=argparse.REMAINDER,
    )

    return parser.parse_args()


def main() -> int:
    arguments = _parse_arguments()

    argv = list(arguments.argv)

    if argv and argv[0] == "--":
        argv = argv[1:]

    if not argv:
        print(
            "SANDBOX_SETUP_ERROR: argv is empty",
            file=sys.stderr,
        )
        return 125

    root = Path(arguments.root)

    workspace = Path(arguments.workspace)

    try:
        if not root.is_dir():
            raise RuntimeError("sandbox root is not a directory")

        if not workspace.is_dir():
            raise RuntimeError("execution workspace is not a directory")

        read_only_bindings = [
            _parse_bind_ro(raw)
            for raw in arguments.read_only_bindings
        ]

        copy_on_write_bindings = [
            _parse_bind_ro(raw)
            for raw in arguments.copy_on_write_bindings
        ]

        _construct_filesystem(
            root=root,
            workspace=workspace,
            read_only_bindings=(
                read_only_bindings
            ),
            copy_on_write_bindings=(
                copy_on_write_bindings
            ),
        )

        _enable_loopback_interface()

        os.chroot(root)

        os.chdir("/workspace")

        os.umask(0o022)

        _drop_process_privileges()

        os.execvpe(
            argv[0],
            argv,
            _sandbox_environment(),
        )

    except _SandboxEnvironmentUnavailable as exc:
        print(
            f"SANDBOX_ENVIRONMENT_UNAVAILABLE: {exc}",
            file=sys.stderr,
        )

        return 125

    except BaseException as exc:
        print(
            f"SANDBOX_SETUP_ERROR: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )

        return 125


if __name__ == "__main__":
    raise SystemExit(main())
