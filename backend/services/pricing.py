from datetime import datetime
from decimal import Decimal, InvalidOperation, ROUND_CEILING

from backend.models import Car
from backend.services.availability import as_utc


MAX_STORED_AMOUNT = Decimal("99999999.99")


def _elapsed_seconds(pickup: datetime, returns: datetime) -> Decimal:
    if pickup is None or returns is None:
        raise ValueError("Pickup and return times are required.")
    try:
        if pickup.tzinfo is None or pickup.utcoffset() is None or returns.tzinfo is None or returns.utcoffset() is None:
            raise ValueError("Pickup and return times must include a valid timezone.")
        seconds = Decimal(str((as_utc(returns) - as_utc(pickup)).total_seconds()))
    except (AttributeError, OverflowError, TypeError, ValueError) as exc:
        raise ValueError("Pickup and return times must be valid datetimes.") from exc
    if not seconds.is_finite() or seconds <= 0:
        raise ValueError("Return time must be after pickup time.")
    return seconds


def _validated_rates(car: Car) -> tuple[Decimal | None, Decimal]:
    try:
        daily_rate = Decimal(str(car.price_per_day))
    except (AttributeError, InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("A valid daily rate is required for this vehicle.") from exc
    if not daily_rate.is_finite() or daily_rate < 0 or daily_rate > MAX_STORED_AMOUNT:
        raise ValueError("The vehicle daily rate must be a finite, non-negative amount.")

    hourly_rate = None
    if car.price_per_hour is not None:
        try:
            hourly_rate = Decimal(str(car.price_per_hour))
        except (AttributeError, InvalidOperation, TypeError, ValueError) as exc:
            raise ValueError("The vehicle hourly rate is invalid.") from exc
        if not hourly_rate.is_finite() or hourly_rate < 0 or hourly_rate > MAX_STORED_AMOUNT:
            raise ValueError("The vehicle hourly rate must be a finite, non-negative amount.")
        if hourly_rate > daily_rate:
            raise ValueError("The vehicle hourly rate cannot exceed its daily rate.")
    return hourly_rate, daily_rate


def estimate_rental(car: Car, pickup: datetime, returns: datetime) -> tuple[Decimal, str]:
    seconds = _elapsed_seconds(pickup, returns)
    hourly_rate, daily_rate = _validated_rates(car)
    hours = (seconds / Decimal(3600)).to_integral_value(rounding=ROUND_CEILING)
    if hourly_rate is not None and seconds < Decimal(86400):
        amount = (hourly_rate * hours).quantize(Decimal("0.01"))
        units = f"{hours} started hour(s)"
    else:
        days = (seconds / Decimal(86400)).to_integral_value(rounding=ROUND_CEILING)
        amount = (daily_rate * days).quantize(Decimal("0.01"))
        units = f"{days} started 24-hour period(s)"
    if amount > MAX_STORED_AMOUNT:
        raise ValueError("The calculated rental amount exceeds the supported currency range.")
    return amount, units


def price_snapshot(
    car: Car,
    pickup: datetime,
    returns: datetime,
    *,
    extra_charges: Decimal = Decimal("0"),
    discount: Decimal = Decimal("0"),
    locked_deposit: Decimal | None = None,
) -> dict:
    amount, units = estimate_rental(car, pickup, returns)
    duration_seconds = _elapsed_seconds(pickup, returns)
    duration_minutes = int((duration_seconds / Decimal(60)).to_integral_value(rounding=ROUND_CEILING))
    uses_hourly = car.price_per_hour is not None and duration_seconds < Decimal(86400)
    extra_charges = extra_charges.quantize(Decimal("0.01"))
    discount = discount.quantize(Decimal("0.01"))
    if discount > amount + extra_charges:
        raise ValueError("Discount cannot exceed the rental amount and extra charges.")
    if locked_deposit is not None:
        deposit = Decimal(str(locked_deposit)).quantize(Decimal("0.01"))
    else:
        if car.security_deposit is None:
            raise ValueError("Security deposit is not configured for this vehicle.")
        deposit = Decimal(str(car.security_deposit)).quantize(Decimal("0.01"))
    if not deposit.is_finite() or deposit < 0 or deposit > MAX_STORED_AMOUNT:
        raise ValueError("Security deposit must be a finite, non-negative amount.")
    net_rental = (amount + extra_charges - discount).quantize(Decimal("0.01"))
    return {
        "rental_amount": net_rental,
        "estimated_billing_units": units,
        "hourly_rate_snapshot": car.price_per_hour if uses_hourly else None,
        "daily_rate_snapshot": car.price_per_day,
        "rental_duration_minutes": duration_minutes,
        "extra_charges_snapshot": extra_charges,
        "discount_snapshot": discount,
        "security_deposit_snapshot": deposit,
        "final_total_snapshot": (net_rental + deposit).quantize(Decimal("0.01")),
    }
