from decimal import Decimal

from backend.schemas import RecommendationRequest


def score_car(car, estimate: Decimal, available: bool, request: RecommendationRequest) -> dict:
    score = 50 if available else 0
    reasons: list[str] = ["Available for the selected dates" if available else "Unavailable for the selected dates"]
    exact = available

    if request.budget is not None:
        if estimate <= request.budget:
            score += 15
            reasons.append("Estimated rental is within budget")
        else:
            over = estimate - request.budget
            score -= 15
            exact = False
            reasons.append(f"Estimated rental is ₹{over:,.0f} above budget")
    if request.category:
        if (car.vehicle_category or "").casefold() == request.category.casefold():
            score += 12
            reasons.append("Category matches")
        else:
            score -= 8
            exact = False
            reasons.append("Different category")
    if request.minimum_seats is not None:
        if car.seating_capacity >= request.minimum_seats:
            score += 10
            reasons.append(f"Seats {request.minimum_seats} or more")
        else:
            score -= 12
            exact = False
            reasons.append(f"Only {car.seating_capacity} seats")
    if request.fuel_type:
        if (car.fuel_type or "").casefold() == request.fuel_type.casefold():
            score += 8
            reasons.append("Fuel preference matches")
        else:
            score -= 5
            exact = False
            reasons.append(f"Uses {car.fuel_type or 'unspecified fuel'}")
    if request.transmission:
        if (car.transmission or "").casefold() == request.transmission.casefold():
            score += 8
            reasons.append("Transmission preference matches")
        else:
            score -= 5
            exact = False
            reasons.append(f"Uses {car.transmission or 'unspecified transmission'} transmission")
    requested_features = {feature.casefold() for feature in request.features}
    actual_features = {feature.casefold() for feature in (car.additional_features or [])}
    matched = requested_features & actual_features
    missing = requested_features - actual_features
    score += min(10, len(matched) * 2) - min(15, len(missing) * 3)
    if matched:
        reasons.append("Includes " + ", ".join(sorted(matched)))
    if missing:
        exact = False
        reasons.append("Missing " + ", ".join(sorted(missing)))
    score = max(0, min(100, score))
    return {"match_score": score, "match_reasons": reasons, "exact_match": exact}
