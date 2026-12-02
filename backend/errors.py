"""Typed application errors.

Every failure the user can cause has a stable machine-readable code and a
message written for a person, not a stack trace. The renderer switches on
`code`; the human reads `message`.
"""

from __future__ import annotations

from typing import Any


class NoteMindError(Exception):
    """Base class. `status` maps to HTTP, `code` is the stable identifier."""

    status = 500
    code = "internal_error"

    def __init__(self, message: str, *, detail: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.detail = detail or {}

    def payload(self) -> dict[str, Any]:
        return {"code": self.code, "message": self.message, "detail": self.detail}


class NoVaultOpen(NoteMindError):
    status = 409
    code = "no_vault"

    def __init__(self) -> None:
        super().__init__("No vault is open. Choose a folder first.")


class VaultNotFound(NoteMindError):
    status = 400
    code = "vault_not_found"


class PathOutsideVault(NoteMindError):
    status = 400
    code = "path_outside_vault"

    def __init__(self, path: str) -> None:
        super().__init__("That path is outside the vault.", detail={"path": path})


class NoteNotFound(NoteMindError):
    status = 404
    code = "note_not_found"

    def __init__(self, path: str) -> None:
        super().__init__(f"No such note: {path}", detail={"path": path})


class NotIndexed(NoteMindError):
    status = 409
    code = "not_indexed"

    def __init__(self, path: str) -> None:
        super().__init__(
            f"'{path}' is not in the index yet. Indexing may still be running.",
            detail={"path": path},
        )


class FileTooLarge(NoteMindError):
    status = 413
    code = "file_too_large"

    def __init__(self, path: str, size: int, limit: int) -> None:
        super().__init__(
            f"'{path}' is {size // 1024} KB, over the {limit // 1024} KB limit "
            f"for a single note.",
            detail={"path": path, "size": size, "limit": limit},
        )


class SaveConflict(NoteMindError):
    """The note changed on disk since the editor loaded it (FR-6)."""

    status = 409
    code = "save_conflict"

    def __init__(self, path: str, disk_content: str, disk_hash: str) -> None:
        super().__init__(
            f"'{path}' was changed outside NoteMind since you opened it.",
            detail={"path": path, "disk_content": disk_content, "disk_hash": disk_hash},
        )


class AlreadyExists(NoteMindError):
    status = 409
    code = "already_exists"

    def __init__(self, path: str) -> None:
        super().__init__(f"'{path}' already exists.", detail={"path": path})


class InvalidOperation(NoteMindError):
    status = 400
    code = "invalid_operation"


class VaultLocked(NoteMindError):
    """Another NoteMind process already has this vault's index open."""

    status = 409
    code = "vault_locked"


class ConfigInvalid(NoteMindError):
    status = 422
    code = "config_invalid"


class ProviderNotConfigured(NoteMindError):
    status = 409
    code = "provider_not_configured"


class ProviderFailed(NoteMindError):
    """A model endpoint refused, timed out or was unreachable."""

    status = 502
    code = "provider_failed"
