import asyncio

import pytest

from app.core.scheduler import (
    auto_sync_mo_task,
    plc_read_sync_task,
    process_completed_batches_task,
)
from app.models.tablesmo_batch import TableSmoBatch
from app.models.tablesmo_history import TableSmoHistory
from conftest import make_mo


def send():
    asyncio.run(auto_sync_mo_task())


def read():
    asyncio.run(plc_read_sync_task())


def finish():
    asyncio.run(process_completed_batches_task())


def rows(db, model=TableSmoBatch):
    db.expire_all()
    return db.query(model).order_by(model.batch_no).all()


def test_full_cycle(plc, odoo, db):
    odoo.mos = [make_mo(1), make_mo(2)]
    send()
    assert plc.runnable_slots() == [1, 2]
    plc.run_batch(1)
    plc.put(6072, 1)
    plc.put(6074, 1, 34464)  # 1000.00 kg
    read()
    finish()
    sent = odoo.sent("update-with-consumptions")
    assert len(sent) == 1
    assert (sent[0]["silo101"], sent[0]["lq114"], sent[0]["quantity"]) == (600, 40, 1000)
    assert [b.mo_id for b in rows(db)] == ["WH/MO/00002"]
    assert [h.status for h in rows(db, TableSmoHistory)] == ["completed"]


def test_failed_write_releases_nothing_and_recovers(plc, odoo, db):
    odoo.mos = [make_mo(n) for n in range(1, 11)]
    plc.fail_writes.add(7428)  # konsumsi silo 101 pada slot 5
    with pytest.raises(RuntimeError):
        send()
    assert plc.runnable_slots() == []
    assert rows(db) == []
    plc.fail_writes.clear()
    send()
    assert plc.runnable_slots() == list(range(1, 11))


def test_interrupted_release_continues_without_resending(plc, odoo, db, monkeypatch):
    from app.services.plc_handshake_service import get_handshake_service

    handshake = get_handshake_service()
    original = handshake.release_write_slot

    def flaky(slot, mo_id):
        if slot == 2:
            raise RuntimeError("PLC timeout")
        original(slot, mo_id)

    odoo.mos = [make_mo(1), make_mo(2)]
    monkeypatch.setattr(handshake, "release_write_slot", flaky)
    with pytest.raises(RuntimeError):
        send()
    assert plc.runnable_slots() == [1]
    assert [b.plc_released for b in rows(db)] == [True, False]
    monkeypatch.undo()
    plc.run_batch(1)
    read()
    assert plc.runnable_slots() == [2]  # slot 1 tidak dilepas dua kali


def test_failed_batch_is_cancelled_and_archived(plc, odoo, db):
    odoo.mos = [make_mo(1)]
    send()
    plc.run_batch(1)
    plc.put(6073, 1)
    read()
    assert rows(db) == []
    assert [h.status for h in rows(db, TableSmoHistory)] == ["cancelled"]


@pytest.mark.parametrize("status_address", [6072, 6073])
def test_batch_rejected_by_odoo_does_not_block_new_mo(plc, odoo, db, status_address):
    rejected = {"result": {"status": "error", "message": "MO in state done"}}
    odoo.replies = {"update-with-consumptions": rejected, "/cancel": rejected}
    odoo.mos = [make_mo(1)]
    send()
    plc.run_batch(1)
    plc.put(status_address, 1)
    read()
    finish()
    assert len(rows(db)) == 1
    odoo.mos = [make_mo(1), make_mo(2)]
    send()
    assert sorted(b.mo_id for b in rows(db)) == ["WH/MO/00001", "WH/MO/00002"]
    assert plc.runnable_slots() == [1]
    # Setelah Odoo pulih, batch lama terkirim walau slotnya sudah dipakai MO baru.
    odoo.replies = {}
    finish()
    assert [b.mo_id for b in rows(db)] == ["WH/MO/00002"]


def test_active_batch_blocks_new_mo(plc, odoo, db):
    odoo.mos = [make_mo(1)]
    send()
    odoo.mos = [make_mo(2)]
    send()
    assert [b.mo_id for b in rows(db)] == ["WH/MO/00001"]


def test_produced_mo_is_not_sent_twice(plc, odoo, db):
    odoo.mos = [make_mo(1)]
    send()
    plc.run_batch(1)
    plc.put(6072, 1)
    read()
    finish()
    send()
    assert rows(db) == []


def test_over_capacity_mo_is_skipped(plc, odoo, db):
    odoo.mos = [make_mo(1, quantity=2000), make_mo(2, silo101=1200), make_mo(3)]
    send()
    assert [b.mo_id for b in rows(db)] == ["WH/MO/00003"]


@pytest.mark.parametrize("problem", ["no_silo", "units", "bag_component", "mo_name"])
def test_mo_with_incomplete_odoo_setup_is_not_sent(plc, odoo, db, problem):
    mo = make_mo(1)
    if problem == "no_silo":
        for component in mo["components_consumption"]:
            component["equipment"] = None
    elif problem == "units":
        mo["uom"] = "Units"
    elif problem == "bag_component":
        mo["components_consumption"][0]["uom"] = "bag"
    else:
        mo["mo_id"] = "IJ010798"
    odoo.mos = [mo, dict(make_mo(2), uom="kg")]
    send()
    assert [b.mo_id for b in rows(db)] == ["WH/MO/00002"]


@pytest.mark.parametrize("bom_quantity", [1, 50, 1000, 7000])
def test_odoo_quantities_reach_plc_without_multiplication(plc, odoo, db, bom_quantity):
    mo = dict(make_mo(1, quantity=500, silo101=300.25, tetes=20), uom="kg")
    mo["bom_components"] = [{"product_name": "Jagung", "quantity": bom_quantity}]
    odoo.mos = [mo]
    send()
    words = plc.mem
    assert words[7028] << 16 | words[7029] == 30025
    assert words[7067] << 16 | words[7068] == 2000
    assert words[7025] << 16 | words[7026] == 50000


def test_mo_with_doubled_material_is_not_sent(plc, odoo, db):
    # 500 kg, tetapi bahannya 1000 kg: masih muat di mixer, namun jelas terhitung dobel.
    odoo.mos = [make_mo(1, quantity=500, silo101=960, tetes=40), make_mo(2)]
    send()
    assert [b.mo_id for b in rows(db)] == ["WH/MO/00002"]


def test_odoo_is_never_asked_to_consume_from_bom(plc, odoo, db):
    from app.services.odoo_consumption_service import get_consumption_service

    asyncio.run(
        get_consumption_service().process_batch_consumption(
            "WH/MO/00001",
            "PLC01",
            {
                "status_manufacturing": 1,
                "run_mark_done": True,
                "actual_weight_quantity_finished_goods": 990,
                "consumption_silo_a": 600,
            },
        )
    )
    assert [call["auto_consume"] for call in odoo.sent("mark-done")] == [False]


def test_same_silo_components_are_summed(plc, odoo, db):
    mo = make_mo(1, silo101=300)
    mo["components_consumption"].append(dict(mo["components_consumption"][0], to_consume=50))
    odoo.mos = [mo]
    send()
    assert rows(db)[0].consumption_silo_a == 350


@pytest.mark.parametrize(
    "reply",
    [
        {"error": {"code": 100, "message": "Odoo Session Expired"}},
        {"result": {"status": "error", "message": "outside your effective access"}},
    ],
)
def test_odoo_error_is_not_reported_as_empty(odoo, reply):
    odoo.replies = {"mo-list-detailed": reply}
    with pytest.raises(RuntimeError, match="Odoo rejected"):
        send()


def test_invalid_value_holds_batch(plc, odoo, db):
    odoo.mos = [make_mo(1)]
    send()
    plc.run_batch(1)
    plc.put(6028, 0x000A, 0)  # 6553.60 kg
    plc.put(6072, 1)
    read()
    finish()
    batch = rows(db)[0]
    assert "SILO ID 101" in batch.hold_reason
    assert odoo.sent("update-with-consumptions") == []
    odoo.mos = [make_mo(2)]
    send()
    assert len(rows(db)) == 2
