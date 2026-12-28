"""Integration tests for ShopList FastAPI routes using an isolated temp SQLite DB."""

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_file = tmp_path / "test_shoplist.db"
    monkeypatch.setenv("DB_PATH", str(db_file))
    monkeypatch.setenv("WEB_USER", "tester")
    monkeypatch.setenv("WEB_PASSWORD", "test-pass-123")
    monkeypatch.setenv("API_TOKEN", "test-api-token-xyz")
    monkeypatch.setenv("DEFAULT_FREE_DELIVERY", "299")
    monkeypatch.delenv("WEB_USERS", raising=False)

    from app.main import app

    with TestClient(app) as tc:
        yield tc


def _login(client: TestClient, username: str = "tester", password: str = "test-pass-123"):
    r = client.post("/api/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return r


def test_auth_required_and_token_works(client):
    assert client.get("/health").status_code == 200
    assert client.post("/api/items", json={"name": "Milk"}).status_code == 401
    assert client.post(
        "/api/items", json={"name": "Milk"}, headers={"Authorization": "Bearer wrong"}
    ).status_code == 401

    r = client.post(
        "/api/items",
        json={"name": "Milk", "added_by": "Siri"},
        headers={"Authorization": "Bearer test-api-token-xyz"},
    )
    assert r.status_code == 201
    data = r.json()
    assert data["item"]["name"] == "Milk"
    assert data["item"]["category"] == "Groceries"  # From Indian starter catalog
    assert data["item"]["approx_price"] is None
    assert data["item"]["added_by"] == "Siri"


def test_comma_separated_multi_add_and_duplicate_warning(client):
    _login(client)
    r = client.post(
        "/api/items",
        json={"name": "Milk, Dhania, , AA Batteries, milk"},
        headers={"X-User-Label": "Alex"},
    )
    assert r.status_code == 201
    body = r.json()
    added_names = [i["name"] for i in body["added"]]
    assert added_names == ["Milk", "Dhania", "AA Batteries"]
    assert all(i["added_by"] == "Alex" for i in body["added"])
    # Dhania alias resolves category Groceries automatically
    dhania = next(i for i in body["added"] if i["name"] == "Dhania")
    assert dhania["category"] == "Groceries"

    # Re-adding mix of existing + new flags duplicates clearly
    r2 = client.post("/api/items", json={"name": "Milk, Salt"})
    assert r2.status_code == 201
    b2 = r2.json()
    assert [i["name"] for i in b2["added"]] == ["Salt"]
    assert [i["name"] for i in b2["duplicates"]] == ["Milk"]


def test_remembered_category_and_price_on_readd(client):
    _login(client)
    r1 = client.post(
        "/api/items",
        json={"name": "Custom Oats", "category": "Kitchen", "quantity": "1 kg", "approx_price": 180},
    )
    item_id = r1.json()["item"]["id"]
    assert client.patch(f"/api/items/{item_id}", json={"bought": True}).status_code == 200

    # Re-add with name only: remembered category, qty, and price come back automatically
    r2 = client.post("/api/items", json={"name": "custom oats"})
    assert r2.status_code == 201
    readded = r2.json()["item"]
    assert readded["category"] == "Kitchen"
    assert readded["quantity"] == "1 kg"
    assert readded["approx_price"] == 180.0


def test_autocomplete_aliases_staples_first_and_already_added(client):
    _login(client)
    # Alias: dhania -> Coriander (without price in starter catalog)
    r = client.get("/api/autocomplete?q=dhania")
    assert r.status_code == 200
    sugs = r.json()["suggestions"]
    assert len(sugs) >= 1
    assert sugs[0]["name"] == "Coriander"
    assert sugs[0]["approx_price"] is None
    assert sugs[0]["matched_alias"] is not None

    # Alias: atta -> Wheat Flour
    r_atta = client.get("/api/autocomplete?q=atta")
    assert r_atta.json()["suggestions"][0]["name"] == "Wheat Flour"

    # Limit max 5 suggestions
    r_many = client.get("/api/autocomplete?q=a")
    assert len(r_many.json()["suggestions"]) <= 5

    # Staple ranked above non-staple & active item shows on_list=True ("Already added")
    client.post("/api/staples", json={"name": "Coriander Powder", "category": "Kitchen", "approx_price": 42})
    client.post("/api/items", json={"name": "Coriander Powder"})
    r_cor = client.get("/api/autocomplete?q=cor")
    cor_sugs = r_cor.json()["suggestions"]
    assert cor_sugs[0]["name"] == "Coriander Powder"
    assert cor_sugs[0]["is_staple"] is True
    assert cor_sugs[0]["on_list"] is True
    assert cor_sugs[0]["approx_price"] == 42.0


def test_list_stats_topup_incomplete_and_version_sync(client):
    _login(client)
    v0 = client.get("/api/version").json()["version"]
    client.post("/api/items", json={"name": "Milk", "approx_price": 56, "urgency": "now"})
    client.post("/api/items", json={"name": "Coriander", "urgency": "now"})
    v1 = client.get("/api/version").json()["version"]
    assert v1 > v0

    listing = client.get("/api/items").json()
    assert listing["stats"]["active_count"] == 2
    assert listing["stats"]["now_count"] == 2
    assert listing["stats"]["est_total"] == 56.0
    assert listing["stats"]["unpriced_count"] == 1
    assert listing["stats"]["is_incomplete"] is True

    topup = client.get("/api/topup?cart=100").json()
    assert topup["remaining"] == 199.0
    assert topup["is_incomplete"] is True
    assert topup["unpriced_count"] == 1
    assert topup["suggestions"][0]["name"] == "Milk"
    assert topup["suggestions"][1]["name"] == "Coriander"

    exp = client.get("/api/export").text
    assert "(no price)" in exp


def test_multi_user_env_var_login(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "multi.db"))
    monkeypatch.setenv("WEB_USERS", "alex:pass-a,sam:pass-b")
    monkeypatch.setenv("API_TOKEN", "tok")
    from app.main import app

    with TestClient(app) as tc:
        assert tc.post("/api/login", json={"username": "alex", "password": "pass-a"}).status_code == 200
        assert tc.post("/api/login", json={"username": "sam", "password": "pass-b"}).status_code == 200
        assert tc.post("/api/login", json={"username": "sam", "password": "wrong"}).status_code == 401


def test_orders_pending_completed_reopen_and_readd(client):
    _login(client)
    r1 = client.post("/api/items", json={"name": "Milk", "approx_price": 30}, headers={"X-User-Label": "Alex"})
    r2 = client.post("/api/items", json={"name": "Coriander"}, headers={"X-User-Label": "Sam"})
    id1, id2 = r1.json()["item"]["id"], r2.json()["item"]["id"]

    # Create pending order from both active items
    v_before = client.get("/api/version").json()["version"]
    oc = client.post(
        "/api/orders",
        json={"title": "Blinkit Run", "item_ids": [id1, id2], "status": "pending", "mark_bought": True},
        headers={"X-User-Label": "Alex"},
    )
    assert oc.status_code == 201
    order = oc.json()["order"]
    assert order["title"] == "Blinkit Run"
    assert order["status"] == "pending"
    assert order["item_count"] == 2
    assert order["total_amount"] == 30.0
    assert order["unpriced_count"] == 1
    assert order["is_incomplete"] is True
    assert order["created_by"] == "Alex"
    assert oc.json()["version"] > v_before

    # Active list should now be empty (items moved to bought)
    assert client.get("/api/items").json()["stats"]["active_count"] == 0

    oid = order["id"]
    # Mark Completed
    done = client.patch(f"/api/orders/{oid}", json={"status": "completed"}, headers={"X-User-Label": "Sam"})
    assert done.status_code == 200
    assert done.json()["order"]["status"] == "completed"
    assert done.json()["order"]["completed_by"] == "Sam"
    assert done.json()["order"]["completed_at"] is not None

    orders_resp = client.get("/api/orders").json()
    assert orders_resp["pending_count"] == 0
    assert orders_resp["completed_count"] == 1

    # Reopen back to Pending
    reopen = client.patch(f"/api/orders/{oid}", json={"status": "pending"})
    assert reopen.json()["order"]["status"] == "pending"
    assert reopen.json()["order"]["completed_at"] is None

    # Re-add items from order back to active list
    readd = client.post(f"/api/orders/{oid}/readd", headers={"X-User-Label": "Sam"})
    assert readd.status_code == 200
    assert len(readd.json()["added"]) == 2
    assert client.get("/api/items").json()["stats"]["active_count"] == 2

    # Delete order record
    assert client.delete(f"/api/orders/{oid}").status_code == 200
    assert client.get("/api/orders").json()["pending_count"] == 0
