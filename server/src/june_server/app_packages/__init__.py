"""June's app packages (contract 0.11, "App packages"; the design is ``docs/app-packages.md``).

- ``manifest``: read and check a package's folder and ``app.toml``, its digest and its install id.
- ``store``: installed packages on disk, their accounts, keys, state, cache, old versions and What June Did lines.
- ``proxy``: the app rooms' proxy, which reads inside https to hold each request to the manifest and swaps
  stand-ins for real tokens.
- ``runtime``: each part in its own workroom room.
- ``packages``: install, update and remove as approvals, modes and pauses, accounts, and tools through the gate.

The 0.9 apps June writes (``apps.py``, PR 120) live beside these in ``<data_dir>/apps/``; packages are in
``<data_dir>/packages/``. Notes from background parts and links come in ``server/app-notes``; the catalog and the
developer kit in ``server/app-kit``. See ``server/docs/app-packages.md``.
"""

from .manifest import Manifest, ManifestError, Package, read
from .packages import Packages

__all__ = ["Manifest", "ManifestError", "Package", "Packages", "read"]
