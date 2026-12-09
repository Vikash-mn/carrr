import hashlib
import hmac
import logging
import math
import secrets
from datetime import datetime, timedelta, timezone

from fastapi import Request, Response
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session, joinedload, selectinload

from backend.contact_normalization import normalize_email
from backend.config import get_settings
from backend.models import Booking, BookingTrackingChallenge, BookingTrackingSession, Car
from backend.security import token_digest
from backend.services.availability import as_utc
from backend.services.notification_providers import DeliveryError, send_resend_otp
from backend.services.object_storage import resolve_image_url


TRACKING_COOKIE_NAME = "catrent_booking_tracking"
TRACKING_GENERIC_MESSAGE = (
    "We can't confirm delivery here. If the booking details match, check your registered email inbox and spam folder. "
    "If no code arrives, wait 60 seconds before trying again."
)
TRACKING_RATE_WINDOW = timedelta(minutes=15)


def _digest(purpose: str, value: str) -> str:
    # token_digest uses the deployment secret (and a process-local key only in development).
    return token_digest(f"{purpose}:{value}")


def _begin_write_lock(db: Session, rate_keys: tuple[str, ...] = ()) -> None:
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    elif db.bind and db.bind.dialect.name == "postgresql":
        for key in sorted(rate_keys):
            lock_key = int.from_bytes(hashlib.sha256(key.encode("utf-8")).digest()[:8], "big", signed=True)
            db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def _lock_booking_challenges(db: Session, booking_id: int) -> None:
    if db.bind and db.bind.dialect.name == "postgresql":
        key_material = f"booking-tracking-booking:{booking_id}"
        lock_key = int.from_bytes(hashlib.sha256(key_material.encode("utf-8")).digest()[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def _otp_digest(challenge: BookingTrackingChallenge, code: str) -> str:
    # Bind the code to this challenge, booking, delivery channel, and the
    # keyed hash of the requested reference/destination tuple.
    context = (
        f"{challenge.id}:{challenge.booking_id}:{challenge.delivery_channel}:"
        f"{challenge.rate_key_hash}:{code}"
    )
    return _digest("booking-tracking-otp", context)


def _deliver_tracking_otp(settings, recipient: str, reference: str, otp: str, challenge_id: int) -> None:
    send_resend_otp(
        settings,
        recipient,
        reference,
        otp,
        settings.booking_otp_expiry_minutes,
        idempotency_key=f"booking-tracking-otp/{challenge_id}",
    )


def request_tracking_otp(
    db: Session,
    reference: str,
    email: str,
    remote_ip: str,
) -> tuple[str, int | None]:
    settings = get_settings()
    normalized_email = normalize_email(email)
    if not normalized_email:
        raise ValueError("A valid registered email address is required.")
    now = datetime.now(timezone.utc)
    challenge_token = secrets.token_urlsafe(32)
    otp = f"{secrets.randbelow(1_000_000):06d}"
    rate_key_hash = _digest("booking-tracking-rate", f"{reference}:email:{normalized_email}")
    ip_key_hash = _digest("booking-tracking-ip", remote_ip[:128])
    token_hash = _digest("booking-tracking-challenge", challenge_token)
    cutoff = now - TRACKING_RATE_WINDOW
    cooldown = timedelta(seconds=settings.booking_otp_resend_cooldown_seconds)

    _begin_write_lock(db, (rate_key_hash, ip_key_hash))
    by_identity = db.scalar(select(func.count(BookingTrackingChallenge.id)).where(
        BookingTrackingChallenge.rate_key_hash == rate_key_hash,
        BookingTrackingChallenge.created_at >= cutoff,
    )) or 0
    by_ip = db.scalar(select(func.count(BookingTrackingChallenge.id)).where(
        BookingTrackingChallenge.ip_key_hash == ip_key_hash,
        BookingTrackingChallenge.created_at >= cutoff,
    )) or 0
    latest_request = db.scalar(select(func.max(BookingTrackingChallenge.created_at)).where(
        BookingTrackingChallenge.rate_key_hash == rate_key_hash,
    ))
    if latest_request is not None:
        seconds_left = math.ceil((as_utc(latest_request) + cooldown - now).total_seconds())
        if seconds_left > 0:
            db.rollback()
            return "", seconds_left
    if by_identity >= settings.booking_otp_request_limit or by_ip >= settings.booking_otp_ip_request_limit:
        db.rollback()
        return "", int(TRACKING_RATE_WINDOW.total_seconds())

    booking = db.scalar(select(Booking).options(joinedload(Booking.car)).where(Booking.booking_reference == reference))
    if booking and (
        booking.public_access_revoked_at is not None
        or as_utc(booking.public_access_expires_at) <= now
    ):
        booking = None
    if booking:
        registered_contact = normalize_email(booking.email)
        if registered_contact != normalized_email:
            booking = None

    if booking:
        _lock_booking_challenges(db, booking.id)
        # A newly requested code replaces any still-active code for this booking,
        # including a challenge issued through the retired SMS flow.
        db.execute(update(BookingTrackingChallenge).where(
            BookingTrackingChallenge.booking_id == booking.id,
            BookingTrackingChallenge.consumed_at.is_(None),
        ).values(otp_hash=None, consumed_at=now))

    challenge = BookingTrackingChallenge(
        booking_id=booking.id if booking else None,
        challenge_token_hash=token_hash,
        otp_hash=None,
        delivery_channel="email",
        rate_key_hash=rate_key_hash,
        ip_key_hash=ip_key_hash,
        attempts=0,
        created_at=now,
        expires_at=now + timedelta(minutes=settings.booking_otp_expiry_minutes),
    )
    db.add(challenge)
    db.flush()
    if booking:
        challenge.otp_hash = _otp_digest(challenge, otp)
    challenge_id = challenge.id
    db.commit()

    if booking:
        try:
            _deliver_tracking_otp(settings, booking.email, reference, otp, challenge_id)
        except DeliveryError as exc:
            challenge.otp_hash = None
            challenge.consumed_at = datetime.now(timezone.utc)
            db.commit()
            # DeliveryError messages are deliberately sanitized by provider adapters:
            # they contain failure categories/codes but never recipient or credentials.
            logging.getLogger("catrent.tracking").warning(
                "Booking OTP delivery failed channel=email (%s): %s",
                type(exc).__name__, exc.safe_message,
            )
        except Exception as exc:
            challenge.otp_hash = None
            challenge.consumed_at = datetime.now(timezone.utc)
            db.commit()
            logging.getLogger("catrent.tracking").warning("Booking OTP delivery failed (%s)", type(exc).__name__)
    return challenge_token, None


def verify_tracking_otp(db: Session, challenge_token: str, code: str, response: Response) -> bool:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    _begin_write_lock(db)
    token_hash = _digest("booking-tracking-challenge", challenge_token)
    # On PostgreSQL, acquire the same booking lock used by OTP issuance before
    # locking the challenge row. This keeps invalidation, verification, and
    # session replacement in one consistent lock order across app instances.
    preview = db.scalar(select(BookingTrackingChallenge).where(
        BookingTrackingChallenge.challenge_token_hash == token_hash,
    ))
    if preview and preview.booking_id:
        _lock_booking_challenges(db, preview.booking_id)
    challenge = db.scalar(select(BookingTrackingChallenge).where(
        BookingTrackingChallenge.challenge_token_hash == token_hash,
    ).with_for_update())
    if not challenge:
        db.rollback()
        return False
    if (
        challenge.delivery_channel != "email"
        or challenge.consumed_at is not None
        or as_utc(challenge.expires_at) <= now
        or challenge.attempts >= settings.booking_otp_max_attempts
    ):
        db.rollback()
        return False
    challenge.attempts += 1
    expected = challenge.otp_hash
    submitted = _otp_digest(challenge, code)
    if not challenge.booking_id or not expected or not hmac.compare_digest(expected, submitted):
        if challenge.attempts >= settings.booking_otp_max_attempts:
            challenge.consumed_at = now
            challenge.otp_hash = None
        db.commit()
        return False

    challenge.consumed_at = now
    challenge.otp_hash = None
    session_token = secrets.token_urlsafe(48)
    # A new successful verification replaces all older browser sessions for
    # this booking, including any token copied from another device.
    db.execute(delete(BookingTrackingSession).where(
        BookingTrackingSession.booking_id == challenge.booking_id,
    ))
    session = BookingTrackingSession(
        booking_id=challenge.booking_id,
        token_hash=_digest("booking-tracking-session", session_token),
        created_at=now,
        expires_at=now + timedelta(minutes=settings.booking_otp_session_minutes),
    )
    db.add(session)
    db.commit()
    response.set_cookie(
        TRACKING_COOKIE_NAME,
        session_token,
        max_age=settings.booking_otp_session_minutes * 60,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="strict",
        path="/api/bookings/tracking",
    )
    return True


def _customer_status(booking: Booking, now: datetime) -> str:
    if booking.status == "hold" and booking.hold_expires_at and as_utc(booking.hold_expires_at) <= now:
        return "expired"
    return booking.status


def _status_label(status: str) -> str:
    labels = {
        "pending": "Booking submitted · awaiting review",
        "hold": "On hold",
        "confirmed": "Confirmed",
        "rejected": "Not approved",
        "cancelled": "Cancelled",
        "completed": "Completed",
        "expired": "Hold expired",
    }
    return labels.get(status, status.replace("_", " ").title())


def tracking_booking_for_request(db: Session, request: Request) -> Booking | None:
    token = request.cookies.get(TRACKING_COOKIE_NAME)
    if not token:
        return None
    now = datetime.now(timezone.utc)
    token_hash = _digest("booking-tracking-session", token)
    session = db.scalar(select(BookingTrackingSession).where(
        BookingTrackingSession.token_hash == token_hash,
        BookingTrackingSession.expires_at > now,
    ))
    if not session:
        return None
    return db.scalar(select(Booking).options(
        joinedload(Booking.car).joinedload(Car.images),
        selectinload(Booking.status_history),
    ).where(
        Booking.id == session.booking_id,
        Booking.public_access_revoked_at.is_(None),
        Booking.public_access_expires_at > now,
    ))


def tracking_booking_payload(booking: Booking) -> dict[str, object]:
    now = datetime.now(timezone.utc)
    current = _customer_status(booking, now)
    history = list(booking.status_history or [])
    timeline: list[dict[str, object]] = []
    if history:
        for item in history:
            timeline.append({
                "status": item.status,
                "label": _status_label(item.status),
                "at": as_utc(item.created_at),
            })
    else:
        # Pre-migration bookings have no reliable prior transition timestamps.
        # Show their current state without inventing a history event.
        timeline.append({"status": current, "label": f"Current status: {_status_label(current)}", "at": None})
    if current == "expired" and not any(item["status"] == "expired" for item in timeline):
        timeline.append({"status": "expired", "label": _status_label("expired"), "at": as_utc(booking.hold_expires_at)})
    if not any(item["status"] == current for item in timeline):
        timeline.append({"status": current, "label": _status_label(current), "at": as_utc(booking.updated_at)})
    if booking.handover_completed_at is not None:
        timeline.append({
            "status": "handed_over",
            "label": "Vehicle handed over successfully.",
            "at": as_utc(booking.handover_completed_at),
        })
    if timeline:
        for item in timeline:
            item["is_current"] = item["status"] == ("handed_over" if booking.handover_completed_at and current == "confirmed" else current)
    images = sorted(booking.car.images, key=lambda image: (not image.is_primary, image.display_order))
    primary = next((image.image_path for image in images if image.is_primary), None)
    if primary is None and images:
        primary = images[0].image_path
    return {
        "booking_reference": booking.booking_reference,
        "customer_name": booking.customer_name,
        "car_name": booking.car.name,
        "car_image": resolve_image_url(primary) if primary else None,
        "pickup_datetime": as_utc(booking.pickup_datetime),
        "return_datetime": as_utc(booking.return_datetime),
        "status": current,
        "payment_status": booking.payment_status,
        "handover_completed": booking.handover_completed_at is not None,
        "handover_completed_at": as_utc(booking.handover_completed_at) if booking.handover_completed_at else None,
        "handover_status_message": "Vehicle handed over successfully." if booking.handover_completed_at else None,
        "rental_amount": booking.rental_amount_estimate,
        "extra_charges": booking.extra_charges_snapshot,
        "discount": booking.discount_snapshot,
        "security_deposit": booking.security_deposit_snapshot,
        "total_amount": booking.final_total_snapshot,
        "customer_safe_remarks": booking.customer_safe_remarks,
        "updated_at": as_utc(booking.updated_at),
        "timeline": timeline,
    }
