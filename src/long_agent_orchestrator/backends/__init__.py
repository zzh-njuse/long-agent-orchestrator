"""Backend adapters behind the neutral ``HarnessBackend`` port.

ADR-0001 (``docs/architecture/ADR-0001-harness-backend-boundary.md``)
freezes this package's boundary: concrete adapters live under
backend-specific subpackages (``backends.claude``), and
``backends.registry`` is the single composition root permitted to
import them. Every Controller/runtime module resolves a backend
through the registry and types against ``harness_backend`` only.
"""
