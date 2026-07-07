from __future__ import annotations

from cc_client.queries import get_soh_by_expiry


class _FakeClient:
    """Stands in for CartonCloudClient; get_stock_on_hand drives POST+poll,
    which we bypass by injecting items directly through a monkeypatched call."""
    write_enabled = False


def test_parses_expiry_qty_per_sku(monkeypatch):
    items = [
        {"details": {"product": {"references": {"code": "FP-A"}}},
         "properties": {"expiryDate": "2026-12-01"},
         "measures": {"quantity": 10}},
        {"details": {"product": {"references": {"code": "FP-A"}}},
         "properties": {"expiryDate": {"date": "2026-08-01"}},
         "measures": {"quantity": 4}},
        {"product": {"code": "FP-B"},
         "properties": {"expiryDate": "2027-01-15"},
         "quantity": 2},
    ]
    monkeypatch.setattr("cc_client.queries.get_stock_on_hand",
                        lambda *a, **k: items)
    rows = get_soh_by_expiry(_FakeClient(), customer_id="c1")
    by = {(r["product_code"], r["expiry_date"]): r["qty"] for r in rows}
    assert by[("FP-A", "2026-12-01")] == 10
    assert by[("FP-A", "2026-08-01")] == 4
    assert by[("FP-B", "2027-01-15")] == 2


def test_product_codes_filter(monkeypatch):
    items = [
        {"product": {"code": "FP-A"}, "properties": {"expiryDate": "2026-12-01"},
         "quantity": 1},
        {"product": {"code": "FP-B"}, "properties": {"expiryDate": "2026-12-01"},
         "quantity": 1},
    ]
    monkeypatch.setattr("cc_client.queries.get_stock_on_hand",
                        lambda *a, **k: items)
    rows = get_soh_by_expiry(_FakeClient(), customer_id="c1",
                             product_codes=["FP-A"])
    assert {r["product_code"] for r in rows} == {"FP-A"}


def test_rows_missing_expiry_or_qty_are_skipped(monkeypatch):
    items = [
        # Valid row: should be included
        {"product": {"code": "FP-A"}, "properties": {"expiryDate": "2026-12-01"},
         "measures": {"quantity": 10}},
        # Missing expiryDate: should be skipped
        {"product": {"code": "FP-B"}, "properties": {}, "measures": {"quantity": 5}},
        # Empty measures (qty is None): should be skipped
        {"product": {"code": "FP-C"}, "properties": {"expiryDate": "2026-12-01"},
         "measures": {}},
    ]
    monkeypatch.setattr("cc_client.queries.get_stock_on_hand",
                        lambda *a, **k: items)
    rows = get_soh_by_expiry(_FakeClient(), customer_id="c1")
    assert len(rows) == 1
    assert rows[0]["product_code"] == "FP-A"
    assert rows[0]["expiry_date"] == "2026-12-01"
    assert rows[0]["qty"] == 10
