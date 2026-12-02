"""Single source of truth for the application version.

package.json, the PyInstaller spec, the installer metadata and the /version
endpoint all read from here (CI checks they agree), so a release is one
edit rather than five that drift.
"""

from __future__ import annotations

__version__ = "1.0.0"

# Bumped independently of the app version; see backend/migrations.py.
from .migrations import SCHEMA_VERSION

__all__ = ["SCHEMA_VERSION", "__version__"]
