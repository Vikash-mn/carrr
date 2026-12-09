from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, or_, select
from sqlalchemy.orm import Session

from backend.models import AvailabilityBlock, Booking, Car


BLOCKING_BOOKING_STATUSES = frozenset({"confirmed", "hold"})


def as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _effective_booking_end():
    hold_end = case(
        (Booking.hold_expires_at < Booking.return_datetime, Booking.hold_expires_at),
        else_=Booking.return_datetime,
    )
    return case((Booking.status == "hold", hold_end), else_=Booking.return_datetime)


def _overdue_confirmed(now: datetime):
    return and_(Booking.status == "confirmed", Booking.return_datetime <= as_utc(now))


def blocking_booking_query(car_id: int, pickup: datetime, returns: datetime, *, exclude_booking_id: int | None = None):
    pickup, returns = as_utc(pickup), as_utc(returns)
    now = datetime.now(timezone.utc)
    query = select(Booking.id).where(
        Booking.car_id == car_id,
        Booking.status.in_(BLOCKING_BOOKING_STATUSES),
        Booking.pickup_datetime < returns,
        or_(_effective_booking_end() > pickup, and_(returns > now, _overdue_confirmed(now))),
        or_(Booking.status != "hold", Booking.hold_expires_at.is_not(None)),
    )
    if exclude_booking_id is not None:
        query = query.where(Booking.id != exclude_booking_id)
    return query


def blocking_interval_exists(car_id: int, pickup: datetime, returns: datetime):
    booking_exists = blocking_booking_query(car_id, pickup, returns).exists()
    block_exists = select(AvailabilityBlock.id).where(
        AvailabilityBlock.car_id == car_id,
        AvailabilityBlock.starts_at < as_utc(returns),
        AvailabilityBlock.ends_at > as_utc(pickup),
    ).exists()
    return or_(booking_exists, block_exists)


@dataclass(frozen=True)
class AvailabilityResult:
    available: bool
    expected_return_at: datetime | None = None
    next_available_at: datetime | None = None


def _car_operational(car: Car) -> bool:
    return car.is_active and car.is_available and car.maintenance_status == "operational"


def _next_fit(pickup: datetime, duration_seconds: float, intervals: list[tuple[datetime, datetime]]) -> datetime:
    candidate = pickup
    duration = max(1, int(duration_seconds))
    for starts_at, ends_at in sorted(intervals, key=lambda item: (item[0], item[1])):
        if ends_at <= candidate:
            continue
        if starts_at >= candidate + timedelta(seconds=duration):
            return candidate
        if starts_at < candidate + timedelta(seconds=duration) and ends_at > candidate:
            candidate = max(candidate, ends_at)
    return candidate


def _evaluate_intervals(
    booking_rows: list[tuple[datetime, datetime, str, datetime | None]],
    block_rows: list[tuple[datetime, datetime, str]],
    pickup: datetime,
    returns: datetime,
    now: datetime,
) -> AvailabilityResult:
    intervals: list[tuple[datetime, datetime, str]] = []
    for starts_at, scheduled_end, status, hold_expires_at in booking_rows:
        starts_at = as_utc(starts_at)
        scheduled_end = as_utc(scheduled_end)
        if status == "confirmed" and scheduled_end <= now and returns > now and starts_at < returns:
            # The vehicle may still be with the customer. Its real return cannot be inferred.
            return AvailabilityResult(False)
        ends_at = min(as_utc(hold_expires_at), scheduled_end) if status == "hold" and hold_expires_at else scheduled_end
        if ends_at > starts_at:
            intervals.append((starts_at, ends_at, status))

    intervals.extend((as_utc(start), as_utc(end), kind) for start, end, kind in block_rows)

    overlapping = [(start, end, kind) for start, end, kind in intervals if start < returns and end > pickup]
    if not overlapping:
        return AvailabilityResult(True)

    # Half-open intervals [pickup, return) allow a new rental at the exact return time.
    expected_return = min(end for _start, end, _kind in overlapping)
    next_available = _next_fit(pickup, (returns - pickup).total_seconds(), [(start, end) for start, end, _kind in intervals])
    return AvailabilityResult(False, expected_return_at=expected_return, next_available_at=next_available)


def availability_for_period(db: Session, car: Car, pickup: datetime, returns: datetime, *, now: datetime | None = None) -> AvailabilityResult:
    pickup, returns = as_utc(pickup), as_utc(returns)
    if not _car_operational(car):
        return AvailabilityResult(False)
    now = as_utc(now or datetime.now(timezone.utc))

    booking_rows = db.execute(
        select(Booking.pickup_datetime, Booking.return_datetime, Booking.status, Booking.hold_expires_at)
        .where(
            Booking.car_id == car.id,
            Booking.status.in_(BLOCKING_BOOKING_STATUSES),
            or_(_effective_booking_end() > pickup, and_(returns > now, _overdue_confirmed(now))),
            or_(Booking.status != "hold", Booking.hold_expires_at.is_not(None)),
        )
    ).all()
    block_rows = db.execute(
        select(AvailabilityBlock.starts_at, AvailabilityBlock.ends_at, AvailabilityBlock.kind)
        .where(AvailabilityBlock.car_id == car.id, AvailabilityBlock.ends_at > pickup)
    ).all()
    return _evaluate_intervals(booking_rows, block_rows, pickup, returns, now)


def availability_for_period_bulk(
    db: Session,
    cars: list[Car],
    pickup: datetime,
    returns: datetime,
    *,
    now: datetime | None = None,
) -> dict[int, AvailabilityResult]:
    """Compute availability for many cars in two bulk SQL queries instead of 2*N queries."""
    pickup, returns = as_utc(pickup), as_utc(returns)
    now = as_utc(now or datetime.now(timezone.utc))
    results: dict[int, AvailabilityResult] = {}
    operational_ids: list[int] = []
    for car in cars:
        if _car_operational(car):
            operational_ids.append(car.id)
        else:
            results[car.id] = AvailabilityResult(False)
    if not operational_ids:
        return results

    bookings_by_car: dict[int, list[tuple[datetime, datetime, str, datetime | None]]] = {cid: [] for cid in operational_ids}
    for car_id, starts_at, scheduled_end, status, hold_expires_at in db.execute(
        select(
            Booking.car_id,
            Booking.pickup_datetime,
            Booking.return_datetime,
            Booking.status,
            Booking.hold_expires_at,
        ).where(
            Booking.car_id.in_(operational_ids),
            Booking.status.in_(BLOCKING_BOOKING_STATUSES),
            or_(_effective_booking_end() > pickup, and_(returns > now, _overdue_confirmed(now))),
            or_(Booking.status != "hold", Booking.hold_expires_at.is_not(None)),
        )
    ).all():
        bookings_by_car[car_id].append((starts_at, scheduled_end, status, hold_expires_at))

    blocks_by_car: dict[int, list[tuple[datetime, datetime, str]]] = {cid: [] for cid in operational_ids}
    for car_id, starts_at, ends_at, kind in db.execute(
        select(
            AvailabilityBlock.car_id,
            AvailabilityBlock.starts_at,
            AvailabilityBlock.ends_at,
            AvailabilityBlock.kind,
        ).where(
            AvailabilityBlock.car_id.in_(operational_ids),
            AvailabilityBlock.ends_at > pickup,
        )
    ).all():
        blocks_by_car[car_id].append((starts_at, ends_at, kind))

    for cid in operational_ids:
        results[cid] = _evaluate_intervals(bookings_by_car[cid], blocks_by_car[cid], pickup, returns, now)
    return results


def car_available(db: Session, car: Car, pickup: datetime, returns: datetime, *, exclude_booking_id: int | None = None) -> bool:
    if not _car_operational(car):
        return False
    query = blocking_booking_query(car.id, pickup, returns, exclude_booking_id=exclude_booking_id).limit(1)
    if db.scalar(query) is not None:
        return False
    return db.scalar(select(AvailabilityBlock.id).where(
        AvailabilityBlock.car_id == car.id,
        AvailabilityBlock.starts_at < as_utc(returns),
        AvailabilityBlock.ends_at > as_utc(pickup),
    ).limit(1)) is None


def unavailable_overlaps(db: Session, car_id: int, pickup: datetime, returns: datetime, *, exclude_booking_id: int | None = None) -> bool:
    if db.scalar(blocking_booking_query(car_id, pickup, returns, exclude_booking_id=exclude_booking_id).limit(1)) is not None:
        return True
    return db.scalar(select(AvailabilityBlock.id).where(
        AvailabilityBlock.car_id == car_id,
        AvailabilityBlock.starts_at < as_utc(returns),
        AvailabilityBlock.ends_at > as_utc(pickup),
    ).limit(1)) is not None
