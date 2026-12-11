from contextlib import asynccontextmanager
from collections import OrderedDict, deque
from html import escape as html_escape, unescape as html_unescape
import json
import logging
from pathlib import Path, PurePosixPath
import re
from threading import Lock
from time import monotonic
from urllib.parse import quote, urlsplit, urlunsplit
from uuid import UUID, uuid4
import warnings
from xml.etree import ElementTree

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError, OperationalError, SQLAlchemyError
from sqlalchemy import select, text
from sqlalchemy.orm import Session, selectinload
from starlette.middleware.httpsredirect import HTTPSRedirectMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.config import get_settings
from backend.database import Base, engine
from backend.database import get_db
from backend.models import Car, SiteSettings
from backend.routers import admin, bookings, cars
from backend.services.audit import get_correlation_id, reset_correlation_id, set_correlation_id
from backend.services.notifications import apply_webhook_statuses, verify_webhook_signature
from backend.services.object_storage import (
    ObjectStorageError,
    image_csp_source,
    is_legacy_local_path,
    is_s3_object_key,
    resolve_image_url,
)
from backend.security import extract_client_ip, get_current_admin

ROOT = Path(__file__).resolve().parent.parent
FRONTEND = ROOT / "frontend"
_MAX_RATE_KEYS = 10_000
_rate_hits: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()
_rate_hits_lock = Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if get_settings().environment.lower() != "production":
        Base.metadata.create_all(bind=engine)
        from backend.database import SessionLocal
        with SessionLocal() as db:
            if not db.get(SiteSettings, 1):
                db.add(SiteSettings(id=1))
                db.commit()
    yield


_startup_settings = get_settings()
_is_prod = _startup_settings.environment.lower() == "production"
_docs_enabled = _startup_settings.enable_api_docs or not _is_prod
app = FastAPI(
    title="Self-Drive Rental API",
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs" if _docs_enabled else None,
    redoc_url="/redoc" if _docs_enabled else None,
    openapi_url="/openapi.json" if _docs_enabled else None,
)
if _is_prod:
    _allowed_hosts: list[str] = []
    _base_host = urlsplit(_startup_settings.public_base_url.strip()).hostname
    if _base_host:
        _allowed_hosts.append(_base_host)
    for _host in _startup_settings.trusted_hosts.split(","):
        _clean = _host.strip()
        if _clean and _clean not in _allowed_hosts:
            _allowed_hosts.append(_clean)
    if _allowed_hosts:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=_allowed_hosts)
    app.add_middleware(HTTPSRedirectMiddleware)
app.include_router(cars.router)
app.include_router(bookings.router)
app.include_router(admin.router)


PUBLIC_PAGE_METADATA = {
    "index": ("Catrent | Self-drive car rentals", "Find a self-drive rental car for your next journey with Catrent / SunnyBhai."),
    "cars": ("Cars for rent | Catrent", "Browse the self-drive rental cars currently listed by Catrent / SunnyBhai."),
    "about": ("About Catrent | SunnyBhai car rentals", "Learn about Catrent / SunnyBhai and browse self-drive rental vehicles."),
    "contact": ("Contact Catrent | SunnyBhai", "Find public contact information and send a question about a self-drive car rental."),
    "faq": ("Rental questions and answers | Catrent", "Answers to common questions about vehicle browsing, booking requests, estimates and confirmation."),
}
SITEMAP_STATIC_PATHS = ("/", "/cars.html", "/about.html", "/contact.html", "/faq.html")
NOINDEX_PAGES = {"booking", "track-booking", "car-details", "404"}
SITEMAP_URL_LIMIT = 50_000
SITEMAP_NAMESPACE = "http://www.sitemaps.org/schemas/sitemap/0.9"


def _canonical_origin() -> str:
    base = urlsplit(get_settings().public_base_url.strip())
    if not base.hostname:
        raise RuntimeError("PUBLIC_BASE_URL must include a hostname to build canonical URLs.")
    hostname = base.hostname
    if ":" in hostname and not hostname.startswith("["):
        hostname = f"[{hostname}]"
    port_value = base.port
    if port_value in {80 if base.scheme == "http" else 443, 443}:
        port_value = None
    port = f":{port_value}" if port_value else ""
    return urlunsplit(("https", f"{hostname}{port}", "", "", ""))


def _seo_meta_tag(tag: str) -> bool:
    attrs = re.findall(r"\b(name|property)\s*=\s*(['\"])(.*?)\2", tag, flags=re.IGNORECASE)
    for attr, _quote, value in attrs:
        if attr.lower() == "name" and value.lower() in {
            "description", "robots", "twitter:card", "twitter:title", "twitter:description",
            "twitter:image", "twitter:image:alt", "google-site-verification", "msvalidate.01",
        }:
            return True
        if attr.lower() == "property" and (value.lower().startswith("og:") or value.lower() == "twitter:card"):
            return True
    return False


def _render_seo_page(
    filename: str,
    *,
    title: str,
    description: str,
    canonical_path: str,
    noindex: bool = False,
    image_url: str | None = None,
    image_alt: str | None = None,
    image_dimensions: tuple[int, int] | None = None,
    verification_tags: bool = False,
    status_code: int = 200,
) -> HTMLResponse:
    page = (FRONTEND / filename).read_text(encoding="utf-8")
    page = re.sub(r"<meta\b[^>]*>", lambda match: "" if _seo_meta_tag(match.group(0)) else match.group(0), page, flags=re.IGNORECASE)
    page = re.sub(r"<link\b(?=[^>]*\brel\s*=\s*(['\"])canonical\1)[^>]*>", "", page, flags=re.IGNORECASE)
    escaped_title = html_escape(title, quote=True)
    if re.search(r"<title\b[^>]*>.*?</title\s*>", page, flags=re.IGNORECASE | re.DOTALL):
        page = re.sub(r"<title\b[^>]*>.*?</title\s*>", f"<title>{escaped_title}</title>", page, count=1, flags=re.IGNORECASE | re.DOTALL)
    canonical_url = _canonical_origin() + canonical_path
    tags = [
        f'<meta name="description" content="{html_escape(description, quote=True)}">',
        f'<link rel="canonical" href="{html_escape(canonical_url, quote=True)}">',
        f'<meta property="og:title" content="{escaped_title}">',
        f'<meta property="og:description" content="{html_escape(description, quote=True)}">',
        '<meta property="og:type" content="website">',
        f'<meta property="og:url" content="{html_escape(canonical_url, quote=True)}">',
        f'<meta name="twitter:card" content="{"summary_large_image" if image_url else "summary"}">',
        f'<meta name="twitter:title" content="{escaped_title}">',
        f'<meta name="twitter:description" content="{html_escape(description, quote=True)}">',
    ]
    if image_url:
        escaped_image = html_escape(image_url, quote=True)
        escaped_alt = html_escape(image_alt or title, quote=True)
        tags.extend([
            f'<meta property="og:image" content="{escaped_image}">',
            f'<meta property="og:image:alt" content="{escaped_alt}">',
            f'<meta name="twitter:image" content="{escaped_image}">',
            f'<meta name="twitter:image:alt" content="{escaped_alt}">',
        ])
        if image_dimensions and image_dimensions[0] > 0 and image_dimensions[1] > 0:
            tags.extend([
                f'<meta property="og:image:width" content="{image_dimensions[0]}">',
                f'<meta property="og:image:height" content="{image_dimensions[1]}">',
            ])
    if noindex:
        tags.append('<meta name="robots" content="noindex,follow">')
    if verification_tags:
        settings = get_settings()
        if settings.google_site_verification:
            tags.append(f'<meta name="google-site-verification" content="{html_escape(settings.google_site_verification, quote=True)}">')
        if settings.bing_site_verification:
            tags.append(f'<meta name="msvalidate.01" content="{html_escape(settings.bing_site_verification, quote=True)}">')
    meta = "\n    ".join(tags)
    if re.search(r"</head\s*>", page, flags=re.IGNORECASE):
        page = re.sub(r"</head\s*>", f"    {meta}\n</head>", page, count=1, flags=re.IGNORECASE)
    return HTMLResponse(
        page,
        status_code=status_code,
        headers={"X-Robots-Tag": "noindex, follow"} if noindex else None,
    )


def _clean_public_text(value: str | None, limit: int = 240) -> str:
    text_value = re.sub(r"<[^>]*>", " ", html_unescape(value or ""))
    text_value = " ".join(text_value.split())
    return text_value[:limit].rstrip()


def _car_share_image(car: Car) -> tuple[str, str, tuple[int, int] | None] | None:
    settings = get_settings()
    upload_root = Path(settings.uploads_dir).resolve()
    images = sorted(car.images, key=lambda image: (not image.is_primary, image.display_order))
    for image in images:
        image_path = image.image_path or ""
        if is_s3_object_key(image_path):
            try:
                image_url = resolve_image_url(image_path, settings)
            except ObjectStorageError:
                continue
            return image_url, f"{car.name} rental car", None
        if image_path.lower().startswith("https://"):
            return image_path, f"{car.name} rental car", None
        if not is_legacy_local_path(image_path) or "?" in image_path or "#" in image_path:
            continue
        relative = PurePosixPath(image_path.removeprefix("/uploads/"))
        if relative.is_absolute() or not relative.parts or any(part in {"", ".", ".."} for part in relative.parts):
            continue
        local_path = (upload_root / Path(*relative.parts)).resolve()
        try:
            local_path.relative_to(upload_root)
        except ValueError:
            continue
        if not local_path.is_file():
            continue
        dimensions = None
        from PIL import Image
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(local_path) as photo:
                    if (
                        photo.format not in {"JPEG", "PNG", "WEBP"}
                        or photo.width > 12_000
                        or photo.height > 12_000
                        or photo.width * photo.height > 40_000_000
                    ):
                        continue
                    dimensions = (photo.width, photo.height)
        except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
            pass
        image_url = _canonical_origin() + "/uploads/" + quote(relative.as_posix(), safe="/")
        return image_url, f"{car.name} rental car", dimensions
    return None


def _sitemap_urlset(paths: list[str], origin: str) -> bytes:
    root = ElementTree.Element("urlset", xmlns=SITEMAP_NAMESPACE)
    for path in paths:
        item = ElementTree.SubElement(root, "url")
        ElementTree.SubElement(item, "loc").text = origin + path
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


@app.get("/api/whatsapp/webhook", include_in_schema=False)
def verify_whatsapp_webhook(
    mode: str | None = Query(default=None, alias="hub.mode"),
    verify_token: str | None = Query(default=None, alias="hub.verify_token"),
    challenge: str | None = Query(default=None, alias="hub.challenge"),
):
    configured_token = get_settings().whatsapp_webhook_verify_token
    import hmac
    if mode == "subscribe" and configured_token and verify_token and hmac.compare_digest(configured_token, verify_token) and challenge:
        return PlainTextResponse(challenge)
    return JSONResponse(status_code=403, content={"detail": "Webhook verification failed."})


@app.post("/api/whatsapp/webhook", include_in_schema=False)
async def receive_whatsapp_webhook(request: Request):
    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > 1_000_000:
            return JSONResponse(status_code=413, content={"detail": "Webhook payload is too large."})
    body = bytes(body)
    if not verify_webhook_signature(body, request.headers.get("X-Hub-Signature-256")):
        return JSONResponse(status_code=401, content={"detail": "Webhook signature validation failed."})
    try:
        payload = json.loads(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JSONResponse(status_code=400, content={"detail": "Invalid webhook payload."})
    if not _valid_webhook_payload(payload):
        return JSONResponse(status_code=400, content={"detail": "Invalid webhook payload."})
    apply_webhook_statuses(payload)
    return {"received": True}


def _valid_webhook_payload(payload: object) -> bool:
    if not isinstance(payload, dict) or not isinstance(payload.get("entry"), list):
        return False
    for entry in payload["entry"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("changes", []), list):
            return False
        for change in entry.get("changes", []):
            if not isinstance(change, dict) or not isinstance(change.get("value", {}), dict):
                return False
            statuses = change.get("value", {}).get("statuses", [])
            if not isinstance(statuses, list) or any(not isinstance(status, dict) for status in statuses):
                return False
            for status in statuses:
                if any(key in status and not isinstance(status[key], str) for key in ("id", "status")):
                    return False
                errors = status.get("errors", [])
                if not isinstance(errors, list) or any(not isinstance(error, dict) for error in errors):
                    return False
    return True


@app.get("/cars/{public_id}", include_in_schema=False)
def public_car_page(public_id: UUID, db: Session = Depends(get_db)):
    car = db.scalar(
        select(Car).options(selectinload(Car.images)).where(
            Car.public_id == str(public_id), Car.is_active.is_(True)
        )
    )
    if not car:
        raise HTTPException(status_code=404, detail="Vehicle not found.")
    title = f"{car.name} | Catrent car rental"
    description = _clean_public_text(car.description) or _clean_public_text(f"{car.brand} {car.model} self-drive rental car.")
    share_image = _car_share_image(car)
    return _render_seo_page(
        "car-details.html",
        title=title,
        description=description,
        canonical_path=f"/cars/{car.public_id}",
        noindex=not car.is_available or car.maintenance_status != "operational",
        image_url=share_image[0] if share_image else None,
        image_alt=share_image[1] if share_image else None,
        image_dimensions=share_image[2] if share_image else None,
    )


@app.get("/robots.txt", include_in_schema=False)
def robots_txt():
    body = "\n".join((
        "User-agent: *",
        "Allow: /",
        "Disallow: /api/admin/",
        f"Sitemap: {_canonical_origin()}/sitemap.xml",
        "",
    ))
    return PlainTextResponse(body, media_type="text/plain; charset=utf-8")


@app.get("/sitemap.xml", include_in_schema=False)
def sitemap_xml(db: Session = Depends(get_db)):
    origin = _canonical_origin()
    public_cars = db.scalars(
        select(Car.public_id).where(
            Car.is_active.is_(True),
            Car.is_available.is_(True),
            Car.maintenance_status == "operational",
        ).order_by(Car.public_id)
    ).all()
    paths = [*SITEMAP_STATIC_PATHS, *(f"/cars/{public_id}" for public_id in public_cars)]
    if len(paths) <= SITEMAP_URL_LIMIT:
        return Response(content=_sitemap_urlset(paths, origin), media_type="application/xml")

    index = ElementTree.Element("sitemapindex", xmlns=SITEMAP_NAMESPACE)
    sitemap_paths = ["/sitemap-pages.xml"]
    car_chunks = (len(public_cars) + SITEMAP_URL_LIMIT - 1) // SITEMAP_URL_LIMIT
    sitemap_paths.extend(f"/sitemap-cars-{chunk}.xml" for chunk in range(1, car_chunks + 1))
    for path in sitemap_paths:
        item = ElementTree.SubElement(index, "sitemap")
        ElementTree.SubElement(item, "loc").text = origin + path
    xml = ElementTree.tostring(index, encoding="utf-8", xml_declaration=True)
    return Response(content=xml, media_type="application/xml")


@app.get("/sitemap-pages.xml", include_in_schema=False)
def sitemap_pages():
    return Response(content=_sitemap_urlset(list(SITEMAP_STATIC_PATHS), _canonical_origin()), media_type="application/xml")


@app.get("/sitemap-cars-{chunk}.xml", include_in_schema=False)
def sitemap_cars_chunk(chunk: int, db: Session = Depends(get_db)):
    if chunk < 1:
        raise HTTPException(status_code=404, detail="Sitemap not found.")
    public_cars = db.scalars(
        select(Car.public_id).where(
            Car.is_active.is_(True),
            Car.is_available.is_(True),
            Car.maintenance_status == "operational",
        ).order_by(Car.public_id).offset((chunk - 1) * SITEMAP_URL_LIMIT).limit(SITEMAP_URL_LIMIT)
    ).all()
    if not public_cars:
        raise HTTPException(status_code=404, detail="Sitemap not found.")
    paths = [f"/cars/{public_id}" for public_id in public_cars]
    return Response(content=_sitemap_urlset(paths, _canonical_origin()), media_type="application/xml")


@app.get("/llms.txt", include_in_schema=False)
def llms_txt(db: Session = Depends(get_db)):
    origin = _canonical_origin()
    lines = [
        "# Catrent / SunnyBhai",
        "",
        "Catrent / SunnyBhai offers self-drive rental cars. Visitors can browse listed vehicles and submit a booking request.",
        "",
        "## Public pages",
        f"- [Home]({origin}/)",
        f"- [Browse cars]({origin}/cars.html)",
        f"- [About]({origin}/about.html)",
        f"- [Contact]({origin}/contact.html)",
        f"- [Frequently asked questions]({origin}/faq.html)",
        f"- [Booking request]({origin}/booking.html)",
        "",
        "## Booking process",
        "Choose a listed vehicle and travel dates, review the rental estimate, then submit a booking request. The estimate is not a final charge; the team confirms the request and final charges.",
    ]
    site = db.get(SiteSettings, 1)
    contact = []
    if site:
        about = _clean_public_text(site.about_text, 800)
        if about:
            lines.extend(["", "## About", about])
        phone = _clean_public_text(site.phone, 100)
        whatsapp_phone = _clean_public_text(site.whatsapp_phone, 100)
        email = _clean_public_text(site.email, 254)
        if phone:
            contact.append(f"- Phone: {phone}")
        if whatsapp_phone:
            contact.append(f"- WhatsApp: {whatsapp_phone}")
        if email:
            contact.append(f"- Email: {email}")
        address = _clean_public_text(site.address, 400)
        if address:
            contact.append(f"- Address: {address}")
    if contact:
        lines.extend(["", "## Public contact", *contact])
    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; charset=utf-8")


def _check_memory_rate_limit(client_ip: str, bucket: str, limit: int, window_seconds: int) -> bool:
    key = (client_ip, bucket)
    now = monotonic()
    with _rate_hits_lock:
        if len(_rate_hits) >= _MAX_RATE_KEYS:
            for existing_key in list(_rate_hits):
                existing = _rate_hits[existing_key]
                while existing and existing[0] <= now - window_seconds:
                    existing.popleft()
                if not existing:
                    del _rate_hits[existing_key]
            while len(_rate_hits) >= _MAX_RATE_KEYS:
                _rate_hits.popitem(last=False)
        hits = _rate_hits.get(key)
        if hits is None:
            hits = deque()
            _rate_hits[key] = hits
        while hits and hits[0] <= now - window_seconds:
            hits.popleft()
        if len(hits) >= limit:
            _rate_hits.move_to_end(key)
            return False
        hits.append(now)
        _rate_hits.move_to_end(key)
        return True


@app.middleware("http")
async def security_headers(request: Request, call_next):
    settings = get_settings()
    if request.url.path == "/admin" or request.url.path.startswith("/admin/"):
        return JSONResponse(status_code=404, content={"detail": "Not found."}, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})
    if (
        request.url.path.startswith("/api/admin/")
        and request.method in {"POST", "PUT", "PATCH", "DELETE"}
    ):
        origin = request.headers.get("origin")
        if getattr(settings, "environment", "").lower() == "production":
            expected_origin = _canonical_origin()
        else:
            expected_origin = f"{request.url.scheme}://{request.url.netloc}"
        if origin != expected_origin:
            denied = JSONResponse(status_code=403, content={"detail": "Admin requests must come from this website."})
            denied.headers["Cache-Control"] = "no-store"
            return denied

    public_limit = None
    if request.url.path in {"/api/cars", "/api/cars/search"} and request.method == "GET":
        public_limit = ("cars-search", getattr(settings, "public_search_rate_limit", 60), 60)
    elif request.url.path == "/api/cars/recommendations" and request.method == "POST":
        public_limit = ("cars-recommend", max(10, getattr(settings, "public_search_rate_limit", 60) // 2), 60)
    elif request.url.path.startswith("/api/cars/") and request.url.path.endswith("/quote") and request.method == "GET":
        public_limit = ("cars-quote", getattr(settings, "public_search_rate_limit", 60), 60)

    if public_limit is not None:
        bucket, limit_count, window_sec = public_limit
        client_ip = extract_client_ip(request, settings)
        if not _check_memory_rate_limit(client_ip, bucket, limit_count, window_sec):
            limited = JSONResponse(status_code=429, content={"detail": "Too many requests. Please wait and try again."}, headers={"Retry-After": str(window_sec)})
            limited.headers["X-Content-Type-Options"] = "nosniff"
            limited.headers["Cache-Control"] = "no-store"
            return limited

    raw_corr = request.headers.get("x-request-id", "").strip()
    correlation_id = raw_corr[:64] if re.fullmatch(r"[A-Za-z0-9_.-]{8,64}", raw_corr) else uuid4().hex
    corr_token = set_correlation_id(correlation_id)
    try:
        response = await call_next(request)
    finally:
        reset_correlation_id(corr_token)
    response.headers.setdefault("X-Request-ID", correlation_id)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    s3_img_origin = image_csp_source(settings)
    img_src = f"'self' data: {s3_img_origin}" if s3_img_origin else "'self' data:"
    response.headers.setdefault("Content-Security-Policy", f"default-src 'self'; img-src {img_src}; style-src 'self'; font-src 'self'; script-src 'self' https://challenges.cloudflare.com; connect-src 'self' https://challenges.cloudflare.com; frame-src https://challenges.cloudflare.com; base-uri 'self'; form-action 'self'; frame-ancestors 'none'")
    if request.url.path in {"/docs", "/redoc"}:
        response.headers["Content-Security-Policy"] = f"default-src 'self'; img-src {img_src} https://fastapi.tiangolo.com; style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; font-src 'self'; script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; connect-src 'self'; base-uri 'self'; frame-ancestors 'none'"
    admin_path = settings.admin_path
    if request.url.path.startswith("/api/admin") or request.url.path == admin_path or request.url.path.startswith(admin_path + "/"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if request.url.path.startswith("/api/"):
        response.headers["X-Robots-Tag"] = "noindex, nofollow"
    if request.url.path.startswith("/api/bookings/tracking"):
        response.headers["Cache-Control"] = "no-store"
    if settings.environment.lower() == "production" and request.url.scheme == "https":
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    # Detailed exceptions stay in server logs; customers receive a generic response.
    logging.getLogger("catrent").error(
        "Unhandled request failure (%s)", type(exc).__name__,
        exc_info=(type(exc), exc, exc.__traceback__),
    )
    return JSONResponse(status_code=500, content={"detail": "An unexpected server error occurred."}, headers={"Cache-Control": "no-store"})


@app.exception_handler(IntegrityError)
async def integrity_error_handler(request: Request, exc: IntegrityError):
    # Do not log SQL or bound parameters: they can contain customer data.
    logging.getLogger("catrent").warning("Database constraint conflict (%s)", type(exc).__name__)
    return JSONResponse(
        status_code=409,
        content={"detail": "The request conflicts with current data. Refresh and try again."},
        headers={"Cache-Control": "no-store"},
    )


@app.exception_handler(OperationalError)
async def database_unavailable_handler(request: Request, exc: OperationalError):
    # Database exception text can include SQL and customer values; keep it out of logs and responses.
    logging.getLogger("catrent").error("Database operation temporarily unavailable (%s)", type(exc).__name__)
    return JSONResponse(
        status_code=503,
        content={"detail": "The data service is temporarily unavailable. Please retry shortly."},
        headers={"Cache-Control": "no-store", "Retry-After": "2"},
    )


@app.exception_handler(SQLAlchemyError)
async def database_error_handler(request: Request, exc: SQLAlchemyError):
    logging.getLogger("catrent").error(
        "Database request failed (%s) method=%s path=%s request_id=%s",
        type(exc).__name__,
        request.method,
        request.url.path,
        get_correlation_id() or "-",
    )
    return JSONResponse(
        status_code=503,
        content={"detail": "The data service could not complete the request. Please retry shortly."},
        headers={"Cache-Control": "no-store", "Retry-After": "2"},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    # Pydantic errors can include the submitted value; omit it from API responses.
    errors = [{"loc": error.get("loc", []), "msg": error.get("msg", "Invalid value."), "type": error.get("type", "value_error")} for error in exc.errors()]
    return JSONResponse(status_code=422, content={"detail": errors})


@app.get("/api/health")
def health():
    with engine.connect() as connection:
        connection.execute(text("SELECT 1"))
    return {"status": "ok"}


@app.get("/api/site-settings")
def public_site_settings():
    from backend.database import SessionLocal
    with SessionLocal() as db:
        settings = db.get(SiteSettings, 1)
        if not settings:
            return {"brand_name": "", "phone": "", "whatsapp_phone": "", "email": "", "address": "", "maps_url": "", "about_text": "", "verified_advantages": [], "faq_items": [], "business_timezone": get_settings().business_timezone}
        return {
            "brand_name": settings.brand_name, "phone": settings.phone,
            "whatsapp_phone": settings.whatsapp_phone, "email": settings.email,
            "address": settings.address, "maps_url": settings.maps_url,
            "about_text": settings.about_text, "verified_advantages": settings.verified_advantages,
            "faq_items": settings.faq_items, "business_timezone": get_settings().business_timezone,
        }


@app.get("/{page}.html", include_in_schema=False)
def frontend_page(page: str):
    if page in PUBLIC_PAGE_METADATA:
        title, description = PUBLIC_PAGE_METADATA[page]
        canonical_path = "/" if page == "index" else f"/{page}.html"
        return _render_seo_page(
            f"{page}.html",
            title=title,
            description=description,
            canonical_path=canonical_path,
            verification_tags=page == "index",
        )
    if page in NOINDEX_PAGES:
        title = "Page not found | Catrent" if page == "404" else "Catrent"
        description = "This page is not included in public search results."
        return _render_seo_page(
            f"{page}.html",
            title=title,
            description=description,
            canonical_path=f"/{page}.html",
            noindex=True,
            status_code=404 if page == "404" else 200,
        )
    return _render_seo_page(
        "404.html",
        title="Page not found | Catrent",
        description="This page could not be found.",
        canonical_path=f"/{page}.html",
        noindex=True,
        status_code=404,
    )


@app.get("/", include_in_schema=False)
def home():
    title, description = PUBLIC_PAGE_METADATA["index"]
    return _render_seo_page(
        "index.html",
        title=title,
        description=description,
        canonical_path="/",
        verification_tags=True,
    )


@app.get("/favicon.ico", include_in_schema=False)
def favicon():
    return FileResponse(FRONTEND / "assets" / "icons" / "favicon.svg", media_type="image/svg+xml")


def render_admin_template(filename: str) -> HTMLResponse:
    settings = get_settings()
    page = (FRONTEND / "admin" / filename).read_text(encoding="utf-8")
    page = page.replace("__ADMIN_PATH__", html_escape(settings.admin_path, quote=True))
    page = page.replace("__TURNSTILE_SITE_KEY__", html_escape(settings.turnstile_site_key, quote=True))
    page = re.sub(r"</head\s*>", '<meta name="robots" content="noindex,nofollow">\n</head>', page, count=1, flags=re.IGNORECASE)
    return HTMLResponse(page, headers={"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow"})


@app.get(get_settings().admin_path, include_in_schema=False)
def admin_login_page():
    return render_admin_template("login.html")


@app.get(f"{get_settings().admin_path}/dashboard", include_in_schema=False)
def admin_dashboard_page(request: Request, db: Session = Depends(get_db)):
    try:
        get_current_admin(request, db)
    except HTTPException:
        return RedirectResponse(get_settings().admin_path, status_code=303)
    return render_admin_template("dashboard.html")


app.mount("/uploads", StaticFiles(directory=get_settings().uploads_dir, check_dir=False), name="uploads")
app.mount("/", StaticFiles(directory=FRONTEND, html=True), name="frontend")
