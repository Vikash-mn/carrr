from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, false
from sqlalchemy.orm import Mapped, mapped_column, relationship
from sqlalchemy.types import JSON

from backend.database import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Admin(Base):
    __tablename__ = "admins"
    __table_args__ = (
        CheckConstraint("role IN ('master', 'admin')", name="ck_admins_role"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="admin", server_default="admin", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    sessions: Mapped[list["AdminSession"]] = relationship(back_populates="admin", cascade="all, delete-orphan")


class AdminSession(Base):
    __tablename__ = "admin_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    admin_id: Mapped[int] = mapped_column(ForeignKey("admins.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    admin: Mapped[Admin] = relationship(back_populates="sessions")


class Car(Base):
    __tablename__ = "cars"
    __table_args__ = (
        CheckConstraint("price_per_day >= 0", name="ck_car_daily_price_nonnegative"),
        CheckConstraint("price_per_hour IS NULL OR price_per_hour >= 0", name="ck_car_hourly_price_nonnegative"),
        CheckConstraint("security_deposit IS NULL OR security_deposit >= 0", name="ck_car_deposit_nonnegative"),
        CheckConstraint("seating_capacity > 0", name="ck_car_seats_positive"),
        Index("ix_cars_active_category", "is_active", "vehicle_category"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    public_id: Mapped[str] = mapped_column(String(36), unique=True, default=lambda: str(uuid4()), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(120), index=True)
    brand: Mapped[str] = mapped_column(String(80), index=True)
    model: Mapped[str] = mapped_column(String(80))
    manufacturing_year: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    registration_number: Mapped[str | None] = mapped_column(String(40), unique=True)
    price_per_hour: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    price_per_day: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    security_deposit: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    extra_kilometer_charge: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    fuel_type: Mapped[str | None] = mapped_column(String(40), index=True)
    transmission: Mapped[str | None] = mapped_column(String(40), index=True)
    seating_capacity: Mapped[int] = mapped_column(Integer, default=5, nullable=False)
    engine_capacity: Mapped[str | None] = mapped_column(String(40))
    mileage: Mapped[str | None] = mapped_column(String(40))
    vehicle_category: Mapped[str | None] = mapped_column(String(60), index=True)
    air_conditioning: Mapped[bool | None] = mapped_column(Boolean)
    power_steering: Mapped[bool | None] = mapped_column(Boolean)
    abs: Mapped[bool | None] = mapped_column(Boolean)
    airbags: Mapped[int | None] = mapped_column(Integer)
    gps: Mapped[bool | None] = mapped_column(Boolean)
    bluetooth: Mapped[bool | None] = mapped_column(Boolean)
    parking_sensors: Mapped[bool | None] = mapped_column(Boolean)
    reverse_camera: Mapped[bool | None] = mapped_column(Boolean)
    music_system: Mapped[bool | None] = mapped_column(Boolean)
    additional_features: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    is_available: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False, index=True)
    maintenance_status: Mapped[str] = mapped_column(String(20), default="operational", nullable=False)
    availability_notes: Mapped[str | None] = mapped_column(Text)
    insurance_expiry_date: Mapped[str | None] = mapped_column(String(10))
    registration_document_reference: Mapped[str | None] = mapped_column(String(255))
    internal_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    images: Mapped[list["CarImage"]] = relationship(back_populates="car", cascade="all, delete-orphan", order_by="CarImage.display_order")
    bookings: Mapped[list["Booking"]] = relationship(back_populates="car")
    availability_blocks: Mapped[list["AvailabilityBlock"]] = relationship(back_populates="car", cascade="all, delete-orphan")


class CarImage(Base):
    __tablename__ = "car_images"
    id: Mapped[int] = mapped_column(primary_key=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"), index=True)
    image_path: Mapped[str] = mapped_column(String(255))
    is_primary: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    display_order: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    car: Mapped[Car] = relationship(back_populates="images")


class Booking(Base):
    __tablename__ = "bookings"
    __table_args__ = (
        CheckConstraint("return_datetime > pickup_datetime", name="ck_booking_date_order"),
        CheckConstraint("rental_amount_estimate >= 0", name="ck_booking_amount_nonnegative"),
        Index("ix_booking_car_status_dates", "car_id", "status", "pickup_datetime", "return_datetime"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_reference: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="RESTRICT"), index=True)
    customer_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(30), index=True)
    email: Mapped[str | None] = mapped_column(String(254))
    pickup_location: Mapped[str] = mapped_column(String(240))
    pickup_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    return_datetime: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    rental_amount_estimate: Mapped[Decimal] = mapped_column(Numeric(10, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    payment_status: Mapped[str] = mapped_column(String(24), default="not_recorded", nullable=False)
    customer_safe_remarks: Mapped[str | None] = mapped_column(Text)
    hold_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    public_access_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    public_access_revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handover_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    handover_admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"), index=True)
    hourly_rate_snapshot: Mapped[Decimal | None] = mapped_column(Numeric(10, 2))
    daily_rate_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    rental_duration_minutes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    extra_charges_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    discount_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    security_deposit_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    final_total_snapshot: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"), nullable=False)
    driving_licence_encrypted: Mapped[str | None] = mapped_column(Text)
    driving_licence_masked: Mapped[str | None] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    car: Mapped[Car] = relationship(back_populates="bookings")
    notifications: Mapped[list["NotificationOutbox"]] = relationship(back_populates="booking", cascade="all, delete-orphan")
    status_history: Mapped[list["BookingStatusHistory"]] = relationship(back_populates="booking", cascade="all, delete-orphan", order_by="BookingStatusHistory.created_at")
    handover_challenges: Mapped[list["BookingHandoverChallenge"]] = relationship(back_populates="booking", cascade="all, delete-orphan")


class BookingStatusHistory(Base):
    __tablename__ = "booking_status_history"
    __table_args__ = (Index("ix_booking_status_history_booking_time", "booking_id", "created_at"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True)
    previous_status: Mapped[str | None] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    changed_by_admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    booking: Mapped[Booking] = relationship(back_populates="status_history")


class BookingTrackingChallenge(Base):
    __tablename__ = "booking_tracking_challenges"
    __table_args__ = (
        CheckConstraint("delivery_channel IN ('sms', 'email')", name="ck_booking_tracking_channel"),
        CheckConstraint("attempts >= 0", name="ck_booking_tracking_attempts_nonnegative"),
        Index("ix_booking_tracking_challenges_ip_created", "ip_key_hash", "created_at"),
        Index("ix_booking_tracking_challenges_rate_created", "rate_key_hash", "created_at"),
        Index("ix_booking_tracking_challenges_expiry", "expires_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int | None] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    challenge_token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    otp_hash: Mapped[str | None] = mapped_column(String(64))
    delivery_channel: Mapped[str] = mapped_column(String(8), default="email", server_default="email", nullable=False)
    rate_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    ip_key_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BookingTrackingSession(Base):
    __tablename__ = "booking_tracking_sessions"
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, index=True)


class BookingHandoverChallenge(Base):
    __tablename__ = "booking_handover_challenges"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="ck_booking_handover_attempts_nonnegative"),
        CheckConstraint("resend_count >= 0", name="ck_booking_handover_resends_nonnegative"),
        Index("ix_booking_handover_challenges_booking_created", "booking_id", "created_at"),
        Index("ix_booking_handover_challenges_expiry", "expires_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True)
    otp_hash: Mapped[str | None] = mapped_column(String(64))
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    resend_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_by_admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"), index=True)
    consumed_by_admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    consumed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    booking: Mapped[Booking] = relationship(back_populates="handover_challenges")


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"
    __table_args__ = (
        Index("ix_admin_audit_logs_action_created", "action", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    admin_id: Mapped[int | None] = mapped_column(ForeignKey("admins.id", ondelete="SET NULL"), index=True)
    actor_username: Mapped[str] = mapped_column(String(80), default="", nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    target_type: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    outcome: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    correlation_id: Mapped[str] = mapped_column(String(64), default="", nullable=False, index=True)
    ip_address: Mapped[str] = mapped_column(String(64), default="", nullable=False)
    metadata_json: Mapped[dict[str, object]] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class SecurityRateLimit(Base):
    __tablename__ = "security_rate_limits"
    id: Mapped[int] = mapped_column(primary_key=True)
    bucket_key_hash: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    window_started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    hit_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False, index=True)


class AvailabilityBlock(Base):
    __tablename__ = "availability_blocks"
    __table_args__ = (
        CheckConstraint("ends_at > starts_at", name="ck_availability_block_date_order"),
        Index("ix_availability_blocks_car_dates", "car_id", "starts_at", "ends_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    car_id: Mapped[int] = mapped_column(ForeignKey("cars.id", ondelete="CASCADE"), nullable=False, index=True)
    kind: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    starts_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ends_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    service_notes: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    car: Mapped[Car] = relationship(back_populates="availability_blocks")


class NotificationOutbox(Base):
    __tablename__ = "notification_outbox"
    id: Mapped[int] = mapped_column(primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), nullable=False, index=True)
    event_key: Mapped[str] = mapped_column(String(160), unique=True, nullable=False, index=True)
    event_type: Mapped[str] = mapped_column(String(40), nullable=False, index=True)
    channel: Mapped[str] = mapped_column(String(16), default="whatsapp", server_default="whatsapp", nullable=False, index=True)
    recipient_phone: Mapped[str | None] = mapped_column(String(30))
    recipient_email: Mapped[str | None] = mapped_column(String(254))
    template_name: Mapped[str] = mapped_column(String(100), default="", nullable=False)
    template_language: Mapped[str] = mapped_column(String(20), default="en", nullable=False)
    payload: Mapped[dict[str, object]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(120), index=True)
    last_error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
    booking: Mapped[Booking] = relationship(back_populates="notifications")


class SiteSettings(Base):
    __tablename__ = "site_settings"
    id: Mapped[int] = mapped_column(primary_key=True)
    brand_name: Mapped[str] = mapped_column(String(120), default="", nullable=False)
    phone: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    whatsapp_phone: Mapped[str] = mapped_column(String(40), default="", nullable=False)
    email: Mapped[str] = mapped_column(String(254), default="", nullable=False)
    sms_notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    email_notifications_enabled: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false(), nullable=False)
    address: Mapped[str] = mapped_column(Text, default="", nullable=False)
    maps_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    about_text: Mapped[str] = mapped_column(Text, default="", nullable=False)
    verified_advantages: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)
    faq_items: Mapped[list[dict[str, str]]] = mapped_column(JSON, default=list, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow, nullable=False)
