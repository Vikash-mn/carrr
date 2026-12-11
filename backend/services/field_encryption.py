"""Authenticated encryption, normalization, and masking for sensitive customer fields."""
import re

from cryptography.fernet import Fernet, InvalidToken

from backend.config import get_settings

FIELD_ENCRYPTION_CONFIG_HINT = (
    "Configure FIELD_ENCRYPTION_KEY with a valid Fernet key "
    '(generate one with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())").'
)


class FieldEncryptionError(RuntimeError):
    """Raised when field-level encryption configuration or ciphertext validation fails."""


def build_fernet(raw_key: str | None = None) -> Fernet:
    """Validate and construct a Fernet instance from a dedicated env key."""
    candidate = (get_settings().field_encryption_key if raw_key is None else raw_key).strip()
    if not candidate:
        raise FieldEncryptionError(
            "Driving licence encryption is not configured (missing FIELD_ENCRYPTION_KEY). "
            + FIELD_ENCRYPTION_CONFIG_HINT
        )
    try:
        return Fernet(candidate.encode("ascii"))
    except (ValueError, TypeError, UnicodeEncodeError) as exc:
        raise FieldEncryptionError(
            "FIELD_ENCRYPTION_KEY is invalid. " + FIELD_ENCRYPTION_CONFIG_HINT
        ) from exc


def normalize_driving_licence(value: str | None) -> str:
    """Normalize and validate Indian RTO driving licence formats flexibly."""
    if not value or not isinstance(value, str):
        raise ValueError("Enter your driving licence number.")
    collapsed = re.sub(r"\s+", " ", value.strip()).upper()
    if not collapsed:
        raise ValueError("Enter your driving licence number.")
    if not 8 <= len(collapsed) <= 25:
        raise ValueError("Driving licence number must be between 8 and 25 characters.")
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9 /-]*[A-Z0-9]", collapsed):
        raise ValueError(
            "Driving licence number may contain only letters, digits, spaces, hyphens (-), and slashes (/), "
            "and must start and end with a letter or digit."
        )
    alphanumeric = [ch for ch in collapsed if ch.isalnum()]
    if len(alphanumeric) < 6 or sum(ch.isdigit() for ch in collapsed) < 2:
        raise ValueError("Enter a valid driving licence number.")
    return collapsed


def mask_driving_licence(normalized_value: str) -> str:
    """Return a masked display string revealing only the last four alphanumeric characters."""
    alphanumeric = "".join(ch for ch in normalized_value if ch.isalnum())
    if len(alphanumeric) <= 4:
        return "****"
    return f"****{alphanumeric[-4:]}"


def encrypt_driving_licence(value: str, *, key: str | None = None) -> tuple[str, str]:
    """Validate, encrypt, and mask a driving licence number using FIELD_ENCRYPTION_KEY."""
    normalized = normalize_driving_licence(value)
    cipher = build_fernet(key)
    ciphertext = cipher.encrypt(normalized.encode("utf-8")).decode("ascii")
    return ciphertext, mask_driving_licence(normalized)


def decrypt_driving_licence(ciphertext: str, *, key: str | None = None) -> str:
    """Decrypt a stored driving licence ciphertext without exposing keys or failing silently."""
    if not ciphertext or not isinstance(ciphertext, str):
        raise FieldEncryptionError("No encrypted driving licence record is present.")
    cipher = build_fernet(key)
    try:
        return cipher.decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeDecodeError) as exc:
        raise FieldEncryptionError(
            "Unable to decrypt the stored driving licence number with the configured FIELD_ENCRYPTION_KEY."
        ) from exc
