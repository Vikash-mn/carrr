from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import logging
import math
import secrets

from sqlalchemy import func, select, text, update
from sqlalchemy.orm import Session, joinedload

from backend.config import get_settings
from backend.contact_normalization import normalize_email
from backend.models import Admin, Booking, BookingHandoverChallenge, Car, NotificationOutbox
from backend.security import _as_utc, token_digest
from backend.services.audit import record_audit_event
from backend.services.notification_providers import DeliveryError, send_resend_handover_otp
from backend.services.notifications import queue_notification

logger = logging.getLogger("catrent.handover")


class HandoverError(Exception):
    def __init__(self, message: str, *, status_code: int = 400, retry_after: int | None = None):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.retry_after = retry_after


def _lock_handover(db: Session, booking_id: int) -> None:
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    elif db.bind and db.bind.dialect.name == "postgresql":
        key_material = f"booking-handover:{booking_id}"
        lock_key = int.from_bytes(hashlib.sha256(key_material.encode("utf-8")).digest()[:8], "big", signed=True)
        db.execute(text("SELECT pg_advisory_xact_lock(:lock_key)"), {"lock_key": lock_key})


def _handover_otp_digest(challenge: BookingHandoverChallenge, code: str) -> str:
    context = f"{challenge.id}:{challenge.booking_id}:{challenge.resend_count}:{code}"
    return token_digest(f"booking-handover-otp:{context}")


def _validate_handover_eligibility(booking: Booking | None, car: Car | None) -> None:
    if booking is None:
        raise HandoverError("Booking not found.", status_code=404)
    if booking.handover_completed_at is not None:
        raise HandoverError("Vehicle handover has already been completed for this booking.", status_code=409)
    if booking.status != "confirmed":
        raise HandoverError(
            "Only confirmed bookings are eligible for vehicle handover.",
            status_code=409,
        )
    if booking.payment_status != "paid":
        raise HandoverError(
            "Booking payment status must be paid before vehicle handover.",
            status_code=409,
        )
    if (
        car is None
        or not car.is_active
        or not car.is_available
        or car.maintenance_status != "operational"
    ):
        raise HandoverError(
            "This vehicle is currently inactive, unavailable, or under maintenance.",
            status_code=409,
        )


def _deliver_handover_otp(
    settings,
    recipient: str,
    booking_reference: str,
    car_name: str,
    otp: str,
    expiry_minutes: int,
    challenge_id: int,
):
    return send_resend_handover_otp(
        settings,
        recipient,
        booking_reference,
        car_name,
        otp,
        expiry_minutes,
        idempotency_key=f"booking-handover-otp/{challenge_id}",
    )


def send_handover_otp(
    db: Session,
    booking_id: int,
    admin: Admin,
    *,
    remote_ip: str = "",
) -> dict[str, object]:
    """Generate and email a fresh 6-digit pickup handover OTP for a confirmed paid booking."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    _lock_handover(db, booking_id)

    booking = db.scalar(
        select(Booking)
        .options(joinedload(Booking.car).joinedload(Car.images))
        .where(Booking.id == booking_id)
        .with_for_update()
    )
    car = (
        db.scalar(select(Car).where(Car.id == booking.car_id).with_for_update())
        if booking is not None
        else None
    )
    try:
        _validate_handover_eligibility(booking, car)
    except HandoverError as exc:
        if booking is not None:
            record_audit_event(
                db,
                admin=admin,
                action="handover_otp_send_blocked",
                outcome="blocked",
                target_type="booking",
                target_id=booking.id,
                ip_address=remote_ip,
                metadata={"booking_reference": booking.booking_reference, "reason": exc.message},
            )
            db.commit()
        else:
            db.rollback()
        raise

    recipient = normalize_email(booking.email)
    if not recipient:
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_send_blocked",
            outcome="blocked",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "reason": "missing_customer_email"},
        )
        db.commit()
        raise HandoverError("A valid customer email address is required before sending a handover OTP.", status_code=422)

    total_issued = (
        db.scalar(
            select(func.count(BookingHandoverChallenge.id)).where(
                BookingHandoverChallenge.booking_id == booking.id
            )
        )
        or 0
    )
    max_total = 1 + settings.handover_otp_max_resends
    if total_issued >= max_total:
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_send_blocked",
            outcome="blocked",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "reason": "max_resends_reached"},
        )
        db.commit()
        raise HandoverError(
            "Maximum handover OTP resend limit has been reached for this booking.",
            status_code=429,
            retry_after=settings.handover_otp_lockout_minutes * 60,
        )

    latest = db.scalar(
        select(BookingHandoverChallenge)
        .where(BookingHandoverChallenge.booking_id == booking.id)
        .order_by(BookingHandoverChallenge.created_at.desc(), BookingHandoverChallenge.id.desc())
        .with_for_update()
    )
    if latest is not None:
        cooldown_until = _as_utc(latest.created_at) + timedelta(seconds=settings.handover_otp_resend_cooldown_seconds)
        if cooldown_until > now:
            retry_after = max(1, math.ceil((cooldown_until - now).total_seconds()))
            record_audit_event(
                db,
                admin=admin,
                action="handover_otp_send_blocked",
                outcome="blocked",
                target_type="booking",
                target_id=booking.id,
                ip_address=remote_ip,
                metadata={"booking_reference": booking.booking_reference, "reason": "cooldown"},
            )
            db.commit()
            raise HandoverError(
                "Please wait before issuing another handover OTP.",
                status_code=429,
                retry_after=retry_after,
            )

    # Invalidate any previously active handover OTP before generating a replacement.
    db.execute(
        update(BookingHandoverChallenge)
        .where(
            BookingHandoverChallenge.booking_id == booking.id,
            BookingHandoverChallenge.consumed_at.is_(None),
        )
        .values(otp_hash=None, consumed_at=now)
    )

    otp = f"{secrets.randbelow(1_000_000):06d}"
    expires_at = now + timedelta(minutes=settings.handover_otp_expiry_minutes)
    challenge = BookingHandoverChallenge(
        booking_id=booking.id,
        otp_hash=None,
        attempts=0,
        resend_count=total_issued,
        created_by_admin_id=admin.id,
        created_at=now,
        expires_at=expires_at,
    )
    db.add(challenge)
    db.flush()
    challenge.otp_hash = _handover_otp_digest(challenge, otp)
    challenge_id = challenge.id

    outbox_row = NotificationOutbox(
        booking_id=booking.id,
        event_key=f"booking:{booking.id}:handover_otp:{challenge_id}",
        event_type="handover_otp",
        channel="email",
        recipient_email=booking.email,
        template_name="handover_otp",
        template_language=settings.whatsapp_template_language,
        payload={
            "booking_reference": booking.booking_reference,
            "car_name": car.name,
            "expires_minutes": settings.handover_otp_expiry_minutes,
        },
        status="sending",
        attempts=1,
    )
    db.add(outbox_row)
    db.commit()

    try:
        receipt = _deliver_handover_otp(
            settings,
            booking.email,
            booking.booking_reference,
            car.name,
            otp,
            settings.handover_otp_expiry_minutes,
            challenge_id,
        )
    except DeliveryError as exc:
        logger.warning("Handover OTP delivery failed (%s): %s", type(exc).__name__, exc.safe_message)
        stored_challenge = db.get(BookingHandoverChallenge, challenge_id)
        if stored_challenge is not None:
            stored_challenge.otp_hash = None
            stored_challenge.consumed_at = datetime.now(timezone.utc)
        stored_outbox = db.get(NotificationOutbox, outbox_row.id)
        if stored_outbox is not None:
            stored_outbox.status = "unknown" if exc.unknown else "failed"
            stored_outbox.last_error = exc.safe_message[:1000]
            stored_outbox.updated_at = datetime.now(timezone.utc)
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_send",
            outcome="failure",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "error": exc.safe_message},
        )
        db.commit()
        raise HandoverError(
            "Unable to deliver handover OTP email. Check email configuration and notification logs.",
            status_code=503,
        ) from exc
    except Exception as exc:
        logger.warning("Handover OTP delivery failed (%s)", type(exc).__name__)
        stored_challenge = db.get(BookingHandoverChallenge, challenge_id)
        if stored_challenge is not None:
            stored_challenge.otp_hash = None
            stored_challenge.consumed_at = datetime.now(timezone.utc)
        stored_outbox = db.get(NotificationOutbox, outbox_row.id)
        if stored_outbox is not None:
            stored_outbox.status = "unknown"
            stored_outbox.last_error = "Email delivery outcome could not be verified."
            stored_outbox.updated_at = datetime.now(timezone.utc)
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_send",
            outcome="failure",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference},
        )
        db.commit()
        raise HandoverError(
            "Unable to deliver handover OTP email. Check email configuration and notification logs.",
            status_code=503,
        ) from exc

    stored_outbox = db.get(NotificationOutbox, outbox_row.id)
    if stored_outbox is not None:
        stored_outbox.status = "sent"
        stored_outbox.provider_message_id = receipt.provider_message_id
        stored_outbox.updated_at = datetime.now(timezone.utc)
    record_audit_event(
        db,
        admin=admin,
        action="handover_otp_send",
        outcome="success",
        target_type="booking",
        target_id=booking.id,
        ip_address=remote_ip,
        metadata={"booking_reference": booking.booking_reference, "challenge_id": challenge_id},
    )
    db.commit()
    return {
        "booking_reference": booking.booking_reference,
        "expires_at": expires_at,
        "resends_remaining": max(0, max_total - (total_issued + 1)),
        "message": "Handover OTP sent to the customer's registered email address.",
    }


def verify_handover_otp(
    db: Session,
    booking_id: int,
    code: str,
    admin: Admin,
    *,
    remote_ip: str = "",
) -> dict[str, object]:
    """Atomically verify a pickup handover OTP and mark the vehicle handed over."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    _lock_handover(db, booking_id)

    booking = db.scalar(
        select(Booking)
        .options(joinedload(Booking.car).joinedload(Car.images))
        .where(Booking.id == booking_id)
        .with_for_update()
    )
    car = (
        db.scalar(select(Car).where(Car.id == booking.car_id).with_for_update())
        if booking is not None
        else None
    )
    try:
        _validate_handover_eligibility(booking, car)
    except HandoverError as exc:
        if booking is not None:
            record_audit_event(
                db,
                admin=admin,
                action="handover_otp_verify_failed",
                outcome="blocked",
                target_type="booking",
                target_id=booking.id,
                ip_address=remote_ip,
                metadata={"booking_reference": booking.booking_reference, "reason": exc.message},
            )
            db.commit()
        else:
            db.rollback()
        raise

    challenge = db.scalar(
        select(BookingHandoverChallenge)
        .where(BookingHandoverChallenge.booking_id == booking.id)
        .order_by(BookingHandoverChallenge.created_at.desc(), BookingHandoverChallenge.id.desc())
        .with_for_update()
    )
    if challenge is None:
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_verify_failed",
            outcome="failure",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "reason": "no_active_otp"},
        )
        db.commit()
        raise HandoverError("Invalid or expired handover verification code.", status_code=401)

    if challenge.locked_until is not None and _as_utc(challenge.locked_until) > now:
        retry_after = max(1, math.ceil((_as_utc(challenge.locked_until) - now).total_seconds()))
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_locked",
            outcome="blocked",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "challenge_id": challenge.id},
        )
        db.commit()
        raise HandoverError(
            "Handover OTP verification is temporarily locked. Issue a new handover OTP to continue.",
            status_code=429,
            retry_after=retry_after,
        )

    if challenge.consumed_at is not None or challenge.otp_hash is None:
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_verify_failed",
            outcome="failure",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "reason": "already_consumed"},
        )
        db.commit()
        raise HandoverError("Invalid or expired handover verification code.", status_code=401)

    if _as_utc(challenge.expires_at) <= now:
        challenge.consumed_at = now
        challenge.otp_hash = None
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_verify_failed",
            outcome="failure",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "reason": "expired"},
        )
        db.commit()
        raise HandoverError("Invalid or expired handover verification code.", status_code=401)

    if challenge.attempts >= settings.handover_otp_max_attempts:
        challenge.locked_until = now + timedelta(minutes=settings.handover_otp_lockout_minutes)
        challenge.consumed_at = now
        challenge.otp_hash = None
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_locked",
            outcome="blocked",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={"booking_reference": booking.booking_reference, "challenge_id": challenge.id},
        )
        db.commit()
        raise HandoverError(
            "Too many incorrect OTP attempts. Issue a new handover OTP to continue.",
            status_code=429,
            retry_after=settings.handover_otp_lockout_minutes * 60,
        )

    expected = challenge.otp_hash
    submitted = _handover_otp_digest(challenge, code)
    if not hmac.compare_digest(expected, submitted):
        challenge.attempts += 1
        if challenge.attempts >= settings.handover_otp_max_attempts:
            challenge.locked_until = now + timedelta(minutes=settings.handover_otp_lockout_minutes)
            challenge.consumed_at = now
            challenge.otp_hash = None
            record_audit_event(
                db,
                admin=admin,
                action="handover_otp_locked",
                outcome="blocked",
                target_type="booking",
                target_id=booking.id,
                ip_address=remote_ip,
                metadata={
                    "booking_reference": booking.booking_reference,
                    "challenge_id": challenge.id,
                    "attempts": challenge.attempts,
                },
            )
            db.commit()
            raise HandoverError(
                "Too many incorrect OTP attempts. Handover verification is locked; issue a new OTP to continue.",
                status_code=429,
                retry_after=settings.handover_otp_lockout_minutes * 60,
            )
        record_audit_event(
            db,
            admin=admin,
            action="handover_otp_verify_failed",
            outcome="failure",
            target_type="booking",
            target_id=booking.id,
            ip_address=remote_ip,
            metadata={
                "booking_reference": booking.booking_reference,
                "challenge_id": challenge.id,
                "attempts": challenge.attempts,
            },
        )
        db.commit()
        raise HandoverError("Invalid or expired handover verification code.", status_code=401)

    # Consume OTP and complete handover atomically in the same transaction.
    challenge.attempts += 1
    challenge.consumed_at = now
    challenge.consumed_by_admin_id = admin.id
    challenge.otp_hash = None
    booking.handover_completed_at = now
    booking.handover_admin_id = admin.id
    booking.updated_at = now

    queue_notification(db, booking, "booking_handed_over")
    record_audit_event(
        db,
        admin=admin,
        action="handover_otp_verify_success",
        outcome="success",
        target_type="booking",
        target_id=booking.id,
        ip_address=remote_ip,
        metadata={
            "booking_reference": booking.booking_reference,
            "challenge_id": challenge.id,
        },
    )
    db.commit()
    return {
        "booking_reference": booking.booking_reference,
        "handover_completed": True,
        "handover_completed_at": now,
        "handover_admin_id": admin.id,
        "message": "Vehicle handed over successfully.",
    }

