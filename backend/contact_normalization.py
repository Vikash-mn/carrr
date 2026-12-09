"""Canonicalize customer contact input before storing or comparing it."""
import re


def normalize_phone(value: str | None) -> str | None:
    if not value:
        return None
    raw = value.strip()
    if not re.fullmatch(r"\+?[0-9\s().-]+", raw):
        return None
    digits = "".join(character for character in raw if character.isdigit())
    if digits.startswith("00"):
        digits = digits[2:]
    elif not raw.startswith("+") and len(digits) < 11:
        # A short unprefixed number has no reliable country code to normalize.
        return None
    if not 8 <= len(digits) <= 15 or digits.startswith("0"):
        return None
    return f"+{digits}"


def normalize_email(value: str | None) -> str | None:
    if value is None:
        return None
    normalized = value.strip().casefold()
    return normalized or None
