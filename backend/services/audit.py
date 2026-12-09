from contextvars import ContextVar
from datetime import datetime, timezone
import logging
import re

from sqlalchemy.orm import Session

from backend.models import Admin, AdminAuditLog

logger = logging.getLogger("catrent.audit")

_correlation_id_var: ContextVar[str] = ContextVar("catrent_correlation_id", default="")

_SENSITIVE_METADATA_KEYS = frozenset({
    "password",
    "password_hash",
    "new_password",
    "current_password",
    "otp",
    "code",
    "otp_hash",
    "token",
    "session_token",
    "secret",
    "secret_key",
    "api_key",
    "access_key",
    "secret_access_key",
    "captcha_token",
    "driving_licence",
    "driving_licence_number",
    "driving_licence_encrypted",
    "dl_number",
    "licence_number",
})


def set_correlation_id(correlation_id: str) -> object:
    """Bind the current request correlation ID to contextvar storage."""
    clean = re.sub(r"[^A-Za-z0-9_.-]", "", correlation_id)[:64]
    return _correlation_id_var.set(clean)


def reset_correlation_id(token: object) -> None:
    """Restore previous request correlation ID context."""
    _correlation_id_var.reset(token)


def get_correlation_id() -> str:
    """Return the active request correlation ID if any."""
    return _correlation_id_var.get("")


def _sanitize_metadata(metadata: dict[str, object] | None) -> dict[str, object]:
    if not metadata:
        return {}
    cleaned: dict[str, object] = {}
    for key, value in metadata.items():
        key_str = str(key)[:64]
        lower_key = key_str.casefold()
        if any(sensitive in lower_key for sensitive in _SENSITIVE_METADATA_KEYS):
            continue
        if isinstance(value, (bool, int, float)) or value is None:
            cleaned[key_str] = value
        elif isinstance(value, str):
            cleaned[key_str] = value[:240]
        elif isinstance(value, (list, tuple)):
            cleaned[key_str] = [str(item)[:80] for item in value[:20]]
        else:
            cleaned[key_str] = str(value)[:240]
    return cleaned


def record_audit_event(
    db: Session,
    *,
    action: str,
    outcome: str,
    admin: Admin | None = None,
    actor_username: str | None = None,
    target_type: str = "",
    target_id: str | int = "",
    ip_address: str = "",
    metadata: dict[str, object] | None = None,
    correlation_id: str | None = None,
) -> AdminAuditLog:
    """Append an immutable audit log record inside the caller's database session."""
    entry = AdminAuditLog(
        admin_id=admin.id if admin is not None else None,
        actor_username=(actor_username or (admin.username if admin is not None else "") or "")[:80],
        action=action[:64],
        target_type=str(target_type)[:40],
        target_id=str(target_id)[:64],
        outcome=outcome[:20],
        correlation_id=(correlation_id if correlation_id is not None else get_correlation_id())[:64],
        ip_address=(ip_address or "")[:64],
        metadata_json=_sanitize_metadata(metadata),
        created_at=datetime.now(timezone.utc),
    )
    db.add(entry)
    return entry
