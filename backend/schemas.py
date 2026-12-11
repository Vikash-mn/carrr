import re
from datetime import datetime
from decimal import Decimal
from typing import Any, Literal
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict, EmailStr, Field, field_validator, model_validator

from backend.contact_normalization import normalize_email, normalize_phone
from backend.services.field_encryption import normalize_driving_licence


class CarFields(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    brand: str = Field(min_length=1, max_length=80)
    model: str = Field(min_length=1, max_length=80)
    manufacturing_year: int | None = Field(default=None, ge=1950, le=2100)
    description: str = Field(default="", max_length=5000)
    price_per_hour: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    price_per_day: Decimal = Field(ge=0, max_digits=10, decimal_places=2)
    security_deposit: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    extra_kilometer_charge: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    fuel_type: str | None = Field(default=None, max_length=40)
    transmission: str | None = Field(default=None, max_length=40)
    seating_capacity: int = Field(default=5, ge=1, le=100)
    engine_capacity: str | None = Field(default=None, max_length=40)
    mileage: str | None = Field(default=None, max_length=40)
    vehicle_category: str | None = Field(default=None, max_length=60)
    air_conditioning: bool | None = None
    power_steering: bool | None = None
    abs: bool | None = None
    airbags: int | None = Field(default=None, ge=0, le=100)
    gps: bool | None = None
    bluetooth: bool | None = None
    parking_sensors: bool | None = None
    reverse_camera: bool | None = None
    music_system: bool | None = None
    additional_features: list[str] = Field(default_factory=list, max_length=50)
    is_active: bool = True
    is_available: bool = True
    maintenance_status: Literal["operational", "maintenance", "out_of_service"] = "operational"
    availability_notes: str | None = Field(default=None, max_length=2000)
    registration_number: str | None = Field(default=None, max_length=40)
    insurance_expiry_date: str | None = Field(default=None, pattern=r"^$|^\d{4}-\d{2}-\d{2}$")
    registration_document_reference: str | None = Field(default=None, max_length=255)
    internal_notes: str | None = Field(default=None, max_length=5000)

    @field_validator("additional_features")
    @classmethod
    def clean_features(cls, values: list[str]) -> list[str]:
        return list(dict.fromkeys(value.strip() for value in values if value.strip()))

    @model_validator(mode="after")
    def validate_hourly_daily_rate_relationship(self):
        if self.price_per_hour is not None and self.price_per_hour > self.price_per_day:
            raise ValueError("Hourly rate cannot exceed the daily rate.")
        return self


class CarCreate(CarFields):
    pass


class CarUpdate(CarFields):
    pass


class CarImageOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    image_path: str
    is_primary: bool
    display_order: int


class CarPublic(BaseModel):
    public_id: UUID
    name: str
    brand: str
    model: str
    manufacturing_year: int | None
    description: str
    price_per_hour: Decimal | None
    price_per_day: Decimal
    security_deposit: Decimal | None
    security_deposit_configured: bool = False
    extra_kilometer_charge: Decimal | None
    fuel_type: str | None
    transmission: str | None
    seating_capacity: int
    engine_capacity: str | None
    mileage: str | None
    vehicle_category: str | None
    air_conditioning: bool | None
    power_steering: bool | None
    abs: bool | None
    airbags: int | None
    gps: bool | None
    bluetooth: bool | None
    parking_sensors: bool | None
    reverse_camera: bool | None
    music_system: bool | None
    additional_features: list[str]
    is_available: bool
    available_for_dates: bool | None = None
    expected_return_at: datetime | None = None
    next_available_at: datetime | None = None
    primary_image: str | None = None
    images: list[CarImageOut] = Field(default_factory=list)
    model_config = ConfigDict(from_attributes=True)


class BookingCreate(BaseModel):
    car_public_id: UUID
    customer_name: str = Field(min_length=2, max_length=120)
    phone: str = Field(min_length=9, max_length=30)
    email: EmailStr
    driving_licence_number: str = Field(max_length=64)
    pickup_location: str = Field(min_length=2, max_length=240)
    pickup_datetime: AwareDatetime
    return_datetime: AwareDatetime
    message: str | None = Field(default=None, max_length=2000)

    @field_validator("phone")
    @classmethod
    def validate_phone(cls, value: str) -> str:
        normalized = normalize_phone(value)
        if not normalized:
            raise ValueError("Enter an international phone number with its country code.")
        return normalized

    @field_validator("driving_licence_number")
    @classmethod
    def validate_driving_licence(cls, value: str) -> str:
        return normalize_driving_licence(value)

    @field_validator("email", mode="before")
    @classmethod
    def normalize_booking_email(cls, value: Any) -> Any:
        return normalize_email(value) if isinstance(value, str) else value

    @field_validator("customer_name", "pickup_location")
    @classmethod
    def require_nonblank(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("This field cannot be blank.")
        return value

    @model_validator(mode="after")
    def validate_dates(self):
        if self.return_datetime <= self.pickup_datetime:
            raise ValueError("Return time must be after pickup time.")
        return self


class CarSearchOut(BaseModel):
    items: list[CarPublic]
    page: int
    page_size: int
    total: int
    total_pages: int
    filters: dict[str, list[str]]


class RecommendationRequest(BaseModel):
    pickup_datetime: AwareDatetime
    return_datetime: AwareDatetime
    budget: Decimal | None = Field(default=None, ge=0, max_digits=10, decimal_places=2)
    category: str | None = Field(default=None, max_length=60)
    minimum_seats: int | None = Field(default=None, ge=1, le=100)
    fuel_type: str | None = Field(default=None, max_length=40)
    transmission: str | None = Field(default=None, max_length=40)
    features: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def validate_range(self):
        if self.return_datetime <= self.pickup_datetime:
            raise ValueError("Return time must be after pickup time.")
        return self


class RecommendationOut(BaseModel):
    car: CarPublic
    match_score: int
    match_reasons: list[str]
    exact_match: bool


class RecommendationResponse(BaseModel):
    method: Literal["rule_based"] = "rule_based"
    recommendations: list[RecommendationOut]
    alternatives: list[RecommendationOut]


class BookingOut(BaseModel):
    booking_reference: str
    car_public_id: UUID
    car_name: str
    pickup_datetime: datetime
    return_datetime: datetime
    rental_amount_estimate: Decimal
    security_deposit_snapshot: Decimal = Decimal("0.00")
    final_total_snapshot: Decimal = Decimal("0.00")
    status: str
    created_at: datetime
    public_access_expires_at: datetime


class BookingStatusUpdate(BaseModel):
    status: Literal["hold", "confirmed", "rejected", "cancelled", "completed"]
    hold_minutes: int | None = Field(default=None, ge=1, le=1440)


class BookingTrackingOtpRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    booking_reference: str = Field(pattern=r"^CR-[A-Za-z0-9_-]{28}$")
    email: EmailStr
    channel: Literal["email"] = "email"

    @field_validator("email", mode="before")
    @classmethod
    def normalize_tracking_email(cls, value: Any) -> Any:
        return normalize_email(value) if isinstance(value, str) else value


class BookingTrackingOtpVerify(BaseModel):
    model_config = ConfigDict(extra="forbid")

    challenge_token: str = Field(min_length=32, max_length=128)
    code: str = Field(pattern=r"^\d{6}$")


class BookingCustomerVisibleUpdate(BaseModel):
    customer_safe_remarks: str | None = Field(default=None, max_length=2000)
    payment_status: Literal["not_recorded", "unpaid", "partially_paid", "paid", "refunded"] | None = None

    @field_validator("customer_safe_remarks")
    @classmethod
    def clean_remarks(cls, value: str | None) -> str | None:
        cleaned = value.strip() if value else ""
        return cleaned or None


class BookingNotificationPreferences(BaseModel):
    sms_notifications_enabled: bool
    email_notifications_enabled: bool


class BookingModify(BaseModel):
    pickup_datetime: AwareDatetime
    return_datetime: AwareDatetime
    extra_charges: Decimal = Field(default=Decimal("0"), ge=0, max_digits=10, decimal_places=2)
    discount: Decimal = Field(default=Decimal("0"), ge=0, max_digits=10, decimal_places=2)

    @model_validator(mode="after")
    def validate_range(self):
        if self.return_datetime <= self.pickup_datetime:
            raise ValueError("Return time must be after pickup time.")
        return self


class BookingAdminOut(BaseModel):
    id: int
    booking_reference: str
    car_id: int
    car_name: str
    customer_name: str
    phone: str
    email: str | None
    pickup_location: str
    pickup_datetime: datetime
    return_datetime: datetime
    rental_amount_estimate: Decimal
    status: str
    payment_status: str
    customer_safe_remarks: str | None
    message: str | None
    created_at: datetime
    updated_at: datetime
    public_access_expires_at: datetime
    public_access_revoked_at: datetime | None
    hold_expires_at: datetime | None
    handover_completed_at: datetime | None = None
    handover_admin_id: int | None = None
    hourly_rate_snapshot: Decimal | None
    daily_rate_snapshot: Decimal
    rental_duration_minutes: int
    extra_charges_snapshot: Decimal
    discount_snapshot: Decimal
    security_deposit_snapshot: Decimal
    final_total_snapshot: Decimal
    has_driving_licence: bool = False
    driving_licence_masked: str | None = None


class AvailabilityBlockIn(BaseModel):
    kind: Literal["maintenance", "manual"]
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    service_notes: str | None = Field(default=None, max_length=2000)

    @model_validator(mode="after")
    def validate_range(self):
        if self.ends_at <= self.starts_at:
            raise ValueError("Block end must be after its start.")
        return self


class AdminLogin(BaseModel):
    username: str = Field(min_length=1, max_length=80)
    password: str = Field(min_length=1, max_length=256)
    captcha_token: str | None = Field(default=None, max_length=2048)


class AdminOut(BaseModel):
    username: str
    role: str = "admin"


class AdminAccountCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    username: str = Field(min_length=3, max_length=80, pattern=r"^[A-Za-z0-9_.-]{3,80}$")
    password: str = Field(min_length=12, max_length=256)
    role: Literal["admin", "master"] = "admin"


class AdminAccountUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    is_active: bool | None = None
    role: Literal["admin", "master"] | None = None


class AdminChangePassword(BaseModel):
    model_config = ConfigDict(extra="forbid")

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=12, max_length=256)


class BookingHandoverVerify(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str = Field(pattern=r"^\d{6}$")


class SiteSettingsIn(BaseModel):
    brand_name: str = Field(default="", max_length=120)
    phone: str = Field(default="", max_length=40)
    whatsapp_phone: str = Field(default="", max_length=40)
    email: str = Field(default="", max_length=254)
    address: str = Field(default="", max_length=2000)
    maps_url: str = Field(default="", max_length=500)
    about_text: str = Field(default="", max_length=10000)
    verified_advantages: list[str] = Field(default_factory=list, max_length=20)
    faq_items: list[dict[str, str]] = Field(default_factory=list, max_length=30)

    @field_validator("email")
    @classmethod
    def clean_site_email(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", value):
            raise ValueError("Enter a valid business email address or leave it empty.")
        return value

    @field_validator("phone", "whatsapp_phone")
    @classmethod
    def clean_site_phone(cls, value: str) -> str:
        value = value.strip()
        if value and not re.fullmatch(r"\+?[0-9\s().-]{5,40}", value):
            raise ValueError("Phone numbers may contain only digits, spaces, +, parentheses, dots, or hyphens.")
        return value

    @field_validator("faq_items")
    @classmethod
    def validate_faq(cls, items: list[dict[str, str]]) -> list[dict[str, str]]:
        cleaned: list[dict[str, str]] = []
        for item in items:
            question = item.get("question", "").strip()[:300]
            answer = item.get("answer", "").strip()[:2000]
            if question and answer:
                cleaned.append({"question": question, "answer": answer})
        return cleaned

    @field_validator("maps_url")
    @classmethod
    def maps_must_be_http(cls, value: str) -> str:
        value = value.strip()
        if value and not value.lower().startswith(("https://", "http://")):
            raise ValueError("Map links must start with http:// or https://.")
        return value


class SiteSettingsOut(SiteSettingsIn):
    updated_at: datetime | None = None


class QuoteOut(BaseModel):
    car_public_id: UUID
    pickup_datetime: datetime
    return_datetime: datetime
    rental_amount_estimate: Decimal
    security_deposit: Decimal | None
    security_deposit_configured: bool = False
    total_payable_estimate: Decimal | None = None
    estimated_billing_units: str
