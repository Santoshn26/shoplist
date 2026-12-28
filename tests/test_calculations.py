"""Unit tests for pure list & Top Up calculations (no DB or HTTP required)."""

from app.calculations import compute_list_stats, compute_order_summary, compute_topup


def test_list_stats_counts_and_totals_exclude_bought():
    items = [
        {"id": 1, "name": "Milk", "urgency": "now", "approx_price": 56, "bought": False},
        {"id": 2, "name": "Coriander", "urgency": "now", "approx_price": 30, "bought": False},
        {"id": 3, "name": "Rice", "urgency": "wait", "approx_price": 149, "bought": False},
        {"id": 4, "name": "Salt", "urgency": "wait", "approx_price": None, "bought": False},
        {"id": 5, "name": "Soap", "urgency": "wait", "approx_price": 100, "bought": True},
    ]
    stats = compute_list_stats(items, free_delivery_threshold=299)
    assert stats["active_count"] == 4
    assert stats["now_count"] == 2
    assert stats["wait_count"] == 2
    assert stats["est_total"] == 235.0
    assert stats["priced_count"] == 3
    assert stats["unpriced_count"] == 1
    assert stats["is_incomplete"] is True
    assert stats["free_delivery_threshold"] == 299.0


def test_list_stats_empty_and_all_priced():
    empty = compute_list_stats([], 299)
    assert empty["active_count"] == 0
    assert empty["est_total"] == 0.0
    assert empty["is_incomplete"] is False

    priced = compute_list_stats(
        [{"id": 1, "name": "Bread", "urgency": "wait", "approx_price": 45.5, "bought": False}],
        199,
    )
    assert priced["est_total"] == 45.5
    assert priced["unpriced_count"] == 0
    assert priced["is_incomplete"] is False


def test_topup_math_and_selected_projection_exact():
    items = [
        {"id": 1, "name": "Milk", "urgency": "now", "approx_price": 56, "bought": False},
        {"id": 2, "name": "Coriander", "urgency": "now", "approx_price": 30, "bought": False},
        {"id": 3, "name": "Batteries", "urgency": "wait", "approx_price": 120, "bought": False},
        {"id": 4, "name": "Handwash", "urgency": "wait", "approx_price": 90, "bought": False},
        {"id": 5, "name": "Onion", "urgency": "wait", "approx_price": None, "bought": False},
    ]
    res = compute_topup(items, cart=184, threshold=299, selected_ids={1, 2})

    assert res["remaining"] == 115.0
    assert res["selected_count"] == 2
    assert res["selected_priced_total"] == 86.0
    assert res["selected_unpriced_count"] == 0
    assert res["projected_cart"] == 270.0
    assert res["projected_remaining"] == 29.0
    assert res["projected_over"] == 0.0
    assert res["is_incomplete"] is True
    assert res["unpriced_count"] == 1
    assert res["selected_is_incomplete"] is False
    # Exact progress math: 184/299 = 61.5%, 86/299 = 28.8%, total = 90.3% <= 100%
    assert res["progress_pct"] == 61.5
    assert res["projected_pct"] == 28.8
    assert res["progress_pct"] + res["projected_pct"] <= 100.0

    # Order: NOW priced ascending first, then WAIT covering >= remaining (Batteries 120 best_fit), then others
    names = [s["name"] for s in res["suggestions"]]
    assert names[:2] == ["Coriander", "Milk"]
    assert names[2] == "Batteries"
    assert res["suggestions"][2]["best_fit"] is True
    assert names[-1] == "Onion"


def test_topup_selected_unpriced_marks_selection_incomplete():
    items = [
        {"id": 1, "name": "Coriander", "urgency": "now", "approx_price": None, "bought": False},
        {"id": 2, "name": "Rice", "urgency": "wait", "approx_price": 150, "bought": False},
    ]
    res = compute_topup(items, cart=200, threshold=299, selected_ids={1, 2})
    assert res["selected_priced_total"] == 150.0
    assert res["selected_unpriced_count"] == 1
    assert res["selected_is_incomplete"] is True
    assert res["projected_cart"] == 350.0
    assert res["projected_over"] == 51.0
    assert res["projected_remaining"] == 0.0
    assert res["progress_pct"] + res["projected_pct"] == 100.0


def test_topup_cart_already_meets_threshold_or_zero_threshold():
    items = [{"id": 1, "name": "Milk", "urgency": "now", "approx_price": 56, "bought": False}]
    over = compute_topup(items, cart=350, threshold=299)
    assert over["remaining"] == 0.0
    assert over["progress_pct"] == 100.0
    assert over["projected_pct"] == 0.0

    zero = compute_topup(items, cart=0, threshold=0)
    assert zero["remaining"] == 0.0
    assert zero["progress_pct"] == 100.0


def test_remaining_after_all_list_items_math():
    items = [
        {"id": 1, "name": "Milk", "urgency": "wait", "approx_price": 30, "bought": False},
        {"id": 2, "name": "Salt", "urgency": "wait", "approx_price": 10, "bought": False},
    ]
    stats = compute_list_stats(items, free_delivery_threshold=199)
    assert stats["est_total"] == 40.0
    assert stats["remaining_for_free_delivery"] == 159.0

    top = compute_topup(items, cart=0, threshold=199)
    assert top["list_priced_total"] == 40.0
    assert top["all_items_projected_cart"] == 40.0
    assert top["remaining_after_list"] == 159.0
    assert top["over_after_list"] == 0.0

    # With ₹100 already in cart + ₹40 on list = ₹140 -> ₹59 left
    top2 = compute_topup(items, cart=100, threshold=199)
    assert top2["all_items_projected_cart"] == 140.0
    assert top2["remaining_after_list"] == 59.0


def test_order_summary_exact_math():
    summary = compute_order_summary(
        [
            {"name": "Milk", "approx_price": 30},
            {"name": "Salt", "approx_price": 10},
            {"name": "Coriander", "approx_price": None},
        ]
    )
    assert summary["item_count"] == 3
    assert summary["priced_count"] == 2
    assert summary["unpriced_count"] == 1
    assert summary["total_amount"] == 40.0
    assert summary["is_incomplete"] is True
