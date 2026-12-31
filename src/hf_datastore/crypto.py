"""Encryption and issuer key storage.

Port of the crypto helpers and issuer keypair functions from Wrdler
`wrdler/modules/storage.py` 0.1.10: `derive_fernet_key` (HKDF-SHA256),
`encrypt_text`, `decrypt_text`, the issuer keypair storage
(`store_issuer_keypair`, `get_issuer_keypair`, `list_issuer_ids`,
`get_verification_methods_registry`) and the legacy XOR helpers.

New issuer keys are written with Fernet (HKDF-derived key from
``HF_DATASTORE_ISSUER_SECRET``, with a salt and info used only for issuer keys)
and ``encryption_method`` = ``fernet_hkdf``. ``get_issuer_keypair`` detects the
stored format and still reads legacy ``basic_xor`` files. The legacy XOR helpers
``_encrypt_private_key`` / ``_decrypt_private_key`` are deprecated and kept only
for reading those files. :func:`migrate_issuer_keys` re-encrypts them as Fernet.

Issuer storage goes through :mod:`hf_datastore.backend`, so it follows the
selected backend.
"""

from __future__ import annotations

import base64
import logging
import warnings
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from cryptography.fernet import Fernet, InvalidToken
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .config import get_settings
from .errors import DecryptionError

logger = logging.getLogger(__name__)


def _backend():
    from . import backend

    return backend

def derive_fernet_key(secret: str, *, salt: bytes, info: bytes) -> bytes:
    """Derive a Fernet key from a secret string with HKDF-SHA256.

    Args:
        secret: High-entropy secret, for example ``SPACE_SIGNING_SECRET``. Encoded as UTF-8.
        salt: Fixed, non-secret salt for this use (bytes).
        info: Context label for this use (bytes). Use a different ``info`` (or
            ``salt``) for each purpose so keys for different data never coincide.

    Returns:
        bytes: a 32-byte key, URL-safe base64 encoded, ready for ``Fernet(key)``.

    Raises:
        ValueError: if ``secret`` is empty.

    The derivation is deterministic: the same secret, salt and info always
    give the same key, so data stays decryptable across restarts.
    """
    if not secret:
        raise ValueError("secret is required")
    raw = HKDF(algorithm=hashes.SHA256(), length=32, salt=salt, info=info).derive(secret.encode("utf-8"))
    return base64.urlsafe_b64encode(raw)


def encrypt_text(plaintext: str, secret: str, *, salt: bytes, info: bytes) -> str:
    """Encrypt text with Fernet (AES-128-CBC + HMAC-SHA256) under a key from :func:`derive_fernet_key`.

    Args:
        plaintext: Text to encrypt (UTF-8).
        secret, salt, info: As for :func:`derive_fernet_key`.

    Returns:
        str: an ASCII Fernet token (starts with ``gAAAAA``). A random IV and a
        timestamp are included, so encrypting the same text twice gives
        different tokens.

    Raises:
        ValueError: if ``secret`` is empty.
    """
    return Fernet(derive_fernet_key(secret, salt=salt, info=info)).encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt_text(token: str, secret: str, *, salt: bytes, info: bytes) -> str:
    """Decrypt a token made by :func:`encrypt_text` with the same secret, salt and info.

    Args:
        token: The Fernet token (str).
        secret, salt, info: Must match the values used to encrypt.

    Returns:
        str: the original plaintext.

    Raises:
        ValueError: if ``secret`` is empty.
        DecryptionError: wrong secret/salt/info, tampered or malformed token.
    """
    fernet = Fernet(derive_fernet_key(secret, salt=salt, info=info))
    try:
        return fernet.decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError, AttributeError):
        raise DecryptionError("token could not be decrypted") from None


def _encrypt_private_key(private_key: str, password: str | None = None) -> str:
    """
    Basic encryption for private keys. In production, use proper encryption like Fernet.

    WARNING: weak. This is a repeating-key XOR with a hard-coded default key and no
    integrity check; the key is recoverable from known plaintext. New code should use
    :func:`encrypt_text` / :func:`decrypt_text` (Fernet with an HKDF-derived key).

    Note: This is a simplified encryption for demonstration. In production environments,
    use proper encryption libraries like cryptography.fernet.Fernet with secure key derivation.

    Args:
        private_key (str): The private key to encrypt
        password (str, optional): Password for encryption. If None, uses a default method.

    Returns:
        str: Base64 encoded encrypted private key
    """
    warnings.warn(
        "_encrypt_private_key is deprecated legacy XOR; use encrypt_text",
        DeprecationWarning,
        stacklevel=2,
    )
    # WARNING: This is a basic XOR encryption for demo purposes only
    # In production, use proper encryption like Fernet from cryptography library
    if not password:
        password = "default_encryption_key"  # In production, use secure key derivation

    encrypted_bytes = []
    for i, char in enumerate(private_key):
        encrypted_bytes.append(ord(char) ^ ord(password[i % len(password)]))

    encrypted_data = bytes(encrypted_bytes)
    return base64.b64encode(encrypted_data).decode('utf-8')

def _decrypt_private_key(encrypted_private_key: str, password: str | None = None) -> str:
    """
    Basic decryption for private keys. In production, use proper decryption like Fernet.

    WARNING: weak (see :func:`_encrypt_private_key`). New code should use
    :func:`decrypt_text`.

    Args:
        encrypted_private_key (str): Base64 encoded encrypted private key
        password (str, optional): Password for decryption. If None, uses a default method.

    Returns:
        str: Decrypted private key
    """
    warnings.warn(
        "_decrypt_private_key is deprecated legacy XOR; use decrypt_text",
        DeprecationWarning,
        stacklevel=2,
    )
    # WARNING: This is a basic XOR decryption for demo purposes only
    if not password:
        password = "default_encryption_key"  # In production, use secure key derivation

    encrypted_data = base64.b64decode(encrypted_private_key)
    decrypted_chars = []
    for i, byte in enumerate(encrypted_data):
        decrypted_chars.append(chr(byte ^ ord(password[i % len(password)])))

    return ''.join(decrypted_chars)


# Fernet parameters for issuer private keys (distinct from any other use).
ISSUER_KEY_SALT = b"hf-datastore-issuer-keys"
ISSUER_KEY_INFO = b"hf-datastore issuer private key encryption v1"
FERNET_METHOD = "fernet_hkdf"
LEGACY_XOR_METHOD = "basic_xor"


class IssuerSecretMissing(ValueError):
    """No issuer secret is configured (``HF_DATASTORE_ISSUER_SECRET`` or ``SPACE_SIGNING_SECRET``)."""


def _issuer_secret() -> str:
    from .config import resolve_issuer_secret

    secret, source = resolve_issuer_secret()
    if not secret:
        raise IssuerSecretMissing("neither HF_DATASTORE_ISSUER_SECRET nor SPACE_SIGNING_SECRET is set")
    logger.debug("Issuer secret source: %s", source)
    return secret


def encrypt_issuer_private_key(private_key: str) -> str:
    """Encrypt an issuer private key with Fernet under the configured issuer secret."""
    return encrypt_text(private_key, _issuer_secret(), salt=ISSUER_KEY_SALT, info=ISSUER_KEY_INFO)


def decrypt_issuer_private_key(token: str) -> str:
    """Decrypt an issuer private key written by :func:`encrypt_issuer_private_key`."""
    return decrypt_text(token, _issuer_secret(), salt=ISSUER_KEY_SALT, info=ISSUER_KEY_INFO)


def issuer_key_format(private_key_data: dict) -> str:
    """Return ``"fernet"``, ``"xor"`` or ``"unknown"`` for a stored ``private_key.json``.

    Uses ``encryption_method`` when present (legacy files say ``basic_xor``).
    Without it, a value starting with ``gAAAAA`` is treated as Fernet.
    """
    method = private_key_data.get("encryption_method")
    if method == FERNET_METHOD:
        return "fernet"
    if method == LEGACY_XOR_METHOD:
        return "xor"
    if method:
        return "unknown"
    value = private_key_data.get("encrypted_private_key") or ""
    return "fernet" if isinstance(value, str) and value.startswith("gAAAAA") else "xor"


def _decrypt_stored_private_key(private_key_data: dict) -> str | None:
    encrypted = private_key_data.get("encrypted_private_key")
    if not encrypted:
        return None
    fmt = issuer_key_format(private_key_data)
    if fmt == "fernet":
        return decrypt_issuer_private_key(encrypted)
    if fmt == "xor":
        return _decrypt_private_key(encrypted)
    logger.error("Unknown issuer key encryption_method")
    return None


def _safe_issuer_id(issuer_id: str) -> str:
    return issuer_id.replace("https://", "").replace("http://", "").replace("/", "_").replace(":", "_")

def store_issuer_keypair(issuer_id: str, public_key: str, private_key: str, repo_id: str | None = None) -> bool:
    """
    Store cryptographic keys for an issuer in the private Hugging Face repository.

    **IMPORTANT: This function requires a PRIVATE Hugging Face repository to ensure
    the security of stored private keys. Never use this with public repositories.**

    The keys are stored in the following structure:
    keys/issuers/{issuer_id}/
    ├── private_key.json (encrypted)
    └── public_key.json

    Args:
        issuer_id (str): Unique identifier for the issuer (e.g., "https://example.edu/issuers/565049")
        public_key (str): Multibase-encoded public key
        private_key (str): Multibase-encoded private key (will be encrypted before storage)
        repo_id (str, optional): Repository ID. If None, uses HF_REPO_ID from constants.

    Returns:
        bool: True if keys were stored successfully, False otherwise

    Raises:
        ValueError: If issuer_id, public_key, or private_key are empty
        Exception: If repository operations fail

    Example:
        >>> public_key = "z6MkhaXgBZDvotDkL5257faiztiGiC2QtKLGpbnnEGta2doK"
        >>> private_key = "z3u2MQhLnQw7nvJRGJCdKdqfXHV4N7BLKuEGFWnJqsVSdgYv"
        >>> success = store_issuer_keypair("https://example.edu/issuers/565049", public_key, private_key)
        >>> print(f"Keys stored: {success}")
    """
    if not issuer_id or not public_key or not private_key:
        logger.error("❌ Missing required parameters: issuer_id, public_key, and private_key are required")
        raise ValueError("issuer_id, public_key, and private_key are required")

    if not repo_id:
        repo_id = get_settings().hf_repo_id
        logger.debug(f"🔧 Using default repository: {repo_id}")

    # Sanitize issuer_id for use as folder name
    safe_issuer_id = issuer_id.replace("https://", "").replace("http://", "").replace("/", "_").replace(":", "_")
    logger.info(f"🔑 Storing keypair for issuer: {issuer_id}")
    logger.debug(f"🗂️ Safe issuer ID: {safe_issuer_id}")

    try:
        # Encrypt the private key before storage (Fernet; legacy XOR is only read)
        encrypted_private_key = encrypt_issuer_private_key(private_key)
        logger.debug("🔐 Private key encrypted successfully")

        # Prepare key data structures
        private_key_data = {
            "issuer_id": issuer_id,
            "encrypted_private_key": encrypted_private_key,
            "key_type": "Ed25519VerificationKey2020",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "encryption_method": FERNET_METHOD
        }

        public_key_data = {
            "issuer_id": issuer_id,
            "public_key": public_key,
            "key_type": "Ed25519VerificationKey2020",
            "created_at": datetime.now(timezone.utc).isoformat()
        }

        logger.info("📤 Uploading private key...")
        # Store private key
        private_key_path = f"keys/issuers/{safe_issuer_id}/private_key.json"
        private_key_success = _backend()._upload_json_to_repo(private_key_data, repo_id, private_key_path, "dataset")

        logger.info("📤 Uploading public key...")
        # Store public key
        public_key_path = f"keys/issuers/{safe_issuer_id}/public_key.json"
        public_key_success = _backend()._upload_json_to_repo(public_key_data, repo_id, public_key_path, "dataset")

        # Update global verification methods registry
        if private_key_success and public_key_success:
            logger.info("📋 Updating verification methods registry...")
            _update_verification_methods_registry(issuer_id, safe_issuer_id, public_key, repo_id)
            logger.info("✅ Keypair stored successfully and registry updated")
        else:
            logger.error("❌ Failed to store one or both keys")

        return private_key_success and public_key_success

    except IssuerSecretMissing:
        logger.error("Cannot store issuer keypair: neither HF_DATASTORE_ISSUER_SECRET nor SPACE_SIGNING_SECRET is set")
        return False
    except Exception as e:
        logger.error("Error storing issuer keypair for %s: %s", issuer_id, type(e).__name__)
        return False

def get_issuer_keypair(issuer_id: str, repo_id: str | None = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Retrieve stored cryptographic keys for an issuer from the private Hugging Face repository.

    **IMPORTANT: This function accesses a PRIVATE Hugging Face repository containing
    encrypted private keys. Ensure proper access control and security measures.**

        Args:
        issuer_id (str): Unique identifier for the issuer
        repo_id (str, optional): Repository ID. If None, uses HF_REPO_ID from constants.

    Returns:
        Tuple[Optional[str], Optional[str]]: (public_key, private_key) or (None, None) if not found

    Raises:
        ValueError: If issuer_id is empty
        Exception: If repository operations fail or decryption fails

    Example:
        >>> public_key, private_key = get_issuer_keypair("https://example.edu/issuers/565049")
        >>> if public_key and private_key:
        ...     print("Keys retrieved successfully")
        ... else:
        ...     print("Keys not found")
    """
    if not issuer_id:
        logger.error("❌ issuer_id is required")
        raise ValueError("issuer_id is required")

    if not repo_id:
        repo_id = get_settings().hf_repo_id
        logger.debug(f"🔧 Using default repository: {repo_id}")

    # Sanitize issuer_id for use as folder name
    safe_issuer_id = issuer_id.replace("https://", "").replace("http://", "").replace("/", "_").replace(":", "_")
    logger.info(f"🔍 Retrieving keypair for issuer: {issuer_id}")
    logger.debug(f"🗂️ Safe issuer ID: {safe_issuer_id}")

    try:
        logger.debug("📥 Retrieving public key...")
        # Retrieve public key
        public_key_path = f"keys/issuers/{safe_issuer_id}/public_key.json"
        public_key_data = _backend()._get_json_from_repo(repo_id, public_key_path, "dataset")

        logger.debug("📥 Retrieving private key...")
        # Retrieve private key
        private_key_path = f"keys/issuers/{safe_issuer_id}/private_key.json"
        private_key_data = _backend()._get_json_from_repo(repo_id, private_key_path, "dataset")

        if not public_key_data or not private_key_data:
            logger.warning(f"⚠️ Keys not found for issuer {issuer_id}")
            return None, None

        # Extract and decrypt private key
        encrypted_private_key = private_key_data.get("encrypted_private_key")
        if not encrypted_private_key:
            logger.error(f"❌ No encrypted private key found for issuer {issuer_id}")
            return None, None

        logger.debug("🔓 Decrypting private key...")
        decrypted_private_key = _decrypt_stored_private_key(private_key_data)
        if decrypted_private_key is None:
            logger.error("Could not decrypt private key for issuer %s", issuer_id)
            return None, None
        public_key = public_key_data.get("public_key")

        logger.info(f"✅ Successfully retrieved keypair for issuer {issuer_id}")
        return public_key, decrypted_private_key

    except Exception as e:
        logger.error(f"💥 Error retrieving issuer keypair for {issuer_id}: {e}")
        return None, None

def _update_verification_methods_registry(issuer_id: str, safe_issuer_id: str, public_key: str, repo_id: str):
    """
    Update the global verification methods registry with new issuer public key.

    Args:
        issuer_id (str): Original issuer ID
        safe_issuer_id (str): Sanitized issuer ID for file system
        public_key (str): Public key to register
        repo_id (str): Repository ID
    """
    try:
        registry_path = "keys/global/verification_methods.json"
        registry_data = _backend()._get_json_from_repo(repo_id, registry_path, "dataset")

        if not registry_data:
            registry_data = {"verification_methods": []}

        # Check if issuer already exists in registry
        existing_entry = None
        for i, method in enumerate(registry_data.get("verification_methods", [])):
            if method.get("issuer_id") == issuer_id:
                existing_entry = i
                break

        # Create new verification method entry
        verification_method = {
            "issuer_id": issuer_id,
            "safe_issuer_id": safe_issuer_id,
            "public_key": public_key,
            "key_type": "Ed25519VerificationKey2020",
            "updated_at": datetime.now(timezone.utc).isoformat()
        }

        if existing_entry is not None:
            # Update existing entry
            registry_data["verification_methods"][existing_entry] = verification_method
            logger.info(f"♻️ Updated verification method for issuer {issuer_id}")
        else:
            # Add new entry
            registry_data["verification_methods"].append(verification_method)
            logger.info(f"➕ Added new verification method for issuer {issuer_id}")

        # Upload updated registry
        _backend()._upload_json_to_repo(registry_data, repo_id, registry_path, "dataset")
        logger.info("✅ Verification methods registry updated successfully")

    except Exception as e:
        logger.error(f"Error updating verification methods registry: {e}")

def get_verification_methods_registry(repo_id: str | None = None) -> Dict[str, Any]:
    """
    Retrieve the global verification methods registry.

    Args:
        repo_id (str, optional): Repository ID. If None, uses HF_REPO_ID from constants.

    Returns:
        Dict[str, Any]: Registry data containing all verification methods
    """
    if not repo_id:
        repo_id = get_settings().hf_repo_id

    try:
        registry_path = "keys/global/verification_methods.json"
        registry_data = _backend()._get_json_from_repo(repo_id, registry_path, "dataset")
        return registry_data if registry_data else {"verification_methods": []}
    except Exception as e:
        logger.error(f"Error retrieving verification methods registry: {e}")
        return {"verification_methods": []}

def list_issuer_ids(repo_id: str | None = None) -> List[str]:
    """
    List all issuer IDs that have stored keys in the repository.

    Args:
        repo_id (str, optional): Repository ID. If None, uses HF_REPO_ID from constants.

    Returns:
        List[str]: List of issuer IDs
    """
    if not repo_id:
        repo_id = get_settings().hf_repo_id

    try:
        registry = get_verification_methods_registry(repo_id)
        return [method["issuer_id"] for method in registry.get("verification_methods", [])]
    except Exception as e:
        logger.error(f"Error listing issuer IDs: {e}")
        return []


def migrate_issuer_keys(
    repo_id: str | None = None,
    issuer_ids: list[str] | None = None,
    dry_run: bool = True,
    token: str | None = None,
) -> dict[str, Any]:
    """Re-encrypt legacy XOR issuer private keys as Fernet.

    Args:
        repo_id: Dataset (or routed backend) holding the keys. Default ``HF_REPO_ID``.
        issuer_ids: Issuers to migrate. Default: every issuer in the verification-methods registry.
        dry_run: ``True`` (default) only reports what would change.
        token: Hub token for this call. Default: the configured token.

    Returns:
        dict with ``dry_run`` and lists of issuer ids: ``migrated`` (re-encrypted, or
        would be on dry run), ``already_fernet``, ``failed`` (with a reason each in
        ``errors``). Only ``encrypted_private_key`` and ``encryption_method`` change;
        the other fields of ``private_key.json``, ``public_key.json`` and the
        verification-methods registry are left as they are.
    """
    from .config import use_token

    if not repo_id:
        repo_id = get_settings().hf_repo_id
    summary: dict[str, Any] = {"dry_run": dry_run, "migrated": [], "already_fernet": [], "failed": [], "errors": {}}

    def fail(issuer_id: str, reason: str) -> None:
        summary["failed"].append(issuer_id)
        summary["errors"][issuer_id] = reason

    try:
        _issuer_secret()
    except IssuerSecretMissing:
        summary["error"] = "neither HF_DATASTORE_ISSUER_SECRET nor SPACE_SIGNING_SECRET is set"
        return summary

    with use_token(token):
        if issuer_ids is None:
            issuer_ids = list_issuer_ids(repo_id)
        for issuer_id in issuer_ids:
            path = f"keys/issuers/{_safe_issuer_id(issuer_id)}/private_key.json"
            try:
                data = _backend()._get_json_from_repo(repo_id, path, "dataset")
            except Exception as e:
                fail(issuer_id, f"{type(e).__name__} reading private key")
                continue
            if not isinstance(data, dict) or not data.get("encrypted_private_key"):
                fail(issuer_id, "private key not found")
                continue
            fmt = issuer_key_format(data)
            if fmt == "fernet":
                summary["already_fernet"].append(issuer_id)
                continue
            if fmt != "xor":
                fail(issuer_id, "unknown encryption_method")
                continue
            try:
                with warnings.catch_warnings():
                    warnings.simplefilter("ignore", DeprecationWarning)
                    plain = _decrypt_private_key(data["encrypted_private_key"])
                new_data = dict(data)
                new_data["encrypted_private_key"] = encrypt_issuer_private_key(plain)
                new_data["encryption_method"] = FERNET_METHOD
                if decrypt_issuer_private_key(new_data["encrypted_private_key"]) != plain:
                    fail(issuer_id, "verification failed")
                    continue
            except Exception as e:
                fail(issuer_id, f"{type(e).__name__} re-encrypting")
                continue
            if dry_run:
                summary["migrated"].append(issuer_id)
                continue
            try:
                ok = _backend()._upload_json_to_repo(new_data, repo_id, path, "dataset")
            except Exception as e:
                ok = False
                logger.error("Upload failed for issuer key: %s", type(e).__name__)
            if ok:
                summary["migrated"].append(issuer_id)
            else:
                fail(issuer_id, "upload failed")
    return summary
