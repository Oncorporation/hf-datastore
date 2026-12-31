"""Error classes shared by every hf_datastore module."""

from __future__ import annotations


class RepoReadError(Exception):
    """A repo (or bucket) file could not be read for a reason other than "not found"."""


class DecryptionError(Exception):
    """Raised by :func:`decrypt_text` when a token cannot be decrypted.

    Covers a wrong or changed secret, a different salt/info, a tampered or
    truncated token, or text that is not a Fernet token. The message never
    contains the secret or the plaintext.
    """


class StorageWriteError(Exception):
    """A write failed and the caller asked for an exception instead of a status value.

    The legacy write helpers return ``False`` or an error status instead of
    raising; this class is for new code (for example the MCP server) that
    prefers exceptions.
    """


class UnsafePathError(ValueError):
    """A repo path failed validation (see :func:`hf_datastore.config.validate_path`)."""


STORAGE_UNAVAILABLE_USER_MSG = "Couldn't reach storage, try again"
