import hashlib
import hmac
import json
import logging
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import re
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session, joinedload

from backend.config import get_settings
from backend.database import SessionLocal
from backend.models import Booking, BookingTrackingChallenge, Car, NotificationOutbox, SiteSettings
from backend.services.availability import as_utc
from backend.services.notification_providers import DeliveryError, request_provider_json, send_resend_email, send_sms_template
from backend.services.object_storage import ObjectStorageError, resolve_image_url


EVENTS = {
    "booking_received",
    "booking_confirmed",
    "booking_handed_over",
    "booking_rejected",
    "booking_cancelled",
    "booking_modified",
    "booking_status_changed",
    "pickup_reminder",
    "return_reminder",
}
WHATSAPP_TEMPLATE_SETTINGS = {
    "booking_received": "whatsapp_template_booking_received",
    "booking_confirmed": "whatsapp_template_booking_confirmed",
    "booking_handed_over": "whatsapp_template_booking_status_changed",
    "booking_rejected": "whatsapp_template_booking_rejected",
    "booking_cancelled": "whatsapp_template_booking_cancelled",
    "booking_modified": "whatsapp_template_booking_modified",
    "booking_status_changed": "whatsapp_template_booking_status_changed",
    "pickup_reminder": "whatsapp_template_pickup_reminder",
    "return_reminder": "whatsapp_template_return_reminder",
}
SMS_TEMPLATE_SETTINGS = {
    "booking_received": "msg91_template_booking_received",
    "booking_confirmed": "msg91_template_booking_confirmed",
    "booking_handed_over": "msg91_template_booking_status_changed",
    "booking_rejected": "msg91_template_booking_rejected",
    "booking_cancelled": "msg91_template_booking_cancelled",
    "booking_modified": "msg91_template_booking_modified",
    "booking_status_changed": "msg91_template_booking_status_changed",
    "pickup_reminder": "msg91_template_pickup_reminder",
    "return_reminder": "msg91_template_return_reminder",
}
EMAIL_TITLES = {
    "booking_received": "Booking request received. We will review it and update you shortly.",
    "booking_confirmed": "Your booking is confirmed. Present the handover OTP to the authorized SunnyBhai representative when collecting the vehicle.",
    "booking_handed_over": "Vehicle handed over successfully.",
    "booking_rejected": "We could not approve this booking request. Please contact us if you need help.",
    "booking_cancelled": "This booking has been cancelled. Contact us if you need assistance.",
    "booking_modified": "The pickup or return details on this booking have changed.",
    "booking_status_changed": "The status of this booking has changed.",
    "pickup_reminder": "Your pickup time is approaching. Please arrive at the agreed pickup location on time.",
    "return_reminder": "Your return time is approaching. Please return the car at the agreed time.",
}


def _local_datetime(value: datetime) -> str:
    timezone_name = get_settings().business_timezone
    return as_utc(value).astimezone(ZoneInfo(timezone_name)).strftime("%d %b %Y, %I:%M %p")


def _safe_reason(booking: Booking) -> str:
    return (booking.customer_safe_remarks or "Please contact us for assistance.").strip()[:40]


def _sms_variables(event_type: str, booking: Booking) -> dict[str, str]:
    reference = booking.booking_reference[:40]
    if event_type == "booking_received":
        return {"var1": reference}
    if event_type == "booking_rejected":
        return {"var1": reference, "var2": _safe_reason(booking)}
    if event_type == "booking_confirmed":
        detail = f"{booking.car.name}; pickup {_local_datetime(booking.pickup_datetime)}"
        return {"var1": reference, "var2": detail[:40]}
    if event_type == "booking_cancelled":
        return {"var1": reference}
    if event_type in {"pickup_reminder", "return_reminder"}:
        moment = booking.pickup_datetime if event_type == "pickup_reminder" else booking.return_datetime
        return {"var1": reference, "var2": _local_datetime(moment)[:40]}
    if event_type == "booking_modified":
        return {"var1": reference, "var2": f"New pickup {_local_datetime(booking.pickup_datetime)}"[:40]}
    return {"var1": reference, "var2": f"Status: {booking.status}"[:40]}


def _event_payload(booking: Booking, event_type: str) -> dict[str, object]:
    settings = get_settings()
    site = None
    try:
        site = Session.object_session(booking).get(SiteSettings, 1) if Session.object_session(booking) else None
    except Exception:
        site = None
    tracking_url = settings.public_base_url.rstrip("/") + "/track-booking.html"
    status_value = booking.status
    if booking.status == "hold" and booking.hold_expires_at and as_utc(booking.hold_expires_at) <= datetime.now(timezone.utc):
        status_value = "expired"
    images = sorted(booking.car.images, key=lambda image: (not image.is_primary, image.display_order))
    raw_car_image = next((image.image_path for image in images if image.is_primary), None)
    if raw_car_image is None and images:
        raw_car_image = images[0].image_path
    try:
        resolved_car_image = resolve_image_url(raw_car_image, settings) if raw_car_image else None
    except ObjectStorageError:
        resolved_car_image = None
    return {
        "event_type": event_type,
        "customer_name": booking.customer_name,
        "booking_reference": booking.booking_reference,
        "car_name": booking.car.name,
        "car_image": resolved_car_image,
        "pickup_datetime": _local_datetime(booking.pickup_datetime),
        "return_datetime": _local_datetime(booking.return_datetime),
        "pickup_location": booking.pickup_location,
        "status": status_value,
        "payment_status": booking.payment_status,
        "handover_completed": bool(booking.handover_completed_at),
        "handover_completed_at": _local_datetime(booking.handover_completed_at) if booking.handover_completed_at else "",
        "rental_amount": str(booking.rental_amount_estimate),
        "extra_charges": str(booking.extra_charges_snapshot),
        "discount": str(booking.discount_snapshot),
        "security_deposit": str(booking.security_deposit_snapshot),
        "total_amount": str(booking.final_total_snapshot),
        "customer_safe_remarks": booking.customer_safe_remarks or "",
        "instructions": EMAIL_TITLES[event_type],
        "support_phone": site.phone if site else "",
        "support_email": site.email if site else "",
        "tracking_url": tracking_url,
    }


def _channel_enabled(db: Session, channel: str) -> bool:
    settings = get_settings()
    site = db.get(SiteSettings, 1)
    if not site:
        return False
    if channel == "sms":
        return bool(getattr(settings, "sms_notifications_enabled", False) and site.sms_notifications_enabled)
    if channel == "email":
        return bool(getattr(settings, "email_notifications_enabled", False) and site.email_notifications_enabled)
    return True


def queue_notification(db: Session, booking: Booking, event_type: str, *, event_suffix: str = "") -> NotificationOutbox | None:
    if event_type not in EVENTS:
        raise ValueError(f"Unsupported notification event: {event_type}")
    settings = get_settings()
    suffix = f":{event_suffix}" if event_suffix else ""
    payload = _event_payload(booking, event_type)
    channels: list[tuple[str, str | None, str | None, dict[str, object]]] = []

    # Preserve the existing WhatsApp outbox and its event keys for already queued events.
    whatsapp_template = getattr(settings, WHATSAPP_TEMPLATE_SETTINGS[event_type], "")
    whatsapp_payload = dict(payload)
    whatsapp_payload["parameters"] = [
        booking.booking_reference,
        booking.car.name,
        _local_datetime(booking.pickup_datetime),
        _local_datetime(booking.return_datetime),
    ]
    channels.append(("whatsapp", "".join(character for character in booking.phone if character.isdigit()), None, whatsapp_payload))

    if _channel_enabled(db, "sms") and booking.phone:
        sms_payload = dict(payload)
        sms_payload["sms_variables"] = _sms_variables(event_type, booking)
        channels.append(("sms", booking.phone, None, sms_payload))
    if _channel_enabled(db, "email") and booking.email:
        channels.append(("email", None, booking.email, dict(payload)))

    first: NotificationOutbox | None = None
    for channel, phone, email, channel_payload in channels:
        base_event_key = f"booking:{booking.id}:{event_type}{suffix}"
        event_key = base_event_key if channel == "whatsapp" else f"{base_event_key}:{channel}"
        existing = db.scalar(select(NotificationOutbox).where(NotificationOutbox.event_key == event_key))
        if existing:
            if first is None:
                first = existing
            continue
        template_name = (
            whatsapp_template if channel == "whatsapp"
            else getattr(settings, SMS_TEMPLATE_SETTINGS[event_type], "") if channel == "sms"
            else event_type
        )
        row = NotificationOutbox(
            booking_id=booking.id,
            event_key=event_key,
            event_type=event_type,
            channel=channel,
            recipient_phone=phone,
            recipient_email=email,
            template_name=template_name or "",
            template_language=settings.whatsapp_template_language,
            payload=channel_payload,
            status="pending",
        )
        db.add(row)
        if first is None:
            first = row
    return first


def queue_due_reminders(db: Session, now: datetime | None = None) -> int:
    settings = get_settings()
    now = now or datetime.now(timezone.utc)
    deadline = now + timedelta(hours=settings.whatsapp_reminder_hours)
    bookings = db.scalars(
        select(Booking).options(joinedload(Booking.car).joinedload(Car.images)).where(
            Booking.status == "confirmed",
            Booking.pickup_datetime > now,
            Booking.pickup_datetime <= deadline,
        )
    ).unique().all()
    count = 0
    for booking in bookings:
        if queue_notification(db, booking, "pickup_reminder"):
            count += 1
    returns = db.scalars(
        select(Booking).options(joinedload(Booking.car).joinedload(Car.images)).where(
            Booking.status == "confirmed",
            Booking.return_datetime > now,
            Booking.return_datetime <= deadline,
        )
    ).unique().all()
    for booking in returns:
        if queue_notification(db, booking, "return_reminder"):
            count += 1
    return count


def _whatsapp_payload(row) -> dict:
    return {
        "messaging_product": "whatsapp",
        "to": row.recipient_phone,
        "type": "template",
        "template": {
            "name": row.template_name,
            "language": {"code": row.template_language},
            "components": [{
                "type": "body",
                "parameters": [{"type": "text", "text": str(value)} for value in row.payload.get("parameters", [])],
            }],
        },
    }


def _send_whatsapp(settings, row) -> str | None:
    if not settings.whatsapp_access_token or not settings.whatsapp_phone_number_id:
        raise DeliveryError("WhatsApp credentials are not configured; contact the customer manually.")
    if not row.template_name:
        raise DeliveryError(f"No approved WhatsApp template is configured for {row.event_type}; contact the customer manually.")
    if not re.fullmatch(r"v[0-9]+\.[0-9]+", settings.whatsapp_api_version) or not re.fullmatch(r"[0-9]{5,32}", settings.whatsapp_phone_number_id):
        raise DeliveryError("WhatsApp provider destination is not valid.")
    body = json.dumps(_whatsapp_payload(row)).encode("utf-8")
    endpoint_path = f"/{settings.whatsapp_api_version}/{settings.whatsapp_phone_number_id}/messages"
    response_status, response_body = request_provider_json(
        "graph.facebook.com",
        endpoint_path,
        body,
        {
            "Host": "graph.facebook.com",
            "Authorization": f"Bearer {settings.whatsapp_access_token}",
            "Content-Type": "application/json",
            "Accept": "application/json",
        },
    )
    if response_status < 200 or response_status >= 300:
        raise DeliveryError(
            f"WhatsApp provider rejected the message (HTTP {response_status}).",
            retryable=response_status == 429,
            unknown=response_status >= 500,
        ) from None
    if len(response_body) > 64 * 1024:
        raise DeliveryError("WhatsApp returned an oversized response; delivery outcome is unknown.", unknown=True)
    try:
        result = json.loads(response_body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise DeliveryError("Delivery outcome could not be verified; check WhatsApp Manager before retrying.", unknown=True) from None
    if not isinstance(result, dict):
        raise DeliveryError("Provider response did not confirm message acceptance; contact the customer manually.")
    messages = result.get("messages") or []
    message_id = messages[0].get("id") if messages and isinstance(messages[0], dict) else None
    if not message_id:
        raise DeliveryError("Provider response did not confirm message acceptance; contact the customer manually.")
    return str(message_id)[:120]


def _mark(row_id: int, *, status: str, error: str | None = None, provider_message_id: str | None = None, next_attempt_at: datetime | None = None) -> None:
    with SessionLocal() as db:
        row = db.get(NotificationOutbox, row_id)
        if not row:
            return
        row.status = status
        row.last_error = error[:1000] if error else None
        row.next_attempt_at = next_attempt_at
        if provider_message_id:
            row.provider_message_id = provider_message_id
        row.updated_at = datetime.now(timezone.utc)
        db.commit()


def _runtime_channel_enabled(db: Session, channel: str, settings) -> bool:
    if channel == "whatsapp":
        return True
    site = db.get(SiteSettings, 1)
    if not site:
        return False
    if channel == "sms":
        return bool(getattr(settings, "sms_notifications_enabled", False) and site.sms_notifications_enabled)
    if channel == "email":
        return bool(getattr(settings, "email_notifications_enabled", False) and site.email_notifications_enabled)
    return False


def process_notification(row_id: int) -> str:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    with SessionLocal() as db:
        if db.bind and db.bind.dialect.name == "sqlite":
            db.execute(text("BEGIN IMMEDIATE"))
        row = db.scalar(select(NotificationOutbox).where(NotificationOutbox.id == row_id).with_for_update(skip_locked=True))
        if not row or row.status not in {"pending", "retrying"}:
            return "skipped"
        if row.next_attempt_at and as_utc(row.next_attempt_at) > now:
            return "skipped"
        if not _runtime_channel_enabled(db, row.channel, settings):
            row.status = "skipped"
            row.last_error = "This notification channel is disabled in application settings."
            row.updated_at = now
            db.commit()
            return "skipped"
        row.status = "sending"
        row.attempts += 1
        row.next_attempt_at = None
        row.updated_at = now
        attempt = row.attempts
        message = SimpleNamespace(
            channel=row.channel,
            event_type=row.event_type,
            template_name=row.template_name,
            template_language=row.template_language,
            recipient_phone=row.recipient_phone,
            recipient_email=row.recipient_email,
            payload=deepcopy(row.payload),
            event_key=row.event_key,
        )
        db.commit()

    try:
        if message.channel == "whatsapp":
            provider_message_id = _send_whatsapp(settings, message)
            _mark(row_id, status="accepted", provider_message_id=provider_message_id)
            return "accepted"
        if message.channel == "sms":
            if not message.recipient_phone:
                raise DeliveryError("SMS recipient is missing.")
            receipt = send_sms_template(settings, message.recipient_phone, message.template_name, message.payload.get("sms_variables", {}))
        elif message.channel == "email":
            if not message.recipient_email:
                raise DeliveryError("Email recipient is missing.")
            receipt = send_resend_email(
                settings,
                message.recipient_email,
                message.payload,
                idempotency_key=message.event_key,
            )
        else:
            raise DeliveryError("Notification channel is not supported.")
        _mark(row_id, status="sent", provider_message_id=receipt.provider_message_id)
        return "sent"
    except DeliveryError as exc:
        if exc.unknown:
            status = "unknown"
            next_attempt = None
        elif exc.retryable and attempt < settings.notification_max_attempts:
            status = "retrying"
            delay = settings.notification_retry_base_seconds * (2 ** max(0, attempt - 1))
            next_attempt = now + timedelta(seconds=min(delay, 6 * 60 * 60))
        else:
            status = "failed"
            next_attempt = None
        _mark(row_id, status=status, error=exc.safe_message, next_attempt_at=next_attempt)
        return status
    except Exception as exc:
        logging.getLogger("catrent.notifications").error("Notification processing failed (%s)", type(exc).__name__)
        _mark(row_id, status="unknown", error="Delivery outcome could not be verified; check provider status before retrying.")
        return "unknown"


def dispatch_pending(limit: int = 50) -> dict[str, int]:
    counts = {"accepted": 0, "sent": 0, "failed": 0, "retrying": 0, "unknown": 0, "skipped": 0, "error": 0}
    now = datetime.now(timezone.utc)
    try:
        with SessionLocal() as db:
            queue_due_reminders(db, now)
            # Old OTP challenges are not useful after a day; retain only a short abuse-audit window.
            db.execute(delete(BookingTrackingChallenge).where(BookingTrackingChallenge.created_at < now - timedelta(days=1)))
            # A worker may stop after the provider call starts. Its outcome cannot
            # be proven, so surface the stale row for provider review without resend.
            stale_sending = db.scalars(select(NotificationOutbox).where(
                NotificationOutbox.status == "sending",
                NotificationOutbox.updated_at < now - timedelta(minutes=15),
            )).all()
            for row in stale_sending:
                row.status = "unknown"
                row.last_error = "Worker stopped during delivery; check provider status before retrying."
                row.next_attempt_at = None
                row.updated_at = now
            counts["unknown"] += len(stale_sending)
            db.commit()
            pending_ids = list(db.scalars(
                select(NotificationOutbox.id).where(
                    NotificationOutbox.status.in_(["pending", "retrying"]),
                    (NotificationOutbox.next_attempt_at.is_(None) | (NotificationOutbox.next_attempt_at <= now)),
                ).order_by(NotificationOutbox.created_at).limit(limit)
            ))
    except Exception as exc:
        logging.getLogger("catrent.notifications").error("Notification queue unavailable (%s)", type(exc).__name__)
        counts["error"] += 1
        return counts
    for row_id in pending_ids:
        try:
            result = process_notification(row_id)
            counts[result] = counts.get(result, 0) + 1
        except Exception as exc:
            logging.getLogger("catrent.notifications").error("Notification processing failed (%s)", type(exc).__name__)
            counts["error"] += 1
    return counts


def verify_webhook_signature(body: bytes, signature: str | None) -> bool:
    app_secret = get_settings().whatsapp_app_secret
    if not app_secret or not signature or not signature.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(app_secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected, signature)


def apply_webhook_statuses(payload: dict) -> int:
    updated = 0
    with SessionLocal() as db:
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                for status_data in value.get("statuses", []):
                    provider_id = status_data.get("id")
                    provider_status = status_data.get("status")
                    if not provider_id or provider_status not in {"sent", "delivered", "read", "failed"}:
                        continue
                    row = db.scalar(select(NotificationOutbox).where(
                        NotificationOutbox.provider_message_id == provider_id,
                        NotificationOutbox.channel == "whatsapp",
                    ))
                    if not row:
                        continue
                    row.status = provider_status
                    row.next_attempt_at = None
                    if provider_status == "failed":
                        row.last_error = "WhatsApp delivery failed; contact the customer manually."
                    row.updated_at = datetime.now(timezone.utc)
                    updated += 1
        db.commit()
    return updated
