from datetime import datetime, timedelta, timezone
import logging
import secrets
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import select, text
from sqlalchemy.orm import Session, joinedload

from backend.config import get_settings
from backend.database import get_db
from backend.models import Booking, BookingStatusHistory, Car
from backend.schemas import BookingCreate, BookingOut, BookingTrackingOtpRequest, BookingTrackingOtpVerify
from backend.security import check_rate_limit_db, extract_client_ip, token_digest
from backend.services.availability import as_utc, car_available
from backend.services.booking_tracking import (
    TRACKING_GENERIC_MESSAGE,
    tracking_booking_for_request,
    tracking_booking_payload,
    request_tracking_otp,
    verify_tracking_otp,
)
from backend.services.field_encryption import FieldEncryptionError, encrypt_driving_licence
from backend.services.notifications import queue_notification
from backend.services.pricing import price_snapshot

router = APIRouter(prefix="/api/bookings", tags=["bookings"])
logger = logging.getLogger("catrent.bookings")


def new_reference() -> str:
    return f"CR-{secrets.token_urlsafe(21)}"


@router.post("", response_model=BookingOut, status_code=201)
def create_booking(payload: BookingCreate, request: Request, db: Session = Depends(get_db)):
    settings = get_settings()
    remote_ip = extract_client_ip(request, settings)
    retry_after = check_rate_limit_db(
        db,
        ((f"booking-create:{remote_ip}", settings.booking_create_rate_limit, 60),),
    )
    if retry_after is not None:
        raise HTTPException(
            429,
            "Too many requests. Please wait and try again.",
            headers={"Retry-After": str(retry_after)},
        )
    now = datetime.now(timezone.utc)
    pickup, returns = as_utc(payload.pickup_datetime), as_utc(payload.return_datetime)
    if pickup <= now:
        raise HTTPException(422, "Pickup time must be in the future.")
    if pickup > now + timedelta(days=settings.booking_max_advance_days):
        raise HTTPException(422, f"Pickup time must be within {settings.booking_max_advance_days} days.")
    if returns - pickup > timedelta(days=settings.booking_max_duration_days):
        raise HTTPException(422, f"Rental duration cannot exceed {settings.booking_max_duration_days} days.")
    if db.bind and db.bind.dialect.name == "sqlite":
        # SQLite serializes the complete booking write transaction instead of supporting row locks.
        db.execute(text("BEGIN IMMEDIATE"))
    car = db.scalar(select(Car).where(Car.public_id == str(payload.car_public_id), Car.is_active.is_(True)).with_for_update())
    if not car:
        db.rollback()
        raise HTTPException(404, "Vehicle not found or inactive.")
    if car.security_deposit is None:
        db.rollback()
        raise HTTPException(
            409,
            "This vehicle's security deposit is not configured yet and cannot be booked at the moment.",
        )
    if not car_available(db, car, pickup, returns):
        db.rollback()
        raise HTTPException(409, "This vehicle is not available for those dates.")
    try:
        snapshot = price_snapshot(car, pickup, returns)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    try:
        dl_encrypted, dl_masked = encrypt_driving_licence(payload.driving_licence_number)
    except FieldEncryptionError as exc:
        logger.warning("Booking blocked: driving licence field encryption unavailable (%s)", type(exc).__name__)
        db.rollback()
        raise HTTPException(
            503,
            "Booking submission is temporarily unavailable because field encryption is not configured.",
        ) from exc
    now = datetime.now(timezone.utc)
    booking = Booking(
        booking_reference=new_reference(), car=car,
        customer_name=payload.customer_name.strip(), phone=payload.phone,
        email=str(payload.email),
        pickup_location=payload.pickup_location.strip(), pickup_datetime=pickup, return_datetime=returns,
        rental_amount_estimate=snapshot["rental_amount"], status="pending",
        public_access_expires_at=max(now + timedelta(days=90), returns + timedelta(days=30)),
        hourly_rate_snapshot=snapshot["hourly_rate_snapshot"], daily_rate_snapshot=snapshot["daily_rate_snapshot"],
        rental_duration_minutes=snapshot["rental_duration_minutes"],
        extra_charges_snapshot=snapshot["extra_charges_snapshot"], discount_snapshot=snapshot["discount_snapshot"],
        security_deposit_snapshot=snapshot["security_deposit_snapshot"], final_total_snapshot=snapshot["final_total_snapshot"],
        driving_licence_encrypted=dl_encrypted, driving_licence_masked=dl_masked,
        message=payload.message.strip() if payload.message else None,
    )
    try:
        db.add(booking)
        db.flush()
        db.add(BookingStatusHistory(
            booking_id=booking.id,
            previous_status=None,
            status="pending",
            created_at=now,
        ))
        queue_notification(db, booking, "booking_received")
        db.commit()
    except Exception:
        db.rollback()
        raise
    db.refresh(booking)
    return BookingOut(
        booking_reference=booking.booking_reference, car_public_id=UUID(car.public_id), car_name=car.name,
        pickup_datetime=as_utc(booking.pickup_datetime), return_datetime=as_utc(booking.return_datetime),
        rental_amount_estimate=booking.rental_amount_estimate,
        security_deposit_snapshot=booking.security_deposit_snapshot,
        final_total_snapshot=booking.final_total_snapshot,
        status=booking.status,
        created_at=as_utc(booking.created_at), public_access_expires_at=as_utc(booking.public_access_expires_at),
    )


@router.post("/tracking/request-otp", status_code=202)
def request_booking_tracking_otp(
    payload: BookingTrackingOtpRequest,
    request: Request,
    db: Session = Depends(get_db),
):
    remote_ip = extract_client_ip(request)
    challenge_token, retry_after = request_tracking_otp(
        db,
        payload.booking_reference,
        str(payload.email),
        remote_ip,
    )
    if retry_after is not None:
        raise HTTPException(
            429,
            "Please wait before requesting another verification code.",
            headers={"Retry-After": str(retry_after)},
        )
    return {"challenge_token": challenge_token, "message": TRACKING_GENERIC_MESSAGE}


@router.post("/tracking/verify-otp")
def verify_booking_tracking_otp(
    payload: BookingTrackingOtpVerify,
    response: Response,
    db: Session = Depends(get_db),
):
    if not verify_tracking_otp(db, payload.challenge_token, payload.code, response):
        raise HTTPException(401, "The code could not be verified. Request a new code and try again.")
    return {"verified": True}


@router.get("/tracking")
def get_verified_booking_tracking(request: Request, db: Session = Depends(get_db)):
    booking = tracking_booking_for_request(db, request)
    if not booking:
        raise HTTPException(401, "Booking verification is required.")
    return tracking_booking_payload(booking)


@router.post("/tracking/logout", status_code=204)
def end_booking_tracking_session(request: Request, response: Response, db: Session = Depends(get_db)):
    from backend.models import BookingTrackingSession
    from backend.security import token_digest
    from backend.services.booking_tracking import TRACKING_COOKIE_NAME

    token = request.cookies.get(TRACKING_COOKIE_NAME)
    if token:
        digest = token_digest(f"booking-tracking-session:{token}")
        session = db.scalar(select(BookingTrackingSession).where(BookingTrackingSession.token_hash == digest))
        if session:
            db.delete(session)
            db.commit()
    response.delete_cookie(TRACKING_COOKIE_NAME, path="/api/bookings/tracking", secure=get_settings().secure_cookies, httponly=True, samesite="strict")
    response.status_code = 204
    return response
