"""Timbangan manual harus tercatat di Odoo tepat satu kali."""
import pytest

from app.models.manual_weighing_sync import ManualWeighingSync
from app.services.plc_manual_weighing_service import get_manual_weighing_service

PATH = "/material-consumption"


@pytest.fixture
def service(plc):
    for address in range(9012, 9053, 4):
        plc.put(address, 1)
    mo = "WH/MO/00012".ljust(16, "\0")
    plc.put(9001, *(ord(mo[i]) << 8 | ord(mo[i + 1]) for i in range(0, 16, 2)))
    plc.put(9009, 23, 0, 500, 0)  # produk 23, 5.00 kg, belum dibaca
    return get_manual_weighing_service()


def test_sent_once_with_login_and_template_id(service, plc, odoo):
    assert service.read_and_sync()
    assert service.read_and_sync()
    sent = odoo.sent(PATH)
    assert len(sent) == 1
    assert sent[0]["product_tmpl_id"] == 23 and "product_id" not in sent[0]
    assert sent[0]["quantity"] == 5
    assert plc.mem[9012] == 1


def test_handshake_failure_does_not_resend(service, plc, odoo):
    plc.fail_writes.add(9012)
    assert not service.read_and_sync()
    plc.fail_writes.clear()
    assert service.read_and_sync()
    assert len(odoo.sent(PATH)) == 1


def test_rejected_is_retried(service, odoo):
    odoo.replies = {PATH: {"result": {"status": "error", "message": "MO done"}}}
    assert not service.read_and_sync()
    odoo.replies = {}
    assert service.read_and_sync()


@pytest.mark.parametrize("applied, total", [(True, 1), (False, 2)])
def test_unknown_result_waits_for_operator(service, odoo, db, applied, total):
    odoo.replies = {PATH: "drop"}
    assert not service.read_and_sync()
    odoo.replies = {}
    assert not service.read_and_sync()
    assert len(odoo.sent(PATH)) == 1
    record = service.list_unresolved(db)[0]
    assert service.resolve(db, record.id, applied)
    assert service.read_and_sync()
    assert len(odoo.sent(PATH)) == total


def test_not_sent_without_database_record(service, odoo, monkeypatch):
    monkeypatch.setattr(service, "_begin_send", lambda *a: (_ for _ in ()).throw(RuntimeError("db down")))
    assert not service.read_and_sync()
    assert odoo.sent(PATH) == []


def test_identical_weighing_after_ack_is_new(service, plc, odoo, db):
    assert service.read_and_sync()
    plc.put(9012, 0)
    assert service.read_and_sync()
    assert len(odoo.sent(PATH)) == 2
    assert db.query(ManualWeighingSync).count() == 2
