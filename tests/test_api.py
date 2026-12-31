import logging

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.models.system_log import SystemLog
from app.models.tablesmo_batch import TableSmoBatch
from conftest import API_KEY

client = TestClient(app)
auth = {"X-API-Key": API_KEY}
MO = "WH%2FMO%2F00001"


def add_batch(db, **values):
    data = dict(
        batch_no=1, mo_id="WH/MO/00001", consumption=1000, equipment_id_batch="PLC01",
        status_manufacturing=True, actual_consumption_silo_a=10.0, actual_consumption_lq_tetes=20.0,
    )
    db.add(TableSmoBatch(**{**data, **values}))
    db.commit()


@pytest.mark.parametrize("path", ["/api/admin/clear-mo-batch", "/api/admin/scheduler/toggle", "/api/plc/write-field"])
@pytest.mark.parametrize("headers", [{}, {"X-API-Key": "salah"}])
def test_writes_need_key(path, headers):
    assert client.post(path, json={}, headers=headers).status_code == 401


def test_every_write_route_is_guarded():
    unguarded = [
        (method, path)
        for path, item in app.openapi()["paths"].items()
        for method in item
        if method != "get"
        and client.request(method, path.replace("{", "").replace("}", "")).status_code != 401
    ]
    assert unguarded == []


def test_logs_need_key_and_reads_stay_open():
    assert client.get("/api/logs/").status_code == 401
    assert client.get("/api/logs/", headers=auth).status_code == 200
    assert client.get("/api/admin/table/mo-batch").status_code == 200


def test_missing_configuration_fails_closed(monkeypatch):
    from app.core.config import get_settings

    monkeypatch.setattr(get_settings(), "middleware_api_key", "")
    assert client.post("/api/admin/clear-mo-batch", headers=auth).status_code == 503


def test_retry_push_sends_liquids_and_archives(db, odoo):
    add_batch(db)
    body = client.post(f"/api/admin/manual/retry-push-odoo/{MO}", headers=auth).json()
    assert body["status"] == "success"
    assert odoo.sent("update-with-consumptions")[0]["lq114"] == 20
    assert db.query(TableSmoBatch).count() == 0
    assert client.get(f"/api/admin/history/{MO}").json()["status"] == "success"


def test_retry_push_keeps_batch_on_partial_error(db, odoo):
    add_batch(db)
    odoo.replies = {"update-with-consumptions": {"result": {"status": "success", "errors": ["lq114: gagal"]}}}
    body = client.post(f"/api/admin/manual/retry-push-odoo/{MO}", headers=auth).json()
    assert body["status"] == "error"
    assert db.query(TableSmoBatch).count() == 1


def test_held_batch_needs_confirmation(db, odoo):
    add_batch(db, hold_reason="SILO ID 101")
    url = f"/api/admin/manual/retry-push-odoo/{MO}"
    assert client.post(url, headers=auth).json()["status"] == "error"
    assert odoo.sent("update-with-consumptions") == []
    assert client.post(url + "?confirm_incomplete=true", headers=auth).json()["status"] == "success"


def test_dashboard_contract(db):
    add_batch(db, status_manufacturing=False, actual_consumption_silo_a=None)
    data = client.get("/api/admin/table/mo-batch").json()["data"]
    assert data["rows"][0]["actual_consumption_lq_tetes"] == 20
    assert client.get("/api/admin/table/mo-histories").json()["data"]["pagination"]["total"] == 0
    assert client.get("/api/admin/monitor/real-time").status_code == 200


def test_session_id_never_logged(db, odoo):
    logging.getLogger().setLevel(logging.DEBUG)
    add_batch(db)
    client.post(f"/api/admin/manual/retry-push-odoo/{MO}", headers=auth)
    messages = [m for (m,) in db.query(SystemLog.message)]
    assert messages and not any(odoo.SESSION in m for m in messages)
