from functools import lru_cache
import re
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "Catrent"
    environment: str = "development"
    secret_key: str = ""
    field_encryption_key: str = ""
    database_url: str = "sqlite:///./catrent.db"
    session_cookie_name: str = "catrent_admin_session"
    session_hours: int = Field(default=8, ge=1, le=168)
    secure_cookies: bool = False
    admin_path: str = "/manage-local"
    public_base_url: str = "http://127.0.0.1:8000"
    trusted_hosts: str = ""
    trusted_proxy_ips: str = ""
    enable_api_docs: bool = False
    google_site_verification: str = ""
    bing_site_verification: str = ""
    turnstile_site_key: str = ""
    turnstile_secret_key: str = ""
    uploads_dir: str = "backend/uploads"
    max_upload_bytes: int = Field(default=8_000_000, ge=100_000, le=25_000_000)
    neon_s3_bucket: str = ""
    neon_s3_endpoint: str = ""
    neon_s3_region: str = "us-east-2"
    neon_s3_access_key_id: str = ""
    neon_s3_secret_access_key: str = ""
    business_timezone: str = "Asia/Kolkata"
    whatsapp_access_token: str = ""
    whatsapp_phone_number_id: str = ""
    whatsapp_app_secret: str = ""
    whatsapp_webhook_verify_token: str = ""
    whatsapp_api_version: str = "v27.0"
    whatsapp_template_language: str = "en"
    whatsapp_template_booking_received: str = ""
    whatsapp_template_booking_confirmed: str = ""
    whatsapp_template_booking_rejected: str = ""
    whatsapp_template_booking_cancelled: str = ""
    whatsapp_template_booking_modified: str = ""
    whatsapp_template_pickup_reminder: str = ""
    whatsapp_template_return_reminder: str = ""
    whatsapp_template_booking_status_changed: str = ""
    whatsapp_reminder_hours: int = Field(default=24, ge=1, le=168)
    sms_provider: str = "msg91"
    sms_notifications_enabled: bool = False
    msg91_auth_key: str = ""
    msg91_sender_id: str = ""
    msg91_api_url: str = "https://control.msg91.com/api/v5/flow"
    msg91_template_booking_received: str = ""
    msg91_template_booking_confirmed: str = ""
    msg91_template_booking_rejected: str = ""
    msg91_template_booking_cancelled: str = ""
    msg91_template_booking_modified: str = ""
    msg91_template_pickup_reminder: str = ""
    msg91_template_return_reminder: str = ""
    msg91_template_booking_status_changed: str = ""
    email_notifications_enabled: bool = False
    email_provider: str = "resend"
    resend_api_key: str = ""
    resend_from_email: str = ""
    resend_connect_timeout_seconds: int = Field(default=5, ge=1, le=60)
    resend_response_timeout_seconds: int = Field(default=15, ge=1, le=120)
    booking_otp_expiry_minutes: int = Field(default=5, ge=5, le=5)
    booking_otp_max_attempts: int = Field(default=5, ge=1, le=5)
    booking_otp_session_minutes: int = Field(default=20, ge=1, le=120)
    booking_otp_request_limit: int = Field(default=3, ge=1, le=20)
    booking_otp_ip_request_limit: int = Field(default=10, ge=1, le=100)
    booking_otp_resend_cooldown_seconds: int = Field(default=60, ge=60, le=3600)
    handover_otp_expiry_minutes: int = Field(default=10, ge=10, le=60)
    handover_otp_max_attempts: int = Field(default=5, ge=1, le=10)
    handover_otp_lockout_minutes: int = Field(default=15, ge=1, le=120)
    handover_otp_resend_cooldown_seconds: int = Field(default=60, ge=30, le=3600)
    handover_otp_max_resends: int = Field(default=5, ge=1, le=20)
    public_search_rate_limit: int = Field(default=60, ge=5, le=1000)
    booking_create_rate_limit: int = Field(default=5, ge=1, le=60)
    booking_max_advance_days: int = Field(default=365, ge=7, le=1095)
    booking_max_duration_days: int = Field(default=180, ge=1, le=365)
    notification_max_attempts: int = Field(default=5, ge=1, le=10)
    notification_retry_base_seconds: int = Field(default=60, ge=1, le=3600)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    if not re.fullmatch(r"/manage-[A-Za-z0-9_-]{4,128}", settings.admin_path):
        raise RuntimeError("ADMIN_PATH must be a URL-safe /manage-<random-value> path.")
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", settings.session_cookie_name):
        raise RuntimeError("SESSION_COOKIE_NAME must contain only URL-safe cookie-name characters.")
    if bool(settings.turnstile_site_key) != bool(settings.turnstile_secret_key):
        raise RuntimeError("Set both TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY, or leave both empty.")
    if settings.email_provider.lower() != "resend":
        raise RuntimeError("EMAIL_PROVIDER must be resend.")
    s3_values = (
        settings.neon_s3_bucket.strip(),
        settings.neon_s3_endpoint.strip(),
        settings.neon_s3_access_key_id.strip(),
        settings.neon_s3_secret_access_key.strip(),
    )
    if any(s3_values) and not all(s3_values):
        raise RuntimeError("Set NEON_S3_BUCKET, NEON_S3_ENDPOINT, NEON_S3_ACCESS_KEY_ID, and NEON_S3_SECRET_ACCESS_KEY together.")
    if settings.neon_s3_endpoint.strip():
        endpoint = urlsplit(settings.neon_s3_endpoint.strip())
        if endpoint.scheme not in {"https", "http"} or not endpoint.hostname or endpoint.username or endpoint.password or endpoint.query or endpoint.fragment:
            raise RuntimeError("NEON_S3_ENDPOINT must be a valid http:// or https:// URL.")
    field_key = settings.field_encryption_key.strip()
    if field_key:
        try:
            Fernet(field_key.encode("ascii"))
        except (ValueError, TypeError, UnicodeEncodeError) as exc:
            raise RuntimeError(
                'FIELD_ENCRYPTION_KEY must be a valid Fernet key (generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())").'
            ) from exc
    if settings.environment.lower() == "production":
        if settings.secret_key in {
            "",
            "replace-this-with-a-long-random-secret-before-deployment",
        } or len(settings.secret_key) < 32:
            raise RuntimeError("Set SECRET_KEY to a unique value in production.")
        if not field_key:
            raise RuntimeError(
                'Set FIELD_ENCRYPTION_KEY to a valid Fernet key in production (generate with: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())").'
            )
        if field_key == settings.secret_key:
            raise RuntimeError("FIELD_ENCRYPTION_KEY must be separate from SECRET_KEY in production.")
        if not settings.secure_cookies:
            raise RuntimeError("Set SECURE_COOKIES=true in production.")
        if not settings.session_cookie_name.startswith("__Host-"):
            raise RuntimeError("Set SESSION_COOKIE_NAME to a __Host- prefixed value in production.")
        if len(settings.admin_path[len("/manage-"):]) < 32:
            raise RuntimeError("Set ADMIN_PATH to /manage- followed by at least 32 random characters in production.")
        base = urlsplit(settings.public_base_url)
        if base.scheme != "https" or not base.hostname or base.path not in {"", "/"} or base.query or base.fragment or base.username or base.password:
            raise RuntimeError("Set PUBLIC_BASE_URL to the HTTPS origin where the site is served.")
        if not settings.turnstile_site_key or not settings.turnstile_secret_key:
            raise RuntimeError("Configure TURNSTILE_SITE_KEY and TURNSTILE_SECRET_KEY in production.")
    return settings
