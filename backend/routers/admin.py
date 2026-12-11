from datetime import datetime, timedelta, timezone
from io import BytesIO
import logging
from pathlib import Path
from urllib.parse import urlsplit
import warnings
from uuid import uuid4

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from sqlalchemy import func, select, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, joinedload, selectinload
from starlette.datastructures import UploadFile
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.formparsers import MultiPartException

from backend.config import get_settings
from backend.database import get_db
from backend.models import Admin, AdminAuditLog, AvailabilityBlock, Booking, BookingStatusHistory, Car, CarImage, NotificationOutbox, SiteSettings
from backend.schemas import (
    AdminAccountCreate,
    AdminAccountUpdate,
    AdminChangePassword,
    AdminLogin,
    AdminOut,
    AvailabilityBlockIn,
    BookingAdminOut,
    BookingCustomerVisibleUpdate,
    BookingHandoverVerify,
    BookingModify,
    BookingNotificationPreferences,
    BookingStatusUpdate,
    CarCreate,
    CarPublic,
    CarUpdate,
    SiteSettingsIn,
    SiteSettingsOut,
)
from backend.security import (
    active_master_exists,
    begin_admin_login_attempt,
    clear_admin_login_identity_attempts,
    clear_session,
    create_session,
    extract_client_ip,
    get_current_admin,
    hash_password,
    require_master_admin,
    revoke_admin_sessions,
    verify_admin_captcha,
    verify_admin_password,
)
from backend.services.audit import record_audit_event
from backend.services.availability import as_utc, unavailable_overlaps
from backend.services.field_encryption import FieldEncryptionError, decrypt_driving_licence
from backend.services.handover import HandoverError, send_handover_otp, verify_handover_otp
from backend.services.notifications import queue_notification
from backend.services.object_storage import (
    ObjectStorageError,
    get_object_storage,
    is_legacy_local_path,
    is_s3_object_key,
    resolve_image_url,
)
from backend.services.pricing import price_snapshot

router = APIRouter(prefix="/api/admin", tags=["admin"])
logger = logging.getLogger("catrent.admin")
ALLOWED_IMAGE_FORMATS = {
    "JPEG": (".jpg", "image/jpeg"),
    "PNG": (".png", "image/png"),
    "WEBP": (".webp", "image/webp"),
}
MAX_IMAGE_UPLOAD_FILES = 12
MAX_IMAGE_PIXELS = 40_000_000
MAX_IMAGE_DIMENSION = 12_000
MULTIPART_OVERHEAD_BYTES = 1_000_000


def _normalize_uploaded_image(content: bytes) -> tuple[str, str, bytes]:
    from PIL import Image, ImageOps, UnidentifiedImageError

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            with Image.open(BytesIO(content)) as probe:
                image_format = probe.format
                if image_format not in ALLOWED_IMAGE_FORMATS:
                    raise HTTPException(415, "Only JPEG, PNG, and WebP images are allowed.")
                width, height = probe.size
                if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION or width * height > MAX_IMAGE_PIXELS:
                    raise HTTPException(413, "Image dimensions must be at most 12,000 pixels per side and 40 megapixels total.")
                probe.verify()

            with Image.open(BytesIO(content)) as image:
                if image.format != image_format:
                    raise HTTPException(415, "The image format could not be verified.")
                image.load()
                ImageOps.exif_transpose(image, in_place=True)
                image.thumbnail((2400, 1600), Image.Resampling.LANCZOS, reducing_gap=3.0)
                optimized = BytesIO()
                if image_format == "JPEG":
                    image.convert("RGB").save(optimized, format="JPEG", quality=86, optimize=True, progressive=True)
                elif image_format == "PNG":
                    image.save(optimized, format="PNG", optimize=True)
                else:
                    image.save(optimized, format="WEBP", quality=86, method=4)
    except HTTPException:
        raise
    except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
        raise HTTPException(413, "The image exceeds safe processing limits.") from exc
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, EOFError) as exc:
        raise HTTPException(415, "The uploaded file is not a valid image.") from exc
    extension, mime_type = ALLOWED_IMAGE_FORMATS[image_format]
    return extension, mime_type, optimized.getvalue()


def _delete_local_legacy_image(image_path: str | None) -> None:
    if not is_legacy_local_path(image_path):
        return
    upload_dir = Path(get_settings().uploads_dir).resolve()
    file_path = (upload_dir / Path(image_path).name).resolve()
    if file_path.parent == upload_dir:
        file_path.unlink(missing_ok=True)


def _delete_s3_objects(paths: list[str]) -> None:
    s3_keys = [path for path in paths if is_s3_object_key(path)]
    if not s3_keys:
        return
    storage = get_object_storage()
    for key in s3_keys:
        storage.delete(key)


def _delete_legacy_local_images(paths: list[str]) -> None:
    for path in paths:
        if is_legacy_local_path(path):
            _delete_local_legacy_image(path)


def admin_car(car: Car) -> dict:
    public = CarPublic.model_validate(car).model_dump(mode="json")
    public["id"] = car.id
    public["security_deposit_configured"] = car.security_deposit is not None
    sorted_images = sorted(car.images, key=lambda item: item.display_order)
    public["images"] = [
        {"id": image.id, "image_path": resolve_image_url(image.image_path), "is_primary": image.is_primary, "display_order": image.display_order}
        for image in sorted_images
    ]
    primary = next((item["image_path"] for item in public["images"] if item["is_primary"]), None)
    if primary is None and public["images"]:
        primary = public["images"][0]["image_path"]
    public["primary_image"] = primary
    public.update({
        "is_active": car.is_active,
        "availability_notes": car.availability_notes,
        "maintenance_status": car.maintenance_status,
        "registration_number": car.registration_number,
        "insurance_expiry_date": car.insurance_expiry_date,
        "registration_document_reference": car.registration_document_reference,
        "internal_notes": car.internal_notes,
    })
    return public


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


@router.post("/login", response_model=AdminOut)
def login(payload: AdminLogin, request: Request, response: Response, db: Session = Depends(get_db)):
    settings = get_settings()
    remote_ip = extract_client_ip(request, settings)
    retry_after = begin_admin_login_attempt(remote_ip, payload.username, db=db)
    if retry_after is not None:
        record_audit_event(
            db,
            actor_username=payload.username.strip(),
            action="admin_login",
            outcome="blocked",
            target_type="admin",
            ip_address=remote_ip,
            metadata={"reason": "rate_limited"},
        )
        db.commit()
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many sign-in attempts. Try again later.",
            headers={"Retry-After": str(retry_after)},
        )
    captcha_host = (
        (urlsplit(settings.public_base_url).hostname or "")
        if settings.environment.lower() == "production"
        else (request.url.hostname or "")
    )
    if not verify_admin_captcha(payload.captcha_token, remote_ip, captcha_host):
        record_audit_event(
            db,
            actor_username=payload.username.strip(),
            action="admin_login",
            outcome="failure",
            target_type="admin",
            ip_address=remote_ip,
            metadata={"reason": "captcha_failed"},
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign-in could not be verified. Check the CAPTCHA and try again.")
    admin = db.scalar(select(Admin).where(func.lower(Admin.username) == payload.username.lower().strip()))
    password_valid = verify_admin_password(payload.password, admin.password_hash if admin else None)
    if not admin or not admin.is_active or not password_valid:
        record_audit_event(
            db,
            admin=admin,
            actor_username=payload.username.strip(),
            action="admin_login",
            outcome="failure",
            target_type="admin",
            target_id=admin.id if admin else "",
            ip_address=remote_ip,
            metadata={"reason": "inactive" if admin and not admin.is_active else "invalid_credentials"},
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Incorrect username or password.")
    clear_admin_login_identity_attempts(remote_ip, payload.username, db=db)
    record_audit_event(
        db,
        admin=admin,
        action="admin_login",
        outcome="success",
        target_type="admin",
        target_id=admin.id,
        ip_address=remote_ip,
        metadata={"role": admin.role},
    )
    create_session(db, admin, response)
    return AdminOut(username=admin.username, role=admin.role)


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    admin_id = clear_session(request, response, db)
    if admin_id is not None:
        record_audit_event(
            db,
            action="admin_logout",
            outcome="success",
            target_type="admin",
            target_id=admin_id,
            ip_address=extract_client_ip(request),
        )
        db.commit()
    response.status_code = 204
    return response


@router.get("/me", response_model=AdminOut)
def me(admin: Admin = Depends(get_current_admin)):
    return AdminOut(username=admin.username, role=admin.role)


@router.post("/change-password", status_code=204)
def change_password(
    payload: AdminChangePassword,
    request: Request,
    response: Response,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    remote_ip = extract_client_ip(request)
    if not verify_admin_password(payload.current_password, admin.password_hash):
        record_audit_event(
            db,
            admin=admin,
            action="admin_password_change",
            outcome="failure",
            target_type="admin",
            target_id=admin.id,
            ip_address=remote_ip,
            metadata={"reason": "invalid_current_password"},
        )
        db.commit()
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Current password is incorrect.")
    if payload.new_password == payload.current_password:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "New password must differ from current password.")
    admin.password_hash = hash_password(payload.new_password)
    revoke_admin_sessions(db, admin.id)
    record_audit_event(
        db,
        admin=admin,
        action="admin_password_change",
        outcome="success",
        target_type="admin",
        target_id=admin.id,
        ip_address=remote_ip,
    )
    create_session(db, admin, response)
    response.status_code = 204
    return response


@router.get("/admins")
def list_admins(
    _master: Admin = Depends(require_master_admin),
    db: Session = Depends(get_db),
):
    rows = db.scalars(select(Admin).order_by(Admin.created_at.asc())).all()
    return [
        {
            "id": row.id,
            "username": row.username,
            "role": row.role,
            "is_active": row.is_active,
            "created_at": as_utc(row.created_at),
        }
        for row in rows
    ]


@router.post("/admins", status_code=201)
def create_admin_account(
    payload: AdminAccountCreate,
    request: Request,
    master: Admin = Depends(require_master_admin),
    db: Session = Depends(get_db),
):
    remote_ip = extract_client_ip(request)
    if db.scalar(select(Admin).where(func.lower(Admin.username) == payload.username.lower().strip())):
        raise HTTPException(409, "That admin username already exists.")
    new_admin = Admin(
        username=payload.username.strip(),
        password_hash=hash_password(payload.password),
        role=payload.role,
        is_active=True,
    )
    db.add(new_admin)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "That admin username already exists.") from exc
    record_audit_event(
        db,
        admin=master,
        action="admin_account_create",
        outcome="success",
        target_type="admin",
        target_id=new_admin.id,
        ip_address=remote_ip,
        metadata={"created_username": new_admin.username, "role": new_admin.role},
    )
    db.commit()
    db.refresh(new_admin)
    return {
        "id": new_admin.id,
        "username": new_admin.username,
        "role": new_admin.role,
        "is_active": new_admin.is_active,
        "created_at": as_utc(new_admin.created_at),
    }


@router.patch("/admins/{admin_id}")
def update_admin_account(
    admin_id: int,
    payload: AdminAccountUpdate,
    request: Request,
    master: Admin = Depends(require_master_admin),
    db: Session = Depends(get_db),
):
    remote_ip = extract_client_ip(request)
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    target = db.scalar(select(Admin).where(Admin.id == admin_id).with_for_update())
    if not target:
        db.rollback()
        raise HTTPException(404, "Admin account not found.")
    if not active_master_exists(db):
        db.rollback()
        raise HTTPException(409, "No active master administrator exists.")
    if target.id == master.id and payload.is_active is False:
        db.rollback()
        raise HTTPException(409, "You cannot deactivate your own active master account.")
    if target.id == master.id and payload.role == "admin":
        db.rollback()
        raise HTTPException(409, "You cannot demote your own master account.")

    resulting_active = target.is_active if payload.is_active is None else payload.is_active
    resulting_role = target.role if payload.role is None else payload.role
    if target.role == "master" and target.is_active and (not resulting_active or resulting_role != "master"):
        other_active_masters = db.scalar(
            select(func.count(Admin.id)).where(
                Admin.id != target.id,
                Admin.role == "master",
                Admin.is_active.is_(True),
            )
        ) or 0
        if other_active_masters == 0:
            db.rollback()
            raise HTTPException(409, "Cannot deactivate or demote the last active master administrator.")

    changed = False
    if payload.is_active is not None and target.is_active != payload.is_active:
        target.is_active = payload.is_active
        changed = True
    if payload.role is not None and target.role != payload.role:
        target.role = payload.role
        changed = True
    if changed:
        if not target.is_active or payload.role is not None:
            revoke_admin_sessions(db, target.id)
        record_audit_event(
            db,
            admin=master,
            action="admin_account_update",
            outcome="success",
            target_type="admin",
            target_id=target.id,
            ip_address=remote_ip,
            metadata={"target_username": target.username, "role": target.role, "is_active": target.is_active},
        )
        db.commit()
    else:
        db.rollback()
    return {
        "id": target.id,
        "username": target.username,
        "role": target.role,
        "is_active": target.is_active,
        "created_at": as_utc(target.created_at),
    }


@router.get("/audit-logs")
def list_audit_logs(
    action: str | None = Query(default=None, max_length=64),
    outcome: str | None = Query(default=None, max_length=20),
    limit: int = Query(default=100, ge=1, le=200),
    _master: Admin = Depends(require_master_admin),
    db: Session = Depends(get_db),
):
    query = select(AdminAuditLog).order_by(AdminAuditLog.created_at.desc(), AdminAuditLog.id.desc()).limit(limit)
    if action:
        query = query.where(AdminAuditLog.action == action.strip())
    if outcome:
        query = query.where(AdminAuditLog.outcome == outcome.strip())
    rows = db.scalars(query).all()
    return [
        {
            "id": row.id,
            "admin_id": row.admin_id,
            "actor_username": row.actor_username,
            "action": row.action,
            "target_type": row.target_type,
            "target_id": row.target_id,
            "outcome": row.outcome,
            "correlation_id": row.correlation_id,
            "ip_address": row.ip_address,
            "metadata": row.metadata_json,
            "created_at": as_utc(row.created_at),
        }
        for row in rows
    ]


@router.get("/dashboard")
def dashboard(_admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    total_cars = db.scalar(select(func.count(Car.id))) or 0
    active_cars = db.scalar(select(func.count(Car.id)).where(Car.is_active.is_(True))) or 0
    total_bookings = db.scalar(select(func.count(Booking.id))) or 0
    pending = db.scalar(select(func.count(Booking.id)).where(Booking.status == "pending")) or 0
    confirmed = db.scalar(select(func.count(Booking.id)).where(Booking.status == "confirmed")) or 0
    recent = db.scalars(select(Booking).options(joinedload(Booking.car)).order_by(Booking.created_at.desc()).limit(8)).all()
    return {
        "total_cars": total_cars, "active_cars": active_cars, "total_bookings": total_bookings,
        "pending_bookings": pending, "confirmed_bookings": confirmed,
        "recent_bookings": [booking_out(item).model_dump(mode="json") for item in recent],
    }


def booking_out(item: Booking) -> BookingAdminOut:
    status_value = item.status
    if item.status == "hold" and item.hold_expires_at and as_utc(item.hold_expires_at) <= datetime.now(timezone.utc):
        status_value = "expired"
    return BookingAdminOut(
        id=item.id, booking_reference=item.booking_reference, car_id=item.car_id, car_name=item.car.name,
        customer_name=item.customer_name, phone=item.phone, email=item.email, pickup_location=item.pickup_location,
        pickup_datetime=as_utc(item.pickup_datetime), return_datetime=as_utc(item.return_datetime),
        rental_amount_estimate=item.rental_amount_estimate, status=status_value, payment_status=item.payment_status,
        customer_safe_remarks=item.customer_safe_remarks, message=item.message,
        created_at=as_utc(item.created_at), updated_at=as_utc(item.updated_at),
        public_access_expires_at=as_utc(item.public_access_expires_at),
        public_access_revoked_at=as_utc(item.public_access_revoked_at) if item.public_access_revoked_at else None,
        hold_expires_at=as_utc(item.hold_expires_at) if item.hold_expires_at else None,
        handover_completed_at=as_utc(item.handover_completed_at) if item.handover_completed_at else None,
        handover_admin_id=item.handover_admin_id,
        hourly_rate_snapshot=item.hourly_rate_snapshot, daily_rate_snapshot=item.daily_rate_snapshot,
        rental_duration_minutes=item.rental_duration_minutes, extra_charges_snapshot=item.extra_charges_snapshot,
        discount_snapshot=item.discount_snapshot, security_deposit_snapshot=item.security_deposit_snapshot,
        final_total_snapshot=item.final_total_snapshot,
        has_driving_licence=bool(item.driving_licence_encrypted),
        driving_licence_masked=item.driving_licence_masked,
    )


@router.get("/cars")
def admin_list_cars(_admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    cars = db.scalars(select(Car).options(selectinload(Car.images)).order_by(Car.created_at.desc())).unique().all()
    return [admin_car(car) for car in cars]


@router.post("/cars", status_code=201)
def create_car(payload: CarCreate, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    car = Car(**payload.model_dump())
    db.add(car)
    try:
        db.flush()
        record_audit_event(
            db,
            admin=admin,
            action="car_create",
            outcome="success",
            target_type="car",
            target_id=car.id,
            ip_address=extract_client_ip(request),
            metadata={"name": car.name, "public_id": car.public_id},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A vehicle with conflicting values already exists.") from exc
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(car)
    return admin_car(car)


@router.put("/cars/{car_id}")
def update_car(car_id: int, payload: CarUpdate, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    car = db.scalar(select(Car).options(selectinload(Car.images)).where(Car.id == car_id))
    if not car:
        raise HTTPException(404, "Vehicle not found.")
    for key, value in payload.model_dump().items():
        setattr(car, key, value)
    try:
        record_audit_event(
            db,
            admin=admin,
            action="car_update",
            outcome="success",
            target_type="car",
            target_id=car.id,
            ip_address=extract_client_ip(request),
            metadata={"name": car.name, "is_active": car.is_active, "maintenance_status": car.maintenance_status},
        )
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(409, "A vehicle with conflicting values already exists.") from exc
    except SQLAlchemyError:
        db.rollback()
        raise
    db.refresh(car)
    return admin_car(car)


@router.delete("/cars/{car_id}", status_code=204)
def delete_car(car_id: int, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    car = db.get(Car, car_id)
    if not car:
        raise HTTPException(404, "Vehicle not found.")
    remote_ip = extract_client_ip(request)
    if db.scalar(select(func.count(Booking.id)).where(Booking.car_id == car_id)):
        car.is_active = False
        car.is_available = False
        record_audit_event(
            db,
            admin=admin,
            action="car_delete",
            outcome="success",
            target_type="car",
            target_id=car.id,
            ip_address=remote_ip,
            metadata={"mode": "soft_deactivate", "name": car.name},
        )
        db.commit()
    else:
        image_paths = [image.image_path for image in car.images]
        car_name = car.name
        db.delete(car)
        try:
            db.flush()
            _delete_s3_objects(image_paths)
            record_audit_event(
                db,
                admin=admin,
                action="car_delete",
                outcome="success",
                target_type="car",
                target_id=car_id,
                ip_address=remote_ip,
                metadata={"mode": "permanent", "name": car_name, "images_count": len(image_paths)},
            )
            db.commit()
        except ObjectStorageError as exc:
            db.rollback()
            raise HTTPException(503, "Image storage is temporarily unavailable. Vehicle was not deleted.") from exc
        except SQLAlchemyError:
            db.rollback()
            raise
        _delete_legacy_local_images(image_paths)
    return Response(status_code=204)


@router.post("/cars/{car_id}/images", status_code=201)
async def upload_car_images(car_id: int, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    settings = get_settings()
    car = db.scalar(select(Car).options(selectinload(Car.images)).where(Car.id == car_id))
    if not car:
        raise HTTPException(404, "Vehicle not found.")
    max_request_bytes = settings.max_upload_bytes * MAX_IMAGE_UPLOAD_FILES + MULTIPART_OVERHEAD_BYTES
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(400, "Invalid upload request size.") from exc
        if declared_length < 0:
            raise HTTPException(400, "Invalid upload request size.")
        if declared_length > max_request_bytes:
            raise HTTPException(413, "The total image upload request is too large.")

    try:
        storage = get_object_storage(settings)
    except ObjectStorageError as exc:
        raise HTTPException(503, "Image storage is not configured or unavailable.") from exc

    uploaded_keys: list[str] = []
    form = None
    try:
        received_bytes = 0

        async def receive_with_size_limit():
            nonlocal received_bytes
            message = await request.receive()
            if message["type"] == "http.request":
                received_bytes += len(message.get("body", b""))
                if received_bytes > max_request_bytes:
                    raise HTTPException(413, "The total image upload request is too large.")
            return message

        limited_request = Request(request.scope, receive_with_size_limit)
        try:
            form = await limited_request.form(max_files=MAX_IMAGE_UPLOAD_FILES, max_fields=0, max_part_size=64 * 1024)
        except MultiPartException as exc:
            raise HTTPException(400, "Invalid multipart upload request.") from exc
        form_items = list(form.multi_items())
        if any(field_name != "files" or not isinstance(value, UploadFile) for field_name, value in form_items):
            raise HTTPException(415, "Submit image files in the 'files' field.")
        files = [value for _field_name, value in form_items]
        if not files or len(files) > MAX_IMAGE_UPLOAD_FILES:
            raise HTTPException(422, "Upload between 1 and 12 images at a time.")
        total_size = sum(upload.size or 0 for upload in files)
        if total_size > settings.max_upload_bytes * MAX_IMAGE_UPLOAD_FILES:
            raise HTTPException(413, "The total image upload request is too large.")

        prepared: list[tuple[str, str, bytes]] = []
        for upload in files:
            if upload.size is not None and upload.size > settings.max_upload_bytes:
                size_mb = max(1, settings.max_upload_bytes // 1_000_000)
                raise HTTPException(413, f"Each image must be {size_mb} MB or smaller.")
            content = await upload.read(settings.max_upload_bytes + 1)
            if len(content) > settings.max_upload_bytes:
                size_mb = max(1, settings.max_upload_bytes // 1_000_000)
                raise HTTPException(413, f"Each image must be {size_mb} MB or smaller.")
            prepared.append(_normalize_uploaded_image(content))

        base_order = len(car.images)
        has_existing = bool(car.images)
        for index, (extension, mime_type, optimized_content) in enumerate(prepared):
            key = f"cars/{car.id}/{uuid4().hex}{extension}"
            storage.put(key, optimized_content, mime_type)
            uploaded_keys.append(key)
            db.add(CarImage(
                car_id=car.id,
                image_path=key,
                is_primary=not has_existing and index == 0,
                display_order=base_order + index,
            ))

        record_audit_event(
            db,
            admin=admin,
            action="car_images_upload",
            outcome="success",
            target_type="car",
            target_id=car.id,
            ip_address=extract_client_ip(request, settings),
            metadata={"uploaded_count": len(uploaded_keys)},
        )
        db.commit()
    except (HTTPException, StarletteHTTPException):
        db.rollback()
        for key in uploaded_keys:
            try:
                storage.delete(key)
            except ObjectStorageError:
                logger.warning("Failed to clean up uploaded object after request error.")
        raise
    except ObjectStorageError as exc:
        db.rollback()
        for key in uploaded_keys:
            try:
                storage.delete(key)
            except ObjectStorageError:
                logger.warning("Failed to clean up uploaded object after storage failure.")
        raise HTTPException(503, "Image storage is temporarily unavailable.") from exc
    except SQLAlchemyError:
        db.rollback()
        for key in uploaded_keys:
            try:
                storage.delete(key)
            except ObjectStorageError:
                logger.warning("Failed to clean up uploaded object after database failure.")
        raise
    except Exception:
        db.rollback()
        for key in uploaded_keys:
            try:
                storage.delete(key)
            except ObjectStorageError:
                logger.warning("Failed to clean up uploaded object after unexpected failure.")
        raise HTTPException(500, "Image upload failed.")
    finally:
        if form is not None:
            await form.close()
    return [
        {"id": image.id, "image_path": resolve_image_url(image.image_path, settings), "is_primary": image.is_primary, "display_order": image.display_order}
        for image in db.scalars(select(CarImage).where(CarImage.car_id == car_id).order_by(CarImage.display_order)).all()
    ]


@router.patch("/images/{image_id}")
def update_car_image(image_id: int, request: Request, is_primary: bool | None = None, display_order: int | None = Query(default=None, ge=0, le=100), admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    image = db.get(CarImage, image_id)
    if not image:
        raise HTTPException(404, "Image not found.")
    if is_primary:
        db.query(CarImage).filter(CarImage.car_id == image.car_id).update({CarImage.is_primary: False})
        image.is_primary = True
    if display_order is not None:
        image.display_order = display_order
    record_audit_event(
        db,
        admin=admin,
        action="car_image_update",
        outcome="success",
        target_type="car_image",
        target_id=image.id,
        ip_address=extract_client_ip(request),
        metadata={"car_id": image.car_id, "is_primary": image.is_primary, "display_order": image.display_order},
    )
    db.commit()
    return {"id": image.id, "image_path": resolve_image_url(image.image_path), "is_primary": image.is_primary, "display_order": image.display_order}


@router.delete("/images/{image_id}", status_code=204)
def delete_car_image(image_id: int, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    image = db.get(CarImage, image_id)
    if not image:
        raise HTTPException(404, "Image not found.")
    stored_path = image.image_path
    car_id = image.car_id
    db.delete(image)
    try:
        db.flush()
        remaining = db.scalars(select(CarImage).where(CarImage.car_id == car_id).order_by(CarImage.display_order)).all()
        if remaining and not any(item.is_primary for item in remaining):
            remaining[0].is_primary = True
        _delete_s3_objects([stored_path])
        record_audit_event(
            db,
            admin=admin,
            action="car_image_delete",
            outcome="success",
            target_type="car_image",
            target_id=image_id,
            ip_address=extract_client_ip(request),
            metadata={"car_id": car_id, "storage_type": "s3" if is_s3_object_key(stored_path) else "legacy"},
        )
        db.commit()
    except ObjectStorageError as exc:
        db.rollback()
        raise HTTPException(503, "Image storage is temporarily unavailable. Image was not deleted.") from exc
    except SQLAlchemyError:
        db.rollback()
        raise
    _delete_legacy_local_images([stored_path])
    return Response(status_code=204)


@router.get("/bookings")
def admin_bookings(status_filter: str | None = Query(default=None, alias="status"), q: str | None = Query(default=None, max_length=100), _admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    query = select(Booking).options(joinedload(Booking.car)).order_by(Booking.created_at.desc())
    if status_filter == "expired":
        query = query.where(Booking.status == "hold", Booking.hold_expires_at <= datetime.now(timezone.utc))
    elif status_filter in {"pending", "hold", "confirmed", "rejected", "cancelled", "completed"}:
        query = query.where(Booking.status == status_filter)
    if q and q.strip():
        term = f"%{_escape_like(q.strip())}%"
        query = query.join(Car).where(
            (Booking.booking_reference.ilike(term, escape="\\"))
            | (Booking.customer_name.ilike(term, escape="\\"))
            | (Car.name.ilike(term, escape="\\"))
        )
    return [booking_out(item) for item in db.scalars(query).unique().all()]


@router.patch("/bookings/{booking_id}")
def update_booking_status(booking_id: int, payload: BookingStatusUpdate, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    booking = db.scalar(select(Booking).options(selectinload(Booking.car).selectinload(Car.images)).where(Booking.id == booking_id).with_for_update())
    if not booking:
        db.rollback()
        raise HTTPException(404, "Booking not found.")
    target = payload.status
    transitions = {
        "pending": {"hold", "confirmed", "rejected", "cancelled"},
        "hold": {"confirmed", "rejected", "cancelled"},
        "confirmed": {"cancelled", "completed"},
        "rejected": set(), "cancelled": set(), "completed": set(),
    }
    if target not in transitions[booking.status]:
        db.rollback()
        raise HTTPException(409, f"Cannot change a {booking.status} request to {target}.")
    if target == "confirmed" and booking.status == "hold" and booking.hold_expires_at and as_utc(booking.hold_expires_at) <= datetime.now(timezone.utc):
        db.rollback()
        raise HTTPException(409, "This hold has expired and can no longer be confirmed.")
    if target in {"hold", "confirmed"}:
        locked_car = db.scalar(select(Car).where(Car.id == booking.car_id).with_for_update())
        if not locked_car or not locked_car.is_active or not locked_car.is_available or locked_car.maintenance_status != "operational":
            db.rollback()
            raise HTTPException(409, "This vehicle is currently inactive or unavailable.")
        if locked_car.security_deposit is None:
            db.rollback()
            raise HTTPException(409, "Configure this vehicle's security deposit before confirming or holding a booking.")
        if unavailable_overlaps(db, booking.car_id, booking.pickup_datetime, booking.return_datetime, exclude_booking_id=booking.id):
            db.rollback()
            raise HTTPException(409, "Another reservation or availability block overlaps these dates.")
    if target == "completed" and as_utc(booking.return_datetime) > datetime.now(timezone.utc):
        db.rollback()
        raise HTTPException(409, "A booking cannot be marked completed before its return time.")
    previous = booking.status
    booking.status = target
    booking.hold_expires_at = datetime.now(timezone.utc) + timedelta(minutes=payload.hold_minutes or 15) if target == "hold" else None
    booking.updated_at = datetime.now(timezone.utc)
    db.add(BookingStatusHistory(
        booking_id=booking.id,
        previous_status=previous,
        status=target,
        changed_by_admin_id=admin.id,
        created_at=booking.updated_at,
    ))
    event = {
        "confirmed": "booking_confirmed",
        "rejected": "booking_rejected",
        "cancelled": "booking_cancelled",
    }.get(target, "booking_status_changed")
    status_event_suffix = f"{previous}_to_{target}:{booking.updated_at:%Y%m%dT%H%M%S%f}"
    queue_notification(db, booking, event, event_suffix=status_event_suffix)
    record_audit_event(
        db,
        admin=admin,
        action="booking_status_change",
        outcome="success",
        target_type="booking",
        target_id=booking.id,
        ip_address=extract_client_ip(request),
        metadata={"booking_reference": booking.booking_reference, "previous_status": previous, "new_status": target},
    )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return booking_out(booking)


@router.post("/bookings/{booking_id}/handover/send-otp", status_code=202)
def admin_send_handover_otp(
    booking_id: int,
    request: Request,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        return send_handover_otp(db, booking_id, admin, remote_ip=extract_client_ip(request))
    except HandoverError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        raise HTTPException(exc.status_code, exc.message, headers=headers) from exc


@router.post("/bookings/{booking_id}/handover/verify")
def admin_verify_handover_otp(
    booking_id: int,
    payload: BookingHandoverVerify,
    request: Request,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    try:
        return verify_handover_otp(db, booking_id, payload.code, admin, remote_ip=extract_client_ip(request))
    except HandoverError as exc:
        headers = {"Retry-After": str(exc.retry_after)} if exc.retry_after else None
        raise HTTPException(exc.status_code, exc.message, headers=headers) from exc


@router.patch("/bookings/{booking_id}/customer-visible")
def update_customer_visible_booking_fields(
    booking_id: int,
    payload: BookingCustomerVisibleUpdate,
    request: Request,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    booking = db.get(Booking, booking_id)
    if not booking:
        raise HTTPException(404, "Booking not found.")
    fields = payload.model_fields_set
    changed = False
    previous_payment_status = booking.payment_status
    if "customer_safe_remarks" in fields:
        if booking.customer_safe_remarks != payload.customer_safe_remarks:
            booking.customer_safe_remarks = payload.customer_safe_remarks
            changed = True
    if payload.payment_status is not None and booking.payment_status != payload.payment_status:
        booking.payment_status = payload.payment_status
        changed = True
    if changed:
        booking.updated_at = datetime.now(timezone.utc)
        suffix = f"customer_view:{booking.updated_at:%Y%m%dT%H%M%S%f}"
        queue_notification(db, booking, "booking_modified", event_suffix=suffix)
        record_audit_event(
            db,
            admin=admin,
            action="booking_customer_visible_update",
            outcome="success",
            target_type="booking",
            target_id=booking.id,
            ip_address=extract_client_ip(request),
            metadata={
                "booking_reference": booking.booking_reference,
                "previous_payment_status": previous_payment_status,
                "new_payment_status": booking.payment_status,
            },
        )
        db.commit()
    return {
        "booking_reference": booking.booking_reference,
        "payment_status": booking.payment_status,
        "customer_safe_remarks": booking.customer_safe_remarks,
        "updated_at": as_utc(booking.updated_at),
    }


@router.delete("/bookings/{booking_id}/public-status-access", status_code=204)
def revoke_booking_status_access(booking_id: int, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    booking = db.get(Booking, booking_id)
    if not booking:
        raise HTTPException(404, "Booking not found.")
    if booking.public_access_revoked_at is None:
        booking.public_access_revoked_at = datetime.now(timezone.utc)
        record_audit_event(
            db,
            admin=admin,
            action="booking_tracking_revoke",
            outcome="success",
            target_type="booking",
            target_id=booking.id,
            ip_address=extract_client_ip(request),
            metadata={"booking_reference": booking.booking_reference},
        )
        db.commit()
    return Response(status_code=204)


@router.post("/bookings/{booking_id}/driving-licence/reveal")
def reveal_booking_driving_licence(
    booking_id: int,
    request: Request,
    admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    booking = db.get(Booking, booking_id)
    if not booking:
        raise HTTPException(404, "Booking not found.")
    if not booking.driving_licence_encrypted:
        raise HTTPException(404, "No driving licence number is recorded for this booking.")
    try:
        plaintext = decrypt_driving_licence(booking.driving_licence_encrypted)
    except FieldEncryptionError as exc:
        logger.warning(
            "Driving licence decryption unavailable for booking_id=%s (%s)",
            booking_id,
            type(exc).__name__,
        )
        raise HTTPException(503, str(exc)) from exc
    record_audit_event(
        db,
        admin=admin,
        action="booking_driving_licence_reveal",
        outcome="success",
        target_type="booking",
        target_id=booking.id,
        ip_address=extract_client_ip(request),
        metadata={
            "booking_reference": booking.booking_reference,
            "masked_value": booking.driving_licence_masked,
        },
    )
    db.commit()
    return JSONResponse(
        content={
            "booking_id": booking.id,
            "booking_reference": booking.booking_reference,
            "driving_licence_number": plaintext,
            "driving_licence_masked": booking.driving_licence_masked,
        },
        headers={"Cache-Control": "no-store", "Pragma": "no-store"},
    )


@router.patch("/bookings/{booking_id}/details")
def modify_booking(booking_id: int, payload: BookingModify, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    booking = db.scalar(select(Booking).options(selectinload(Booking.car).selectinload(Car.images)).where(Booking.id == booking_id).with_for_update())
    if not booking:
        db.rollback()
        raise HTTPException(404, "Booking not found.")
    if booking.status not in {"pending", "confirmed"}:
        db.rollback()
        raise HTTPException(409, "Only pending or confirmed bookings can be modified.")
    db.scalar(select(Car).where(Car.id == booking.car_id).with_for_update())
    pickup, returns = as_utc(payload.pickup_datetime), as_utc(payload.return_datetime)
    if pickup <= datetime.now(timezone.utc):
        db.rollback()
        raise HTTPException(422, "Pickup time must be in the future.")
    if unavailable_overlaps(db, booking.car_id, pickup, returns, exclude_booking_id=booking.id):
        db.rollback()
        raise HTTPException(409, "Another reservation or availability block overlaps these dates.")
    car = booking.car
    if not car.is_active or not car.is_available or car.maintenance_status != "operational":
        db.rollback()
        raise HTTPException(409, "This vehicle is unavailable.")
    try:
        snapshot = price_snapshot(
            booking.car,
            pickup,
            returns,
            extra_charges=payload.extra_charges,
            discount=payload.discount,
            locked_deposit=booking.security_deposit_snapshot,
        )
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, str(exc)) from exc
    booking.pickup_datetime = pickup
    booking.return_datetime = returns
    booking.rental_amount_estimate = snapshot["rental_amount"]
    booking.hourly_rate_snapshot = snapshot["hourly_rate_snapshot"]
    booking.daily_rate_snapshot = snapshot["daily_rate_snapshot"]
    booking.rental_duration_minutes = snapshot["rental_duration_minutes"]
    booking.extra_charges_snapshot = snapshot["extra_charges_snapshot"]
    booking.discount_snapshot = snapshot["discount_snapshot"]
    booking.security_deposit_snapshot = snapshot["security_deposit_snapshot"]
    booking.final_total_snapshot = snapshot["final_total_snapshot"]
    booking.updated_at = datetime.now(timezone.utc)
    suffix = f"{pickup:%Y%m%dT%H%M}:{returns:%Y%m%dT%H%M}:{payload.extra_charges}:{payload.discount}"
    queue_notification(db, booking, "booking_modified", event_suffix=suffix)
    record_audit_event(
        db,
        admin=admin,
        action="booking_modify",
        outcome="success",
        target_type="booking",
        target_id=booking.id,
        ip_address=extract_client_ip(request),
        metadata={"booking_reference": booking.booking_reference, "final_total": str(booking.final_total_snapshot)},
    )
    try:
        db.commit()
    except SQLAlchemyError:
        db.rollback()
        raise
    return booking_out(booking)


def _block_out(block: AvailabilityBlock) -> dict:
    return {
        "id": block.id, "car_id": block.car_id, "car_name": block.car.name, "kind": block.kind,
        "starts_at": as_utc(block.starts_at), "ends_at": as_utc(block.ends_at), "service_notes": block.service_notes,
    }


@router.get("/calendar")
def admin_calendar(
    start_at: datetime,
    end_at: datetime,
    car_id: int | None = None,
    status_filter: str | None = Query(default=None, alias="status"),
    _admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if start_at.tzinfo is None or end_at.tzinfo is None or end_at <= start_at:
        raise HTTPException(422, "Use a valid timezone-aware calendar range.")
    start_at, end_at = as_utc(start_at), as_utc(end_at)
    if end_at - start_at > timedelta(days=93):
        raise HTTPException(422, "Calendar ranges are limited to 93 days.")
    cars = db.scalars(select(Car).order_by(Car.name)).all()
    booking_query = select(Booking).options(joinedload(Booking.car)).where(
        Booking.pickup_datetime < end_at, Booking.return_datetime > start_at,
    )
    if car_id is not None:
        booking_query = booking_query.where(Booking.car_id == car_id)
    if status_filter == "expired":
        booking_query = booking_query.where(Booking.status == "hold", Booking.hold_expires_at <= datetime.now(timezone.utc))
    elif status_filter in {"pending", "hold", "confirmed", "rejected", "cancelled", "completed"}:
        booking_query = booking_query.where(Booking.status == status_filter)
    bookings = db.scalars(booking_query.order_by(Booking.pickup_datetime)).unique().all()
    now = datetime.now(timezone.utc)
    booking_events = []
    for item in bookings:
        booking_data = booking_out(item)
        booking_events.append({
            "id": item.id, "type": "booking", "booking_reference": item.booking_reference,
            "car_id": item.car_id, "car_name": item.car.name,
            "pickup_datetime": as_utc(item.pickup_datetime), "return_datetime": as_utc(item.return_datetime),
            "status": booking_data.status,
            "overdue": item.status == "confirmed" and as_utc(item.return_datetime) < now,
        })
    block_query = select(AvailabilityBlock).options(joinedload(AvailabilityBlock.car)).where(
        AvailabilityBlock.starts_at < end_at, AvailabilityBlock.ends_at > start_at,
    )
    if car_id is not None:
        block_query = block_query.where(AvailabilityBlock.car_id == car_id)
    blocks = db.scalars(block_query.order_by(AvailabilityBlock.starts_at)).unique().all()
    return {
        "cars": [{"id": car.id, "public_id": car.public_id, "name": car.name} for car in cars],
        "bookings": booking_events,
        "blocks": [_block_out(block) for block in blocks],
    }


@router.get("/availability-blocks")
def list_availability_blocks(
    car_id: int | None = None,
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    _admin: Admin = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    if (start_at is not None and start_at.tzinfo is None) or (end_at is not None and end_at.tzinfo is None):
        raise HTTPException(422, "Use timezone-aware calendar ranges.")
    if start_at and end_at and end_at <= start_at:
        raise HTTPException(422, "Block filter end must be after its start.")
    query = select(AvailabilityBlock).options(joinedload(AvailabilityBlock.car)).order_by(AvailabilityBlock.starts_at)
    if car_id is not None:
        query = query.where(AvailabilityBlock.car_id == car_id)
    if start_at is not None:
        query = query.where(AvailabilityBlock.ends_at > as_utc(start_at))
    if end_at is not None:
        query = query.where(AvailabilityBlock.starts_at < as_utc(end_at))
    return [_block_out(block) for block in db.scalars(query).unique().all()]


@router.post("/cars/{car_id}/availability-blocks", status_code=201)
def create_availability_block(car_id: int, payload: AvailabilityBlockIn, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    car = db.scalar(select(Car).where(Car.id == car_id).with_for_update())
    if not car:
        db.rollback()
        raise HTTPException(404, "Vehicle not found.")
    if unavailable_overlaps(db, car_id, payload.starts_at, payload.ends_at):
        db.rollback()
        raise HTTPException(409, "A confirmed reservation or active hold overlaps this block.")
    block = AvailabilityBlock(car_id=car_id, kind=payload.kind, starts_at=as_utc(payload.starts_at), ends_at=as_utc(payload.ends_at), service_notes=payload.service_notes)
    db.add(block)
    db.flush()
    record_audit_event(
        db,
        admin=admin,
        action="availability_block_create",
        outcome="success",
        target_type="availability_block",
        target_id=block.id,
        ip_address=extract_client_ip(request),
        metadata={"car_id": car_id, "kind": payload.kind},
    )
    db.commit()
    db.refresh(block)
    return _block_out(block)


@router.put("/availability-blocks/{block_id}")
def update_availability_block(block_id: int, payload: AvailabilityBlockIn, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    if db.bind and db.bind.dialect.name == "sqlite":
        db.execute(text("BEGIN IMMEDIATE"))
    block = db.scalar(select(AvailabilityBlock).where(AvailabilityBlock.id == block_id).with_for_update())
    if not block:
        db.rollback()
        raise HTTPException(404, "Availability block not found.")
    db.scalar(select(Car).where(Car.id == block.car_id).with_for_update())
    if unavailable_overlaps(db, block.car_id, payload.starts_at, payload.ends_at):
        db.rollback()
        raise HTTPException(409, "A confirmed reservation or active hold overlaps this block.")
    block.kind = payload.kind
    block.starts_at = as_utc(payload.starts_at)
    block.ends_at = as_utc(payload.ends_at)
    block.service_notes = payload.service_notes
    record_audit_event(
        db,
        admin=admin,
        action="availability_block_update",
        outcome="success",
        target_type="availability_block",
        target_id=block.id,
        ip_address=extract_client_ip(request),
        metadata={"car_id": block.car_id, "kind": payload.kind},
    )
    db.commit()
    return _block_out(block)


@router.delete("/availability-blocks/{block_id}", status_code=204)
def delete_availability_block(block_id: int, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    block = db.get(AvailabilityBlock, block_id)
    if not block:
        raise HTTPException(404, "Availability block not found.")
    car_id = block.car_id
    db.delete(block)
    record_audit_event(
        db,
        admin=admin,
        action="availability_block_delete",
        outcome="success",
        target_type="availability_block",
        target_id=block_id,
        ip_address=extract_client_ip(request),
        metadata={"car_id": car_id},
    )
    db.commit()
    return Response(status_code=204)


@router.get("/notifications")
def list_notifications(status_filter: str | None = Query(default=None, alias="status"), _admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    query = select(NotificationOutbox, Booking.booking_reference).join(Booking).order_by(NotificationOutbox.created_at.desc()).limit(200)
    if status_filter:
        query = query.where(NotificationOutbox.status == status_filter)
    return [{
        "id": row.id, "booking_reference": reference, "event_type": row.event_type,
        "channel": row.channel, "recipient_phone": row.recipient_phone, "recipient_email": row.recipient_email,
        "template_name": row.template_name, "status": row.status, "attempts": row.attempts,
        "provider_message_id": row.provider_message_id, "last_error": row.last_error,
        "next_attempt_at": as_utc(row.next_attempt_at) if row.next_attempt_at else None,
        "created_at": as_utc(row.created_at),
    } for row, reference in db.execute(query).all()]


def _notification_channel_capabilities(settings) -> dict[str, bool]:
    sms_templates = (
        settings.msg91_template_booking_received,
        settings.msg91_template_booking_confirmed,
        settings.msg91_template_booking_rejected,
        settings.msg91_template_booking_cancelled,
        settings.msg91_template_booking_modified,
        settings.msg91_template_booking_status_changed,
        settings.msg91_template_pickup_reminder,
        settings.msg91_template_return_reminder,
    )
    return {
        "sms_available": bool(settings.sms_notifications_enabled and settings.msg91_auth_key and settings.msg91_sender_id and all(sms_templates)),
        "email_available": bool(
            settings.email_provider.lower() == "resend"
            and settings.email_notifications_enabled
            and settings.resend_api_key
            and settings.resend_from_email
        ),
    }


@router.get("/notification-preferences")
def get_notification_preferences(_admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    site = db.get(SiteSettings, 1)
    if not site:
        site = SiteSettings(id=1)
        db.add(site)
        db.commit()
        db.refresh(site)
    return {
        "sms_notifications_enabled": site.sms_notifications_enabled,
        "email_notifications_enabled": site.email_notifications_enabled,
        **_notification_channel_capabilities(get_settings()),
    }


@router.put("/notification-preferences")
def update_notification_preferences(payload: BookingNotificationPreferences, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    capabilities = _notification_channel_capabilities(get_settings())
    if payload.sms_notifications_enabled and not capabilities["sms_available"]:
        raise HTTPException(409, "Configure MSG91 credentials, sender ID, event templates, and the SMS environment switch first.")
    if payload.email_notifications_enabled and not capabilities["email_available"]:
        raise HTTPException(409, "Configure Resend API credentials, sender address, and the email environment switch first.")
    site = db.get(SiteSettings, 1)
    if not site:
        site = SiteSettings(id=1)
        db.add(site)
    site.sms_notifications_enabled = payload.sms_notifications_enabled
    site.email_notifications_enabled = payload.email_notifications_enabled
    record_audit_event(
        db,
        admin=admin,
        action="notification_preferences_update",
        outcome="success",
        target_type="site_settings",
        target_id=1,
        ip_address=extract_client_ip(request),
        metadata={
            "sms_notifications_enabled": site.sms_notifications_enabled,
            "email_notifications_enabled": site.email_notifications_enabled,
        },
    )
    db.commit()
    return {
        "sms_notifications_enabled": site.sms_notifications_enabled,
        "email_notifications_enabled": site.email_notifications_enabled,
        **capabilities,
    }


@router.post("/notifications/{notification_id}/retry")
def retry_notification(notification_id: int, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    row = db.get(NotificationOutbox, notification_id)
    if not row:
        raise HTTPException(404, "Notification not found.")
    if row.status != "failed":
        raise HTTPException(409, "Only definite provider failures can be retried. Check unknown outcomes before taking action.")
    row.status = "pending"
    row.attempts = 0
    row.next_attempt_at = None
    row.last_error = None
    record_audit_event(
        db,
        admin=admin,
        action="notification_retry",
        outcome="success",
        target_type="notification",
        target_id=row.id,
        ip_address=extract_client_ip(request),
        metadata={"event_type": row.event_type, "channel": row.channel},
    )
    db.commit()
    return {"id": row.id, "status": row.status}


@router.get("/settings", response_model=SiteSettingsOut)
def admin_get_settings(_admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    settings = db.get(SiteSettings, 1)
    if not settings:
        settings = SiteSettings(id=1)
        db.add(settings)
        db.commit()
        db.refresh(settings)
    return settings


@router.put("/settings", response_model=SiteSettingsOut)
def admin_update_settings(payload: SiteSettingsIn, request: Request, admin: Admin = Depends(get_current_admin), db: Session = Depends(get_db)):
    settings = db.get(SiteSettings, 1)
    if not settings:
        settings = SiteSettings(id=1)
        db.add(settings)
    for key, value in payload.model_dump().items():
        setattr(settings, key, value)
    record_audit_event(
        db,
        admin=admin,
        action="site_settings_update",
        outcome="success",
        target_type="site_settings",
        target_id=1,
        ip_address=extract_client_ip(request),
    )
    db.commit()
    db.refresh(settings)
    return settings
