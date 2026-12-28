"""Pure calculation functions for ShopList totals, counts, and Top Up math.

Single source of truth shared by API endpoints and unit tests so displayed
counts, rupee totals, gaps, and progress percentages always add up cleanly.
"""

from __future__ import annotations

from typing import Any


def _to_price(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        num = float(value)
    except (TypeError, ValueError):
        return None
    return round(num, 2) if num >= 0 else None


def compute_list_stats(items: list[dict[str, Any]], free_delivery_threshold: float) -> dict[str, Any]:
    """Compute counts and estimated total strictly from active (unbought) items."""
    active = [i for i in items if not i.get("bought")]
    now_count = sum(1 for i in active if i.get("urgency") == "now")
    wait_count = len(active) - now_count

    priced = [_to_price(i.get("approx_price")) for i in active]
    known_prices = [p for p in priced if p is not None]
    unpriced_count = len(active) - len(known_prices)
    est_total = round(sum(known_prices), 2)
    safe_threshold = round(max(0.0, float(free_delivery_threshold)), 2)

    return {
        "active_count": len(active),
        "now_count": now_count,
        "wait_count": wait_count,
        "est_total": est_total,
        "priced_count": len(known_prices),
        "unpriced_count": unpriced_count,
        "is_incomplete": unpriced_count > 0,
        "free_delivery_threshold": safe_threshold,
        "remaining_for_free_delivery": round(max(0.0, safe_threshold - est_total), 2),
    }


def compute_order_summary(order_items: list[dict[str, Any]]) -> dict[str, Any]:
    """Compute exact item count, priced total, and completeness for an order."""
    priced = [_to_price(i.get("approx_price")) for i in order_items]
    known = [p for p in priced if p is not None]
    unpriced_count = len(order_items) - len(known)
    return {
        "item_count": len(order_items),
        "priced_count": len(known),
        "unpriced_count": unpriced_count,
        "total_amount": round(sum(known), 2),
        "is_incomplete": unpriced_count > 0,
    }


def compute_topup(
    items: list[dict[str, Any]],
    cart: float,
    threshold: float,
    selected_ids: set[int] | None = None,
) -> dict[str, Any]:
    """Rank unbought items for free-delivery top-up and compute exact progress math."""
    safe_cart = round(max(0.0, float(cart)), 2)
    safe_threshold = round(max(0.0, float(threshold)), 2)
    remaining = round(max(0.0, safe_threshold - safe_cart), 2)
    selected = selected_ids or set()

    active = [dict(i) for i in items if not i.get("bought")]

    now_priced = sorted(
        [i for i in active if i.get("urgency") == "now" and _to_price(i.get("approx_price")) is not None],
        key=lambda x: (_to_price(x.get("approx_price")), str(x.get("name", "")).lower()),
    )
    now_unpriced = sorted(
        [i for i in active if i.get("urgency") == "now" and _to_price(i.get("approx_price")) is None],
        key=lambda x: str(x.get("name", "")).lower(),
    )
    wait_priced = [
        i for i in active if i.get("urgency") != "now" and _to_price(i.get("approx_price")) is not None
    ]
    wait_unpriced = sorted(
        [i for i in active if i.get("urgency") != "now" and _to_price(i.get("approx_price")) is None],
        key=lambda x: str(x.get("name", "")).lower(),
    )

    best_fit_id: int | None = None
    if remaining > 0:
        covering = [i for i in wait_priced if _to_price(i.get("approx_price")) >= remaining]
        if covering:
            best = min(covering, key=lambda x: _to_price(x.get("approx_price")) - remaining)
            best_fit_id = best.get("id")
        elif wait_priced:
            best = max(wait_priced, key=lambda x: _to_price(x.get("approx_price")))
            best_fit_id = best.get("id")

        wait_priced.sort(
            key=lambda x: (
                0 if _to_price(x.get("approx_price")) >= remaining else 1,
                abs(_to_price(x.get("approx_price")) - remaining),
                str(x.get("name", "")).lower(),
            )
        )
    else:
        wait_priced.sort(key=lambda x: (_to_price(x.get("approx_price")), str(x.get("name", "")).lower()))

    suggestions: list[dict[str, Any]] = []
    for group in (now_priced, now_unpriced, wait_priced, wait_unpriced):
        for item in group:
            price = _to_price(item.get("approx_price"))
            item["approx_price"] = price
            item["best_fit"] = bool(best_fit_id is not None and item.get("id") == best_fit_id)
            suggestions.append(item)

    unpriced_count = sum(1 for i in suggestions if i["approx_price"] is None)
    list_priced_total = round(
        sum(i["approx_price"] for i in suggestions if i["approx_price"] is not None), 2
    )
    all_items_projected_cart = round(safe_cart + list_priced_total, 2)
    remaining_after_list = round(max(0.0, safe_threshold - all_items_projected_cart), 2)
    over_after_list = round(max(0.0, all_items_projected_cart - safe_threshold), 2)

    selected_items = [i for i in suggestions if i.get("id") in selected]
    selected_priced = [i["approx_price"] for i in selected_items if i["approx_price"] is not None]
    selected_unpriced_count = len(selected_items) - len(selected_priced)
    selected_priced_total = round(sum(selected_priced), 2)

    projected_cart = round(safe_cart + selected_priced_total, 2)
    projected_remaining = round(max(0.0, safe_threshold - projected_cart), 2)
    projected_over = round(max(0.0, projected_cart - safe_threshold), 2)

    if safe_threshold <= 0:
        progress_pct = 100.0
        projected_pct = 0.0
    else:
        progress_pct = round(min(100.0, (safe_cart / safe_threshold) * 100.0), 1)
        projected_pct = round(min(100.0 - progress_pct, (selected_priced_total / safe_threshold) * 100.0), 1)

    return {
        "cart": safe_cart,
        "threshold": safe_threshold,
        "remaining": remaining,
        "list_priced_total": list_priced_total,
        "all_items_projected_cart": all_items_projected_cart,
        "remaining_after_list": remaining_after_list,
        "over_after_list": over_after_list,
        "selected_count": len(selected_items),
        "selected_priced_total": selected_priced_total,
        "selected_unpriced_count": selected_unpriced_count,
        "projected_cart": projected_cart,
        "projected_remaining": projected_remaining,
        "projected_over": projected_over,
        "progress_pct": progress_pct,
        "projected_pct": projected_pct,
        "unpriced_count": unpriced_count,
        "is_incomplete": unpriced_count > 0,
        "selected_is_incomplete": selected_unpriced_count > 0,
        "suggestions": suggestions,
    }
