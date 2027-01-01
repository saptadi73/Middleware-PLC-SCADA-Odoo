import re
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Union, cast

import json

from sqlalchemy.orm import Session

from app.models.tablesmo_batch import TableSmoBatch
from app.models.tablesmo_history import TableSmoHistory
from app.services.plc_handshake_service import get_handshake_service
from app.services.plc_write_service import get_plc_write_service


NumericValue = Union[Decimal, float, int]


class WriteBatchQueueNotReadyError(RuntimeError):
    """Raised when PLC WRITE queue handshake is not ready yet."""


# Sama dengan format yang diterima plc_read_service saat membaca balik dari PLC.
PLC_MO_ID_PATTERN = re.compile(r"[A-Z0-9]{1,5}/MO/\d{4,8}")

# Bahan boleh sedikit lebih berat dari hasil (susut), tetapi tidak berlipat.
MAX_MATERIAL_TO_QUANTITY_RATIO = 1.2


def _to_float(value: Optional[NumericValue]) -> float:
    if value is None:
        return 0.0
    return float(value)


_SILO_NUMBER_TO_LETTER = {
    101: "a",
    102: "b",
    103: "c",
    104: "d",
    105: "e",
    106: "f",
    107: "g",
    108: "h",
    109: "i",
    110: "j",
    111: "k",
    112: "l",
    113: "m",
}

_LIQUID_NUMBER_TO_FIELDS = {
    114: ("component_lq_tetes_name", "consumption_lq_tetes"),
    115: ("component_lq_fml_name", "consumption_lq_fml"),
}

_EQUIPMENT_NUMBER_TO_FIELDS: Dict[int, tuple[str, str]] = {
    **{
        number: (f"component_silo_{letter}_name", f"consumption_silo_{letter}")
        for number, letter in _SILO_NUMBER_TO_LETTER.items()
    },
    **_LIQUID_NUMBER_TO_FIELDS,
}


def _normalize_equipment_key(raw: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(raw or "").strip().lower())


def _load_equipment_aliases() -> Dict[str, int]:
    aliases: Dict[str, int] = {}
    reference_path = Path(__file__).parent.parent / "reference" / "EQUIPMENT_REFERENCE.json"

    if not reference_path.exists():
        return aliases

    try:
        with open(reference_path, "r", encoding="utf-8") as file:
            data = json.load(file)

        for item in data.get("raw_list", []):
            equipment_id = item.get("id")
            if not isinstance(equipment_id, int):
                continue

            for key in ("equipment", "equipment_code", "Product"):
                alias = _normalize_equipment_key(item.get(key))
                if alias:
                    aliases[alias] = equipment_id

            if equipment_id == 114:
                aliases.setdefault("lqtetes", 114)
                aliases.setdefault("lqtestes", 114)
                aliases.setdefault("lqtest", 114)
            if equipment_id == 115:
                aliases.setdefault("lqfml", 115)

    except Exception:
        return aliases

    return aliases


_EQUIPMENT_ALIAS_TO_NUMBER = _load_equipment_aliases()


def _extract_silo_number(equipment: Optional[Dict[str, Any]]) -> Optional[int]:
    if not equipment:
        return None

    code = str(equipment.get("code") or "")
    name = str(equipment.get("name") or "")
    combined = f"{code} {name}".lower()

    match = re.search(r"(\d{3})", combined)
    if match:
        number = int(match.group(1))
        if number in _EQUIPMENT_NUMBER_TO_FIELDS:
            return number

    for candidate in (_normalize_equipment_key(code), _normalize_equipment_key(name)):
        mapped = _EQUIPMENT_ALIAS_TO_NUMBER.get(candidate)
        if mapped in _EQUIPMENT_NUMBER_TO_FIELDS:
            return mapped

    return None


def _apply_component_to_batch(batch: TableSmoBatch, component: Dict[str, Any]) -> None:
    silo_number = _extract_silo_number(component.get("equipment"))
    if not silo_number:
        return

    component_name_field, consumption_field = _EQUIPMENT_NUMBER_TO_FIELDS[silo_number]

    component_name = component.get("product_name")
    # to_consume dari Odoo sudah total untuk seluruh MO: dipakai apa adanya,
    # tidak pernah dikalikan lagi dengan qty MO atau qty BoM.
    consumption_value = component.get("to_consume")
    if consumption_value is None:
        consumption_value = component.get("consumed")

    setattr(batch, component_name_field, component_name)
    # Satu silo bisa muncul di beberapa baris komponen: jumlahkan, jangan timpa.
    planned = getattr(batch, consumption_field) or 0
    setattr(batch, consumption_field, planned + (consumption_value or 0))


def find_batch_over_capacity(mo_data: Dict[str, Any], limit_kg: float) -> Optional[str]:
    """Alasan MO melebihi kapasitas fisik satu batch, atau None bila aman."""
    quantity = float(mo_data.get("quantity") or 0)
    batch = TableSmoBatch()
    for component in mo_data.get("components_consumption", []):
        _apply_component_to_batch(batch, component)
    total = sum(
        float(getattr(batch, field) or 0)
        for _, field in _EQUIPMENT_NUMBER_TO_FIELDS.values()
    )
    if max(quantity, total) > limit_kg:
        return f"qty={quantity:g} kg, total bahan silo={total:g} kg, batas={limit_kg:g} kg"
    return None


def find_mo_setup_problem(mo_data: Dict[str, Any]) -> Optional[str]:
    """Alasan data MO di Odoo belum layak diproduksi PLC, atau None bila siap."""
    mo_id = str(mo_data.get("mo_id") or "")
    if not PLC_MO_ID_PATTERN.fullmatch(mo_id):
        return "format nomor MO tidak bisa dibaca balik dari PLC (harus seperti SP/MO/00001)"

    targets = [
        component
        for component in mo_data.get("components_consumption", [])
        if _extract_silo_number(component.get("equipment"))
        and float(component.get("to_consume") or 0) > 0
    ]
    if not targets:
        return "tidak ada bahan yang terhubung ke silo/tangki (isi SCADA Equipment di baris BoM)"

    # PLC menimbang dalam kg; satuan lain (Units, bag) akan salah dibaca sebagai kg.
    for item in [mo_data, *targets]:
        uom = item.get("uom")
        if uom and str(uom).strip().lower() != "kg":
            return f"satuan {item.get('product_name')} adalah {uom}, harus kg"

    # Tanda angka sudah dikalikan dua kali, misalnya BoM x qty MO di dua tempat.
    quantity = float(mo_data.get("quantity") or 0)
    total = sum(float(component["to_consume"]) for component in targets)
    if total > quantity * MAX_MATERIAL_TO_QUANTITY_RATIO:
        return (
            f"total bahan silo {total:g} kg jauh melebihi qty MO {quantity:g} kg, "
            "kemungkinan kebutuhan bahan terhitung dua kali"
        )
    return None


def build_plc_batch_data(batch: TableSmoBatch) -> Dict[str, Any]:
    """Payload WRITE area dari satu baris mo_batch (13 silo + tetes + FML)."""
    data: Dict[str, Any] = {
        "mo_id": batch.mo_id,
        "consumption": _to_float(cast(Optional[NumericValue], batch.consumption)),
        "equipment_id_batch": batch.equipment_id_batch,
        "finished_goods": batch.finished_goods,
        "status_manufacturing": bool(batch.status_manufacturing),
        "status_operation": bool(batch.status_operation),
        "actual_weight_quantity_finished_goods": _to_float(
            cast(Optional[NumericValue], batch.actual_weight_quantity_finished_goods)
        ),
        "lq114": batch.lq114 or 114,
        "lq115": batch.lq115 or 115,
    }
    for letter in "abcdefghijklm":
        data[f"silo_{letter}"] = getattr(batch, f"silo_{letter}")
    for name_field, consumption_field in _EQUIPMENT_NUMBER_TO_FIELDS.values():
        data[name_field] = getattr(batch, name_field)
        data[consumption_field] = getattr(batch, consumption_field)
    return data


def _upsert_batch(db: Session, mo_data: Dict[str, Any], batch_no: int) -> TableSmoBatch:
    mo_id = mo_data.get("mo_id")
    equipment = mo_data.get("equipment") or {}

    batch = (
        db.query(TableSmoBatch)
        .filter(TableSmoBatch.mo_id == mo_id)
        .one_or_none()
    )

    if batch is None:
        batch = TableSmoBatch(mo_id=mo_id)
        db.add(batch)

    # Assign required fields (all non-nullable in model)
    batch.batch_no = batch_no  # type: ignore[assignment]
    batch.consumption = float(mo_data.get("quantity") or 0)  # type: ignore[assignment]
    batch.equipment_id_batch = str(equipment.get("code") or "")  # type: ignore[assignment]
    batch.finished_goods = str(mo_data.get("product_name") or "")  # type: ignore[assignment]

    for component_name_field, consumption_field in _EQUIPMENT_NUMBER_TO_FIELDS.values():
        setattr(batch, component_name_field, None)
        setattr(batch, consumption_field, None)

    for component in mo_data.get("components_consumption", []):
        _apply_component_to_batch(batch, component)

    return batch


def sync_mo_list_to_db(
    db: Session,
    mo_list: Iterable[Dict[str, Any]],
    commit: bool = True,
) -> int:
    count = 0
    for index, mo_data in enumerate(mo_list, start=1):
        _upsert_batch(db, mo_data, index)
        count += 1

    if commit:
        db.commit()
    else:
        db.flush()
    return count


def clear_mo_batch_table(db: Session) -> int:
    deleted_count = db.query(TableSmoBatch).count()
    if deleted_count == 0:
        return 0

    db.query(TableSmoBatch).delete()
    db.commit()
    return deleted_count


def is_mo_batch_empty(db: Session) -> bool:
    return db.query(TableSmoBatch).count() == 0


def write_mo_batch_queue_to_plc(
    db: Session,
    start_slot: int = 1,
    limit: Optional[int] = None,
    batches: Optional[List[TableSmoBatch]] = None,
    release: bool = True,
) -> int:
    """
    Tulis queue ke PLC dalam dua tahap: semua slot ditahan (status_read_data=1)
    selama payload ditulis, lalu dilepas sekaligus. Bila ada yang gagal, tidak
    satu pun slot sempat diambil PLC.

    release=False: pemanggil commit DB dulu, lalu memanggil release_pending_batches().
    """
    plc_service = get_plc_write_service()
    handshake = get_handshake_service()
    max_slots = plc_service.get_max_batch_slots()

    if start_slot < 1 or start_slot > max_slots:
        raise ValueError(f"start_slot must be 1-{max_slots}, got {start_slot}")

    effective_limit = limit if limit is not None else (max_slots - start_slot + 1)
    if effective_limit < 1:
        return 0

    if batches is None:
        batches = (
            db.query(TableSmoBatch)
            .order_by(TableSmoBatch.batch_no)
            .limit(effective_limit)
            .all()
        )

    target_slots = list(range(start_slot, min(start_slot + len(batches), max_slots + 1)))
    for plc_slot in target_slots:
        slot_ready = handshake.check_write_batch_status(plc_slot)
        if not slot_ready:
            raise WriteBatchQueueNotReadyError(
                f"Cannot write batch queue: PLC handshake not ready for slot {plc_slot}. "
                "Wait for PLC to read previous data first."
            )

    handshake.hold_write_slots(target_slots)
    queue = list(zip(target_slots, batches))
    for plc_slot, batch in queue:
        plc_service.write_mo_batch_to_plc(
            build_plc_batch_data(batch),
            batch_number=plc_slot,
            skip_handshake_check=True,
            hold=True,
        )

    if release:
        for plc_slot, batch in queue:
            handshake.release_write_slot(plc_slot, str(batch.mo_id))

    return len(queue)


def release_pending_batches(db: Session) -> int:
    """Lepaskan slot yang payload dan baris DB-nya sudah tersimpan. Aman diulang."""
    pending = (
        db.query(TableSmoBatch)
        .filter(TableSmoBatch.plc_released.is_(False))
        .order_by(TableSmoBatch.batch_no)
        .all()
    )
    handshake = get_handshake_service()
    for batch in pending:
        handshake.release_write_slot(int(batch.batch_no), str(batch.mo_id))  # type: ignore[arg-type]
        batch.plc_released = True  # type: ignore[assignment]
        db.commit()
    return len(pending)


def move_finished_batches_to_history(db: Session) -> int:
    finished_batches: List[TableSmoBatch] = (
        db.query(TableSmoBatch)
        .filter(TableSmoBatch.status_manufacturing.is_(True))
        .all()
    )

    if not finished_batches:
        return 0

    history_columns = [column.name for column in TableSmoHistory.__table__.columns]

    for batch in finished_batches:
        history = TableSmoHistory()
        for column_name in history_columns:
            if hasattr(batch, column_name):
                setattr(history, column_name, getattr(batch, column_name))

        # Ensure actual weight from PLC is copied to history
        history.actual_weight_quantity_finished_goods = (
            batch.actual_weight_quantity_finished_goods
        )

        db.add(history)
        db.delete(batch)

    db.commit()
    return len(finished_batches)
