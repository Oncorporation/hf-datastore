"""Encryption and issuer key storage.

Port of the crypto helpers and issuer keypair functions from Wrdler
`wrdler/modules/storage.py` 0.1.10: `derive_fernet_key` (HKDF-SHA256),
`encrypt_text`, `decrypt_text`, the issuer keypair storage
(`store_issuer_keypair`, `get_issuer_keypair`, `list_issuer_ids`,
`get_verification_methods_registry`) and the legacy XOR helpers.

The legacy XOR helpers `_encrypt_private_key` / `_decrypt_private_key` are
deprecated. They stay unchanged because `store_issuer_keypair` still writes
(and `get_issuer_keypair` still reads) the existing `basic_xor` format; moving
issuer keys to Fernet needs a data migration and is an open decision.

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
        # Encrypt the private key before storage
        encrypted_private_key = _encrypt_private_key(private_key)
        logger.debug("🔐 Private key encrypted successfully")

        # Prepare key data structures
        private_key_data = {
            "issuer_id": issuer_id,
            "encrypted_private_key": encrypted_private_key,
            "key_type": "Ed25519VerificationKey2020",
            "created_at": datetime.now(timezone.utc).isoformat(),
            "encryption_method": "basic_xor"  # In production, use proper encryption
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

    except Exception as e:
        logger.error(f"💥 Error storing issuer keypair for {issuer_id}: {e}")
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
        decrypted_private_key = _decrypt_private_key(encrypted_private_key)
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
