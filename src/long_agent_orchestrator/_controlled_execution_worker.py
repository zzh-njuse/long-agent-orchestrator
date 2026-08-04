"""Private linux_namespace_v1 sandbox worker.

This process starts only after `unshare` has created the required namespaces.

It constructs the sandbox filesystem, enters the chroot, changes cwd to the
disposable `/workspace`, sanitizes the environment, and directly execs the
Controller-approved argv without a shell.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
from pathlib import Path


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


def _construct_filesystem(
    *,
    root: Path,
    workspace: Path,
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

        _construct_filesystem(
            root=root,
            workspace=workspace,
        )

        os.chroot(root)

        os.chdir("/workspace")

        os.umask(0o022)

        os.execvpe(
            argv[0],
            argv,
            _sandbox_environment(),
        )

    except BaseException as exc:
        print(
            f"SANDBOX_SETUP_ERROR: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )

        return 125


if __name__ == "__main__":
    raise SystemExit(main())
