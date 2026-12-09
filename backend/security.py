from collections import OrderedDict
import hashlib
import hmac
import ipaddress
import json
import secrets
from datetime import datetime, timedelta, timezone
from math import ceil
from threading import Lock
from time import monotonic
from urllib.parse import urlencode
from urllib.request import Request as UrlRequest, urlopen

from fastapi import Depends, HTTPException, Request, Response, status
from pwdlib import PasswordHash
from sqlalchemy import delete, func, select, text
from sqlalchemy.orm import Session

from backend.config import Settings, get_settings
from backend.database import get_db
from backend.models import Admin, AdminSession, SecurityRateLimit

password_hash = PasswordHash.recommended()
_local_session_key = secrets.token_bytes(32)
_DUMMY_PASSWORD_HASH = password_hash.hash(secrets.token_urlsafe(32))
_LOGIN_WINDOW_SECONDS = 15 * 60
_LOGIN_PER_IDENTITY = 5
_LOGIN_PER_IP = 25
_MAX_IN_MEMORY_RATE_KEYS = 10_000
_admin_login_attempts: OrderedDict[str, list[float]] = OrderedDict()
_admin_login_attempts_lock = Lock()


def _parse_trusted_proxy_networks(raw_proxies: str) -> tuple[ipaddress._BaseNetwork, ...]:
    networks = []
    for item in (raw_proxies or "").split(","):
        candidate = item.strip()
        if not candidate:
            continue
        try:
            networks.append(ipaddress.ip_network(candidate, strict=False))
        except ValueError:
            continue
    return tuple(networks)


def _is_ip_in_networks(ip_str: str, networks: tuple[ipaddress._BaseNetwork, ...]) -> bool:
    if not ip_str or not networks:
        return False
    try:
        ip_obj = ipaddress.ip_address(ip_str)
    except ValueError:
        return False
    return any(ip_obj in net for net in networks)


def extract_client_ip(request: Request, settings: Settings | None = None) -> str:
    """Resolve client IP without trusting arbitrary X-Forwarded-For headers."""
    cfg = settings or get_settings()
    peer_ip = request.client.host if request.client and request.client.host else "unknown"
    trusted_proxies = _parse_trusted_proxy_networks(getattr(cfg, "trusted_proxy_ips", ""))
    if not trusted_proxies or not _is_ip_in_networks(peer_ip, trusted_proxies):
        return peer_ip

    forwarded_for = request.headers.get("x-forwarded-for", "")
    if not forwarded_for:
        return peer_ip

    hops = [part.strip() for part in forwarded_for.split(",") if part.strip()]
    for hop in reversed(hops):
        try:
            ip_obj = ipaddress.ip_address(hop)
        except ValueError:
            # Stop on malformed entries instead of accepting earlier spoofable values.
            return peer_ip
        if not any(ip_obj in net for net in trusted_proxies):
            return str(ip_obj)
    return peer_ip


def hash_password(password: str) -> str:
    return password_hash.hash(password)


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        return password_hash.verify(password, stored_hash)
    except Exception:
        return False


def verify_admin_password(password: str, stored_hash: str | None) -> bool:
    """Use an Argon2 dummy hash for unknown users to reduce timing leaks."""
    is_known_admin = stored_hash is not None
    valid = verify_password(password, stored_hash or _DUMMY_PASSWORD_HASH)
    return is_known_admin and valid


def verify_admin_captcha(token: str | None, remote_ip: str, request_hostname: str) -> bool:
    """Verify Turnstile server-side. CAPTCHA is optional only in development."""
    settings = get_settings()
    if not settings.turnstile_site_key or not settings.turnstile_secret_key:
        return settings.environment.lower() != "production"
    if not token or len(token) > 2048:
        return False
    try:
        verification_request = UrlRequest(
            "https://challenges.cloudflare.com/turnstile/v0/siteverify",
            data=urlencode({"secret": settings.turnstile_secret_key, "response": token, "remoteip": remote_ip}).encode("ascii"),
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            method="POST",
        )
        with urlopen(verification_request, timeout=5) as response:
            result = json.loads(response.read(65536))
    except (OSError, ValueError):
        return False
    if not isinstance(result, dict) or result.get("success") is not True:
        return False
    verified_hostname = str(result.get("hostname", "")).rstrip(".").lower()
    expected_hostname = request_hostname.rstrip(".").lower()
    return (
        verified_hostname == expected_hostname
        and result.get("action") == "admin_login"
    )


def _rate_limit_lock(db: Session, bucket_hashes: tuple[str, ...]) -> None:
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    elif db.bind and db.bind.dialect.name == "postgresql":
        for key in sorted(bucket_hashes):
            lock_key = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
            db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def check_rate_limit_db(
    db: Session,
    bucket_keys: tuple[tuple[str, int, int], ...],
) -> int | None:
    """Atomically enforce one or more DB-backed sliding/fixed window limits across workers.

    Each tuple is (raw_bucket_key, limit, window_seconds).
    """
    now = datetime.now(timezone.utc)
    hashed_specs = [
        (token_digest(f"rate:{raw_key}"), limit, window_seconds)
        for raw_key, limit, window_seconds in bucket_keys
    ]
    _rate_limit_lock(db, tuple(bucket_hash for bucket_hash, _, _ in hashed_specs))

    # Periodically prune stale buckets older than 24 hours to keep table compact.
    db.execute(
        delete(SecurityRateLimit).where(SecurityRateLimit.updated_at < now - timedelta(hours=24))
    )

    rows_by_hash: dict[str, SecurityRateLimit | None] = {}
    delays: list[int] = []
    for bucket_hash, limit, window_seconds in hashed_specs:
        row = db.scalar(
            select(SecurityRateLimit).where(SecurityRateLimit.bucket_key_hash == bucket_hash)
        )
        rows_by_hash[bucket_hash] = row
        if row is not None:
            started = _as_utc(row.window_started_at)
            expires_at = started + timedelta(seconds=window_seconds)
            if expires_at > now and row.hit_count >= limit:
                delays.append(max(1, ceil((expires_at - now).total_seconds())))
    if delays:
        db.commit()
        return max(delays)

    for bucket_hash, _limit, window_seconds in hashed_specs:
        row = rows_by_hash[bucket_hash]
        if row is None or _as_utc(row.window_started_at) + timedelta(seconds=window_seconds) <= now:
            if row is None:
                db.add(SecurityRateLimit(
                    bucket_key_hash=bucket_hash,
                    window_started_at=now,
                    hit_count=1,
                    updated_at=now,
                ))
            else:
                row.window_started_at = now
                row.hit_count = 1
                row.updated_at = now
        else:
            row.hit_count += 1
            row.updated_at = now
    db.commit()
    return None


def _prune_memory_rate_buckets(now: float) -> None:
    for key in list(_admin_login_attempts):
        active = [at for at in _admin_login_attempts[key] if at > now - _LOGIN_WINDOW_SECONDS]
        if active:
            _admin_login_attempts[key] = active
        else:
            del _admin_login_attempts[key]
    while len(_admin_login_attempts) >= _MAX_IN_MEMORY_RATE_KEYS:
        _admin_login_attempts.popitem(last=False)


def begin_admin_login_attempt(remote_ip: str, username: str, db: Session | None = None) -> int | None:
    """Atomically throttle login attempts by IP and IP/username pair."""
    identity = username.strip().casefold()[:80]
    if db is not None:
        return check_rate_limit_db(
            db,
            (
                (f"login-ip:{remote_ip}", _LOGIN_PER_IP, _LOGIN_WINDOW_SECONDS),
                (f"login-id:{remote_ip}:{identity}", _LOGIN_PER_IDENTITY, _LOGIN_WINDOW_SECONDS),
            ),
        )

    now = monotonic()
    keys = ((f"ip:{remote_ip}", _LOGIN_PER_IP), (f"identity:{remote_ip}:{identity}", _LOGIN_PER_IDENTITY))
    with _admin_login_attempts_lock:
        if len(_admin_login_attempts) > 1000:
            _prune_memory_rate_buckets(now)
        delays = []
        for key, limit in keys:
            attempts = _admin_login_attempts.get(key, [])
            attempts[:] = [at for at in attempts if at > now - _LOGIN_WINDOW_SECONDS]
            if len(attempts) >= limit:
                delays.append(max(1, ceil(_LOGIN_WINDOW_SECONDS - (now - attempts[0]))))
        if delays:
            return max(delays)
        for key, _ in keys:
            bucket = _admin_login_attempts.setdefault(key, [])
            bucket.append(now)
            _admin_login_attempts.move_to_end(key)
        return None


def clear_admin_login_identity_attempts(remote_ip: str, username: str, db: Session | None = None) -> None:
    identity = username.strip().casefold()[:80]
    if db is not None:
        bucket_hash = token_digest(f"rate:login-id:{remote_ip}:{identity}")
        db.execute(delete(SecurityRateLimit).where(SecurityRateLimit.bucket_key_hash == bucket_hash))
        db.commit()
    with _admin_login_attempts_lock:
        _admin_login_attempts.pop(f"identity:{remote_ip}:{identity}", None)


def token_digest(token: str) -> str:
    configured_key = get_settings().secret_key
    secret = configured_key.encode("utf-8") if configured_key else _local_session_key
    return hmac.new(secret, token.encode("utf-8"), hashlib.sha256).hexdigest()


def create_session(db: Session, admin: Admin, response: Response) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    # Clean up expired sessions for this admin on sign-in.
    db.execute(
        delete(AdminSession).where(
            AdminSession.admin_id == admin.id,
            AdminSession.expires_at <= now,
        )
    )
    token = secrets.token_urlsafe(48)
    digest = token_digest(token)
    expires = now + timedelta(hours=settings.session_hours)
    db.add(AdminSession(admin_id=admin.id, token_hash=digest, expires_at=expires))
    db.commit()
    response.set_cookie(
        settings.session_cookie_name,
        token,
        max_age=settings.session_hours * 3600,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
    )
    return digest


def revoke_admin_sessions(db: Session, admin_id: int, *, keep_token_hash: str | None = None) -> None:
    stmt = delete(AdminSession).where(AdminSession.admin_id == admin_id)
    if keep_token_hash:
        stmt = stmt.where(AdminSession.token_hash != keep_token_hash)
    db.execute(stmt)


def active_master_exists(db: Session) -> bool:
    return (
        db.scalar(
            select(func.count(Admin.id)).where(
                Admin.role == "master",
                Admin.is_active.is_(True),
            )
        )
        or 0
    ) > 0


def get_current_admin(request: Request, db: Session = Depends(get_db)) -> Admin:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin sign-in required.")
    session = db.scalar(select(AdminSession).where(AdminSession.token_hash == token_digest(token)))
    now = datetime.now(timezone.utc)
    if (
        not session
        or _as_utc(session.expires_at) <= now
        or session.admin is None
        or not session.admin.is_active
        or session.admin.role not in {"master", "admin"}
    ):
        if session:
            db.delete(session)
            db.commit()
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin session expired. Please sign in again.")
    return session.admin


def require_master_admin(
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> Admin:
    if admin.role != "master":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Master administrator permission is required.",
        )
    if not active_master_exists(db):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="No active master administrator is configured.",
        )
    return admin


def clear_session(request: Request, response: Response, db: Session) -> int | None:
    settings = get_settings()
    token = request.cookies.get(settings.session_cookie_name)
    admin_id: int | None = None
    if token:
        session = db.scalar(select(AdminSession).where(AdminSession.token_hash == token_digest(token)))
        if session:
            admin_id = session.admin_id
            db.delete(session)
            db.commit()
    response.delete_cookie(settings.session_cookie_name, path="/", secure=settings.secure_cookies, httponly=True, samesite="lax")
    return admin_id


def _as_utc(value: datetime) -> datetime:
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)
