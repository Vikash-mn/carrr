from datetime import datetime, timezone
from decimal import Decimal
from math import ceil
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import and_, case, cast, func, literal, select
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Session, selectinload

from backend.database import get_db
from backend.models import AvailabilityBlock, Booking, Car
from backend.schemas import (
    CarImageOut,
    CarPublic,
    CarSearchOut,
    QuoteOut,
    RecommendationOut,
    RecommendationRequest,
    RecommendationResponse,
)
from backend.services.availability import as_utc, availability_for_period, availability_for_period_bulk, blocking_interval_exists
from backend.services.object_storage import resolve_image_url
from backend.services.pricing import estimate_rental
from backend.services.recommendations import score_car

router = APIRouter(prefix="/api/cars", tags=["cars"])


def _escape_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def public_car(car: Car, availability=None) -> CarPublic:
    payload = CarPublic.model_validate(car)
    payload.security_deposit_configured = car.security_deposit is not None
    sorted_images = sorted(car.images, key=lambda image: (not image.is_primary, image.display_order))
    payload.images = [
        CarImageOut(
            image_path=resolve_image_url(image.image_path),
            is_primary=image.is_primary,
            display_order=image.display_order,
        )
        for image in sorted_images
    ]
    payload.primary_image = next((image.image_path for image in payload.images if image.is_primary), None)
    if payload.primary_image is None and payload.images:
        payload.primary_image = payload.images[0].image_path
    if availability is not None:
        payload.available_for_dates = availability.available
        payload.expected_return_at = availability.expected_return_at
        payload.next_available_at = availability.next_available_at
    return payload


def _feature_predicate(feature: str, index: int, dialect: str):
    if dialect == "sqlite":
        values = func.json_each(Car.additional_features).table_valued("key", "value").alias(f"feature_{index}")
        return select(literal(1)).select_from(values).where(values.c.value == feature).exists()
    if dialect == "postgresql":
        return cast(Car.additional_features, JSONB).contains([feature])
    raise HTTPException(500, "Feature search is not configured for this database.")


def _filter_facets(db: Session) -> dict[str, list[str]]:
    active = Car.is_active.is_(True)
    return {
        "categories": list(db.scalars(select(Car.vehicle_category).where(active, Car.vehicle_category.is_not(None)).distinct().order_by(Car.vehicle_category))),
        "transmissions": list(db.scalars(select(Car.transmission).where(active, Car.transmission.is_not(None)).distinct().order_by(Car.transmission))),
        "fuel_types": list(db.scalars(select(Car.fuel_type).where(active, Car.fuel_type.is_not(None)).distinct().order_by(Car.fuel_type))),
    }


@router.get("", response_model=CarSearchOut)
def list_cars(
    q: str | None = Query(default=None, max_length=100),
    category: str | None = Query(default=None, max_length=60),
    transmission: str | None = Query(default=None, max_length=40),
    fuel_type: str | None = Query(default=None, max_length=40),
    seats: int | None = Query(default=None, ge=1, le=100),
    air_conditioning: bool | None = None,
    features: list[str] = Query(default=[]),
    min_price: Decimal | None = Query(default=None, ge=0, max_digits=10, decimal_places=2),
    max_price: Decimal | None = Query(default=None, ge=0, max_digits=10, decimal_places=2),
    sort: str = Query(default="recommended", pattern="^(recommended|price_asc|price_desc|newest)$"),
    pickup_at: datetime | None = None,
    return_at: datetime | None = None,
    page: int = Query(default=1, ge=1, le=1000),
    page_size: int = Query(default=12, ge=1, le=50),
    db: Session = Depends(get_db),
):
    if (pickup_at is None) != (return_at is None):
        raise HTTPException(422, "Provide both pickup_at and return_at to check availability.")
    if min_price is not None and max_price is not None and min_price > max_price:
        raise HTTPException(422, "Minimum price must not exceed maximum price.")
    if len(features) > 20 or any(not feature.strip() or len(feature) > 60 for feature in features):
        raise HTTPException(422, "Choose up to 20 vehicle features, each 60 characters or shorter.")
    if pickup_at is not None and return_at is not None:
        if pickup_at.tzinfo is None or return_at.tzinfo is None or return_at <= pickup_at:
            raise HTTPException(422, "Use timezone-aware dates with return after pickup.")
        if as_utc(pickup_at) <= datetime.now(timezone.utc):
            raise HTTPException(422, "Pickup time must be in the future.")

    filters = _filter_facets(db)
    query = select(Car).where(Car.is_active.is_(True))
    if q and q.strip():
        term = f"%{_escape_like(q.strip())}%"
        query = query.where(
            (Car.name.ilike(term, escape="\\"))
            | (Car.brand.ilike(term, escape="\\"))
            | (Car.model.ilike(term, escape="\\"))
        )
    if category:
        query = query.where(Car.vehicle_category == category)
    if transmission:
        query = query.where(Car.transmission == transmission)
    if fuel_type:
        query = query.where(Car.fuel_type == fuel_type)
    if seats:
        query = query.where(Car.seating_capacity >= seats)
    if air_conditioning is not None:
        query = query.where(Car.air_conditioning.is_(air_conditioning))
    if min_price is not None:
        query = query.where(Car.price_per_day >= min_price)
    if max_price is not None:
        query = query.where(Car.price_per_day <= max_price)
    for index, feature in enumerate(dict.fromkeys(value.strip() for value in features)):
        query = query.where(_feature_predicate(feature, index, db.bind.dialect.name))

    total = db.scalar(select(func.count()).select_from(query.order_by(None).subquery())) or 0
    if sort == "price_asc":
        query = query.order_by(Car.price_per_day.asc(), Car.name.asc())
    elif sort == "price_desc":
        query = query.order_by(Car.price_per_day.desc(), Car.name.asc())
    elif sort == "newest":
        query = query.order_by(Car.created_at.desc(), Car.id.desc())
    else:
        available_order = and_(Car.is_available.is_(True), Car.maintenance_status == "operational")
        if pickup_at is not None and return_at is not None:
            available_order = and_(available_order, ~blocking_interval_exists(Car.id, pickup_at, return_at))
        query = query.order_by(case((available_order, 0), else_=1), Car.created_at.desc(), Car.name.asc())

    cars = db.scalars(query.options(selectinload(Car.images)).offset((page - 1) * page_size).limit(page_size)).unique().all()
    availability_map = (
        availability_for_period_bulk(db, cars, pickup_at, return_at)
        if pickup_at is not None and return_at is not None
        else {}
    )
    items = [
        public_car(car, availability_map.get(car.id) if pickup_at is not None and return_at is not None else None)
        for car in cars
    ]
    return CarSearchOut(items=items, page=page, page_size=page_size, total=total, total_pages=ceil(total / page_size), filters=filters)


router.add_api_route("/search", list_cars, methods=["GET"], response_model=CarSearchOut, name="search_cars")


@router.post("/recommendations", response_model=RecommendationResponse)
def recommend_cars(request: RecommendationRequest, db: Session = Depends(get_db)):
    pickup, returns = as_utc(request.pickup_datetime), as_utc(request.return_datetime)
    if pickup <= datetime.now(timezone.utc):
        raise HTTPException(422, "Pickup time must be in the future.")
    cars = db.scalars(select(Car).options(selectinload(Car.images)).where(Car.is_active.is_(True)).order_by(Car.created_at.desc()).limit(500)).unique().all()
    availability_map = availability_for_period_bulk(db, cars, pickup, returns)
    scored: list[RecommendationOut] = []
    for car in cars:
        availability = availability_map.get(car.id)
        if not availability or not availability.available:
            continue
        try:
            estimate, _units = estimate_rental(car, pickup, returns)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        score = score_car(car, estimate, availability.available, request)
        scored.append(RecommendationOut(car=public_car(car, availability), **score))
    scored.sort(key=lambda item: (-item.match_score, item.car.price_per_day, item.car.name.casefold()))
    exact = [item for item in scored if item.exact_match]
    if exact:
        return RecommendationResponse(recommendations=exact[:10], alternatives=[])
    return RecommendationResponse(recommendations=[], alternatives=scored[:5])


@router.get("/{public_id}", response_model=CarPublic)
def get_car(public_id: UUID, pickup_at: datetime | None = None, return_at: datetime | None = None, db: Session = Depends(get_db)):
    if (pickup_at is None) != (return_at is None):
        raise HTTPException(422, "Provide both pickup_at and return_at to check availability.")
    car = db.scalar(select(Car).options(selectinload(Car.images)).where(Car.public_id == str(public_id), Car.is_active.is_(True)))
    if not car:
        raise HTTPException(404, "Vehicle not found.")
    availability = None
    if pickup_at is not None and return_at is not None:
        if pickup_at.tzinfo is None or return_at.tzinfo is None or return_at <= pickup_at:
            raise HTTPException(422, "Use timezone-aware dates with return after pickup.")
        if as_utc(pickup_at) <= datetime.now(timezone.utc):
            raise HTTPException(422, "Pickup time must be in the future.")
        availability = availability_for_period(db, car, pickup_at, return_at)
    return public_car(car, availability)


@router.get("/{public_id}/quote", response_model=QuoteOut)
def quote(public_id: UUID, pickup_at: datetime, return_at: datetime, db: Session = Depends(get_db)):
    if pickup_at.tzinfo is None or return_at.tzinfo is None or return_at <= pickup_at:
        raise HTTPException(422, "Use timezone-aware dates with return after pickup.")
    if as_utc(pickup_at) <= datetime.now(timezone.utc):
        raise HTTPException(422, "Pickup time must be in the future.")
    car = db.scalar(select(Car).where(Car.public_id == str(public_id), Car.is_active.is_(True)))
    if not car:
        raise HTTPException(404, "Vehicle not found.")
    try:
        amount, units = estimate_rental(car, pickup_at, return_at)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    deposit_configured = car.security_deposit is not None
    deposit = car.security_deposit.quantize(Decimal("0.01")) if deposit_configured else None
    total_payable = (amount + deposit).quantize(Decimal("0.01")) if deposit is not None else None
    return QuoteOut(
        car_public_id=UUID(car.public_id),
        pickup_datetime=as_utc(pickup_at),
        return_datetime=as_utc(return_at),
        rental_amount_estimate=amount,
        security_deposit=deposit,
        security_deposit_configured=deposit_configured,
        total_payable_estimate=total_payable,
        estimated_billing_units=units,
    )
