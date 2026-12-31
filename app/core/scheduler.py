"""
Enhanced Background Scheduler for Multiple Tasks:
1. Auto-sync MO dari Odoo ke mo_batch table
2. Read PLC memory dan update mo_batch (periodic)
3. Process completed/failed batches untuk update ke Odoo dan move ke history
4. Monitor dan notification untuk batch failures
5. Read equipment failure data dari PLC (periodic)
6. Read and sync manual weighing data ke Odoo (periodic)
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from contextlib import asynccontextmanager
from typing import Any, AsyncGenerator, List, cast

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import desc, text, select
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import SessionLocal
from app.services.mo_batch_service import (
    WriteBatchQueueNotReadyError,
    find_batch_over_capacity,
    find_mo_setup_problem,
    release_pending_batches,
    sync_mo_list_to_db,
    write_mo_batch_queue_to_plc,
)
from app.services.odoo_auth_service import fetch_mo_list_detailed
from app.services.plc_sync_service import get_plc_sync_service
from app.services.mo_history_service import get_mo_history_service
from app.services.odoo_consumption_service import (
    build_odoo_batch_payload,
    get_consumption_service,
    get_sync_failure,
)
from app.services.plc_equipment_failure_service import get_equipment_failure_service
from app.services.plc_manual_weighing_service import get_manual_weighing_service
from app.services.equipment_failure_db_service import EquipmentFailureDbService
from app.services.equipment_failure_service import EquipmentFailureService
from app.models.system_log import SystemLog
from app.models.tablesmo_batch import TableSmoBatch
from app.models.tablesmo_history import TableSmoHistory

logger = logging.getLogger(__name__)

scheduler: AsyncIOScheduler | None = None
scheduler_runtime_override: bool = False


async def get_equipment_failure_api_service(db: "Session") -> EquipmentFailureService:
    """Get equipment failure service instance dengan database session."""
    return EquipmentFailureService(db=db)


# Trigger manual dari API dan jadwal scheduler tidak boleh berjalan bersamaan.
_task1_lock = asyncio.Lock()
_MAX_ODOO_PAGES = 10


async def _fetch_new_mos(db: Session, wanted: int) -> list[dict[str, Any]]:
    """Ambil MO dari Odoo yang belum pernah diproduksi dan muat dalam satu batch."""
    settings = get_settings()
    limit_kg = settings.expected_batch_max_kg + settings.batch_weight_warn_margin_kg
    queued = set(db.execute(select(TableSmoBatch.mo_id)).scalars())
    selected: list[dict[str, Any]] = []

    for page in range(_MAX_ODOO_PAGES):
        payload = await fetch_mo_list_detailed(limit=wanted, offset=page * wanted)
        rows = payload["result"].get("data") or []
        names = [mo.get("mo_id") for mo in rows]
        produced = set(
            db.execute(
                select(TableSmoHistory.mo_id).where(
                    TableSmoHistory.mo_id.in_(names),
                    TableSmoHistory.status == "completed",
                )
            ).scalars()
        )
        for mo in rows:
            mo_id = mo.get("mo_id")
            if not mo_id or mo_id in queued:
                continue
            if mo_id in produced:
                logger.warning(
                    "[TASK 1] MO %s sudah pernah selesai diproduksi tetapi masih "
                    "'confirmed' di Odoo. Tidak dikirim lagi ke PLC.",
                    mo_id,
                )
                continue
            problem = find_mo_setup_problem(mo)
            if problem:
                logger.error("[TASK 1] MO %s TIDAK dikirim ke PLC: %s.", mo_id, problem)
                continue
            over_capacity = find_batch_over_capacity(mo, limit_kg)
            if over_capacity:
                logger.error(
                    "[TASK 1] MO %s TIDAK dikirim ke PLC: melebihi kapasitas batch (%s). "
                    "Pecah MO di Odoo atau sesuaikan EXPECTED_BATCH_MAX_KG.",
                    mo_id,
                    over_capacity,
                )
                continue
            queued.add(mo_id)
            selected.append(mo)
            if len(selected) == wanted:
                return selected
        if len(rows) < wanted:
            break
    return selected


async def auto_sync_mo_task():
    """
    Task 1: Ambil MO dari Odoo, simpan ke mo_batch, lalu kirim ke PLC.

    MO baru diambil bila tidak ada batch yang masih dikerjakan PLC. Batch yang
    sudah selesai/gagal di PLC tetapi belum tersinkron ke Odoo tidak menahan queue.

    Urutan aman: tulis payload (slot ditahan) -> commit DB -> lepas slot ke PLC.
    Error dicatat ke log dan dilempar lagi agar trigger manual tidak melapor sukses.
    """
    settings = get_settings()

    async with _task1_lock:
        logger.info("[TASK 1] Auto-sync MO task running at: %s", datetime.now())
        db = SessionLocal()
        try:
            released = release_pending_batches(db)
            if released:
                logger.warning("[TASK 1] Released %s slot(s) left from previous cycle", released)

            in_production = db.execute(
                select(TableSmoBatch.mo_id).where(
                    TableSmoBatch.status_manufacturing.is_(False),
                    TableSmoBatch.status_operation.is_(False),
                )
            ).scalars().all()
            if in_production:
                logger.info(
                    "[TASK 1] %s batch(es) still in production. Skipping sync.",
                    len(in_production),
                )
                return

            from app.services.plc_write_service import get_plc_write_service

            wanted = min(
                settings.sync_batch_limit, get_plc_write_service().get_max_batch_slots()
            )
            mo_list = await _fetch_new_mos(db, wanted)
            if not mo_list:
                logger.info("[TASK 1] No new MO to send")
                return

            sync_mo_list_to_db(db, mo_list, commit=False)
            names = [mo["mo_id"] for mo in mo_list]
            batches = (
                db.query(TableSmoBatch)
                .filter(TableSmoBatch.mo_id.in_(names))
                .order_by(TableSmoBatch.batch_no)
                .all()
            )
            for batch in batches:
                batch.plc_released = False  # type: ignore[assignment]

            written = write_mo_batch_queue_to_plc(db, batches=batches, release=False)
            if written != len(names):
                raise RuntimeError(
                    f"Partial PLC write (staged={len(names)}, written={written})"
                )
            db.commit()
            release_pending_batches(db)
            logger.info("[TASK 1] Sent %s MO(s) to PLC: %s", written, names)

        except WriteBatchQueueNotReadyError as exc:
            db.rollback()
            logger.warning("[TASK 1] PLC write skipped this cycle: %s", exc)
        except Exception as exc:
            db.rollback()
            logger.exception("[TASK 1] ERROR in auto-sync task: %s", exc)
            raise
        finally:
            db.close()


async def plc_read_sync_task():
    """
    Task 2: Read PLC memory and update mo_batch database.
    
    Logic:
    1. Read PLC memory once per cycle
    2. Update mo_batch dengan actual consumption dan status dari PLC
    3. NO Odoo sync in this task (Task 3 will handle Odoo sync)
    
    Note: Only update database, consumption data will be synced to Odoo by Task 3
    when status_manufacturing = 1 (completed).
    """
    try:
        logger.info("\n" + "="*80)
        logger.info("[TASK 2] PLC read sync task running at: %s", datetime.now())
        logger.info("="*80)
        
        # Check: apakah ada active batches
        logger.debug("[TASK 2-DEBUG-1] Querying active batches from mo_batch...")
        db = SessionLocal()
        try:
            # Lanjutkan pelepasan slot yang tertunda tanpa menunggu siklus Task 1.
            async with _task1_lock:
                release_pending_batches(db)
            stmt = select(TableSmoBatch).where(
                TableSmoBatch.status_manufacturing.is_(False)
            )
            result = db.execute(stmt)
            active_batches = result.scalars().all()
            active_batches_count = len(active_batches)
            
            logger.debug(f"[TASK 2-DEBUG-2] Active batches count: {active_batches_count}")
            
            if active_batches_count == 0:
                logger.info("[TASK 2] No active batches to read from PLC")
                return
            
            logger.info(f"[TASK 2] Found {active_batches_count} active batch(es) in queue")
            for idx, batch in enumerate(active_batches, 1):
                logger.debug(f"[TASK 2-DEBUG-3.{idx}] Active batch: mo_id={batch.mo_id}, batch_no={batch.batch_no}, status={batch.status_manufacturing}")
            
        finally:
            db.close()
        
        # Read PLC (all READ batches) once per cycle
        logger.debug("[TASK 2-DEBUG-4] Initializing PLC sync service...")
        plc_service = get_plc_sync_service()
        
        try:
            logger.debug("[TASK 2-DEBUG-5] Calling sync_from_plc()...")
            result = await plc_service.sync_from_plc()
            
            logger.debug(f"[TASK 2-DEBUG-6] PLC sync result: {result}")
            
            if result.get("success"):
                mo_id = result.get("mo_id")
                processed_batches = int(result.get("processed_batches", 0) or 0)
                updated_batches = int(result.get("updated_batches", 0) or 0)
                guard_skipped_values = int(result.get("guard_skipped_values", 0) or 0)
                failed_batches = result.get("failed_batches", []) or []
                failed_count = len(failed_batches) if isinstance(failed_batches, list) else 0

                logger.debug(
                    "[TASK 2-DEBUG-7] PLC sync success: first_mo=%s processed=%s updated=%s failed=%s",
                    mo_id,
                    processed_batches,
                    updated_batches,
                    failed_count,
                )

                if guard_skipped_values > 0:
                    logger.warning(
                        "[TASK 2] Guard skipped %s implausible PLC value(s) this cycle.",
                        guard_skipped_values,
                    )

                if updated_batches > 0:
                    logger.info(
                        "[TASK 2] Updated %s batch(es) from PLC (processed=%s, failed=%s)",
                        updated_batches,
                        processed_batches,
                        failed_count,
                    )
                else:
                    logger.info(
                        "[TASK 2] No DB changes from PLC (processed=%s, failed=%s)",
                        processed_batches,
                        failed_count,
                    )

                if failed_count > 0:
                    logger.warning(
                        "[TASK 2] %s batch(es) failed during PLC sync. See debug log for details.",
                        failed_count,
                    )
                    logger.debug("[TASK 2-DEBUG-8] Failed batch details: %s", failed_batches)
            else:
                error = result.get("error", "Unknown error")
                logger.warning(f"[TASK 2] PLC sync failed: {error}")
                logger.debug(f"[TASK 2-DEBUG-9] Error details: {result}")
                
        except Exception as e:
            logger.error(f"[TASK 2] Error reading from PLC: {e}", exc_info=True)
            logger.error(f"[TASK 2-ERROR] Exception type: {type(e).__name__}")
            
    except Exception as exc:
        logger.exception("[TASK 2] ERROR in PLC read sync task: %s", str(exc))
        logger.error(f"[TASK 2-ERROR] Exception type: {type(exc).__name__}")


async def process_completed_batches_task():
    """
    Task 3: Process completed batches for Odoo sync and archival.
    
    FILTER CONDITION: status_manufacturing=1 AND update_odoo=False
    (Only processes batches completed by PLC and not yet synced to Odoo)
    
    Flow per batch:
    1. Sync consumption data to Odoo via process_batch_consumption()
    2. If Odoo sync succeeds:
       - Set update_odoo=True (mark as synced)
       - Move to mo_histories (archive)
       - Delete from mo_batch (remove from queue)
    3. If Odoo sync fails:
       - Log error and keep batch in queue
       - update_odoo remains False
       - Will retry in next Task 3 cycle
    
    Safety: Batch only deleted from mo_batch if Odoo sync succeeds (prevents duplicate syncs)
    """
    try:
        logger.info("\n" + "="*80)
        logger.info("[TASK 3] Process completed batches task running at: %s", datetime.now())
        logger.info("="*80)
        
        db = SessionLocal()
        try:
            # Pre-flight visibility: summarize mo_batch state
            logger.debug("[TASK 3-DEBUG-0] Snapshot mo_batch status counts...")
            try:
                total_count = db.execute(text("SELECT COUNT(*) FROM mo_batch")).scalar() or 0
                active_count = db.execute(
                    text("SELECT COUNT(*) FROM mo_batch WHERE status_manufacturing = false")
                ).scalar() or 0
                completed_count = db.execute(
                    text("SELECT COUNT(*) FROM mo_batch WHERE status_manufacturing = true")
                ).scalar() or 0
                pending_sync_count = db.execute(
                    text(
                        "SELECT COUNT(*) FROM mo_batch "
                        "WHERE status_manufacturing = true AND update_odoo = false"
                    )
                ).scalar() or 0
                synced_count = db.execute(
                    text("SELECT COUNT(*) FROM mo_batch WHERE update_odoo = true")
                ).scalar() or 0

                logger.info(
                    "[TASK 3] mo_batch snapshot: total=%s active=%s completed=%s "
                    "pending_sync=%s update_odoo_true=%s",
                    total_count,
                    active_count,
                    completed_count,
                    pending_sync_count,
                    synced_count,
                )

                sample_rows = db.execute(
                    text(
                        "SELECT mo_id, batch_no, status_manufacturing, update_odoo, last_read_from_plc "
                        "FROM mo_batch ORDER BY last_read_from_plc DESC NULLS LAST LIMIT 5"
                    )
                ).fetchall()
                if sample_rows:
                    logger.debug("[TASK 3-DEBUG-0b] Sample latest batches (mo_id, batch_no, status_mfg, update_odoo, last_read): %s", sample_rows)

                # Per-batch skip reasons (sampled)
                not_completed = db.execute(
                    text(
                        "SELECT mo_id, batch_no, status_manufacturing, update_odoo, last_read_from_plc "
                        "FROM mo_batch WHERE status_manufacturing = false "
                        "ORDER BY last_read_from_plc DESC NULLS LAST LIMIT 5"
                    )
                ).fetchall()
                for row in not_completed or []:
                    logger.info(
                        "[TASK 3] Skip (not completed): mo_id=%s batch_no=%s status_mfg=%s update_odoo=%s last_read=%s",
                        row[0], row[1], row[2], row[3], row[4]
                    )

                already_synced = db.execute(
                    text(
                        "SELECT mo_id, batch_no, status_manufacturing, update_odoo, last_read_from_plc "
                        "FROM mo_batch WHERE status_manufacturing = true AND update_odoo = true "
                        "ORDER BY last_read_from_plc DESC NULLS LAST LIMIT 5"
                    )
                ).fetchall()
                for row in already_synced or []:
                    logger.info(
                        "[TASK 3] Skip (already synced): mo_id=%s batch_no=%s status_mfg=%s update_odoo=%s last_read=%s",
                        row[0], row[1], row[2], row[3], row[4]
                    )
            except Exception as snap_err:
                logger.warning("[TASK 3] Failed to capture mo_batch snapshot: %s", snap_err)

            # Batch gagal: coba lagi pembatalan di Odoo yang belum berhasil.
            failed_batches = db.execute(
                select(TableSmoBatch).where(
                    TableSmoBatch.status_operation.is_(True),
                    TableSmoBatch.status_manufacturing.is_(False),
                )
            ).scalars().all()
            for batch in failed_batches:
                await get_plc_sync_service().cancel_failed_batch(db, batch)

            held = db.execute(
                select(TableSmoBatch).where(TableSmoBatch.hold_reason.is_not(None))
            ).scalars().all()
            for batch in held:
                logger.error(
                    "[TASK 3] Batch #%s (MO: %s) DITAHAN, perlu diperiksa operator: %s",
                    batch.batch_no,
                    batch.mo_id,
                    batch.hold_reason,
                )

            # Get ONLY completed batches that haven't been synced to Odoo yet
            # Condition: status_manufacturing = 1 AND update_odoo = False
            logger.debug("[TASK 3-DEBUG-1] Querying completed batches pending Odoo sync...")
            logger.debug("[TASK 3-DEBUG-2] Filter: status_manufacturing=1 AND update_odoo=False")
            
            from sqlalchemy import and_
            stmt = select(TableSmoBatch).where(
                and_(
                    TableSmoBatch.status_manufacturing.is_(True),
                    TableSmoBatch.update_odoo.is_(False),
                    TableSmoBatch.hold_reason.is_(None),
                )
            )
            completed_batches = db.execute(stmt).scalars().all()
            
            logger.debug(f"[TASK 3-DEBUG-3] Query result count: {len(completed_batches)}")
            
            if not completed_batches:
                logger.info("[TASK 3] No completed batches pending Odoo sync")
                return
            
            logger.info(f"[TASK 3] Found {len(completed_batches)} completed batch(es) waiting for Odoo sync")
            for idx, batch in enumerate(completed_batches, 1):
                logger.debug(f"[TASK 3-DEBUG-4.{idx}] Batch: mo_id={batch.mo_id}, batch_no={batch.batch_no}, status={batch.status_manufacturing}, update_odoo={batch.update_odoo}")
            
            consumption_service = get_consumption_service(db)
            history_service = get_mo_history_service(db)
            processed_count = 0
            failed_count = 0
            
            for batch in completed_batches:
                try:
                    mo_id = str(batch.mo_id)
                    batch_no = batch.batch_no
                    
                    logger.info(f"[TASK 3] Processing batch #{batch_no} (MO: {mo_id})...")
                    logger.debug(f"[TASK 3-DEBUG-5] Batch details: batch_no={batch_no}, mo_id={mo_id}, status={batch.status_manufacturing}, update_odoo={batch.update_odoo}")
                    
                    batch_data = build_odoo_batch_payload(batch)
                    logger.debug(f"[TASK 3-DEBUG-10] Complete batch payload: {batch_data}")
                    
                    # Send to Odoo
                    equipment_id = str(batch.equipment_id_batch or "PLC01")
                    logger.info(f"[TASK 3] ? Sending Odoo sync request for batch #{batch_no} (MO: {mo_id}, Equipment: {equipment_id})...")
                    logger.debug(f"[TASK 3-DEBUG-11] Calling consumption_service.process_batch_consumption()")
                    logger.debug(f"[TASK 3-DEBUG-12] Parameters: mo_id={mo_id}, equipment_id={equipment_id}")
                    logger.debug(
                        f"[TASK 3-DEBUG-12b] status_mfg={batch.status_manufacturing}, "
                        f"actual_weight={batch.actual_weight_quantity_finished_goods}"
                    )
                    logger.debug(
                        f"[TASK 3-DEBUG-12c] actual_consumption nonzero count="
                        f"{sum(1 for k in batch_data if k.startswith('consumption_silo_'))}"
                    )
                    
                    result = await consumption_service.process_batch_consumption(
                        mo_id=mo_id,
                        equipment_id=equipment_id,
                        batch_data=batch_data
                    )
                    
                    logger.debug(f"[TASK 3-DEBUG-13] Odoo response: {result}")
                    
                    # Partial success counts as failure to avoid false archive
                    sync_failure = get_sync_failure(result)
                    if sync_failure is None:
                        logger.info(f"[TASK 3] ? Odoo sync SUCCESS for batch #{batch_no} (MO: {mo_id})")
                        logger.debug(f"[TASK 3-DEBUG-14] Odoo response message: {result.get('message', 'N/A')}")
                        
                        # Archive + delete in one transaction, and mark update_odoo=True atomically
                        logger.debug(f"[TASK 3-DEBUG-15] Archiving batch #{batch_no} to mo_histories...")
                        if history_service.archive_batch(batch, status="completed", mark_synced=True):
                            processed_count += 1
                            logger.info(
                                f"[TASK 3] ??? COMPLETE: Batch #{batch_no} "
                                f"(MO: {mo_id}) synced & archived"
                            )
                            logger.debug(f"[TASK 3-DEBUG-16] Batch archived and removed from mo_batch")
                        else:
                            logger.error(f"[TASK 3] ? Failed to archive batch #{batch_no}")
                            logger.debug(f"[TASK 3-DEBUG-ERROR-1] archive_batch() returned False")
                            failed_count += 1
                    
                    else:
                        # Odoo sync failed - keep batch in queue, will retry next cycle
                        error_msg = sync_failure
                        logger.warning(
                            f"[TASK 3] ? Odoo sync FAILED for batch #{batch_no} (MO: {mo_id}): {error_msg}"
                        )
                        logger.debug(f"[TASK 3-DEBUG-ERROR-3] Odoo sync failure details: {result}")
                        logger.debug(
                            f"[TASK 3-DEBUG-ERROR-4] Batch will remain in queue with update_odoo=False for retry"
                        )
                        failed_count += 1
                
                except Exception as e:
                    logger.error(
                        f"[TASK 3] ? Exception processing batch #{batch.batch_no}: {str(e)}",
                        exc_info=True
                    )
                    logger.error(f"[TASK 3-ERROR] Exception type: {type(e).__name__}")
                    logger.debug(f"[TASK 3-DEBUG-ERROR-5] Full traceback above")
                    failed_count += 1
                    continue
            
            # Summary log
            total = len(completed_batches)
            logger.info(
                f"[TASK 3] Cycle complete: ? {processed_count} archived, ? {failed_count} failed, "
                f"total {total} batches"
            )
            
        finally:
            db.close()
            
    except Exception as exc:
        logger.exception("[TASK 3] Error in process completed batches task: %s", str(exc))


async def monitor_batch_health_task():
    """
    Task 4: Monitor batch health dan detect anomalies.
    Logic:
    1. Check for batches stuck in processing (long time without updates)
    2. Check for batches with unusual consumption patterns
    3. Log warnings for attention
    """
    try:
        logger.info("[TASK 4] Batch health monitoring task running...")
        settings = get_settings()
        now_utc = datetime.now(timezone.utc)
        stuck_threshold = timedelta(minutes=settings.batch_stuck_threshold_minutes)

        db = SessionLocal()
        try:
            # Get all active batches
            stmt = select(TableSmoBatch).where(
                TableSmoBatch.status_manufacturing.is_(False)
            )
            result = db.execute(stmt)
            active_batches = result.scalars().all()
            
            if not active_batches:
                logger.info("[TASK 4] No active batches to monitor")
                return

            stuck_batches = 0
            warning_batches = 0
            healthy_batches = 0

            for batch in active_batches:
                batch_no = batch.batch_no
                mo_id = batch.mo_id
                status_operation_raw = batch.status_operation
                status_operation = status_operation_raw is True

                if status_operation:
                    warning_batches += 1
                    logger.warning(
                        "[TASK 4] Batch warning: status_operation=1 while still active "
                        "(batch_no=%s, mo_id=%s)",
                        batch_no,
                        mo_id,
                    )

                last_read_raw = batch.last_read_from_plc
                if not isinstance(last_read_raw, datetime):
                    warning_batches += 1
                    logger.warning(
                        "[TASK 4] Batch has no PLC read timestamp yet "
                        "(batch_no=%s, mo_id=%s)",
                        batch_no,
                        mo_id,
                    )
                    continue

                last_read = cast(datetime, last_read_raw)

                if getattr(last_read, "tzinfo", None) is None:
                    last_read = last_read.replace(tzinfo=timezone.utc)

                age = now_utc - last_read
                if age > stuck_threshold:
                    stuck_batches += 1
                    logger.warning(
                        "[TASK 4] Batch appears stuck (age=%s > threshold=%s) "
                        "(batch_no=%s, mo_id=%s, last_read=%s)",
                        age,
                        stuck_threshold,
                        batch_no,
                        mo_id,
                        last_read.isoformat(),
                    )
                else:
                    healthy_batches += 1

            logger.info(
                "[TASK 4] Health summary: total=%s healthy=%s stuck=%s warnings=%s threshold=%s",
                len(active_batches),
                healthy_batches,
                stuck_batches,
                warning_batches,
                stuck_threshold,
            )
            
        finally:
            db.close()
            
    except Exception as exc:
        logger.exception("[TASK 4] Error in batch health monitoring task: %s", str(exc))


async def equipment_failure_monitoring_task():
    """
    Task 7: Monitor dan read equipment failure data dari PLC secara periodik.
    Logic:
    1. Read equipment failure reference data dari PLC menggunakan EQUIPMENT_FAILURE_REFERENCE.json
    2. Simpan ke local database dengan change detection (save_if_changed)
    3. Sync data ke Odoo API via equipment_failure_service.create_failure_report()
    4. Log semua tahap pipeline untuk debugging
    
    Debug Flow:
    [TASK 7] START
    [TASK 7] Step 1: Read from PLC
      - Equipment: {equipment_code}
      - Failure: {failure_info}
      - Timestamp: {failure_timestamp}
    [TASK 7] Step 2: Local DB Save
      - Status: {"saved": true/false}
      - Record ID: {id}
    [TASK 7] Step 3: Odoo API Sync
      - Auth: Authenticating...
      - Request: POST /api/scada/failure-report
      - Response: {status}
    [TASK 7] END
    """
    try:
        logger.info("[TASK 7] ========== START Equipment Failure Monitoring Task ==========")
        
        try:
            # STEP 1: READ FROM PLC
            logger.info("[TASK 7] Step 1: Reading equipment failure from PLC...")
            failure_service = get_equipment_failure_service()
            failure_data = await failure_service.read_equipment_failure_data()
            
            if failure_data:
                equipment_code = failure_data.get("equipment_code")
                failure_info = failure_data.get("failure_info")
                failure_timestamp = failure_data.get("failure_timestamp")
                
                logger.warning(
                    f"[TASK 7] ? Equipment Failure Detected from PLC:\n"
                    f"  Equipment Code: {equipment_code} (type: {type(equipment_code).__name__})\n"
                    f"  Failure Type: {failure_info} (type: {type(failure_info).__name__})\n"
                    f"  Timestamp: {failure_timestamp} (type: {type(failure_timestamp).__name__})"
                )

                failure_date = None
                if isinstance(failure_timestamp, str) and failure_timestamp.strip():
                    try:
                        failure_date = datetime.strptime(
                            failure_timestamp,
                            "%Y-%m-%d %H:%M:%S",
                        )
                        logger.info(f"[TASK 7] ? Parsed failure_date: {failure_date}")
                    except ValueError as e:
                        logger.warning(
                            f"[TASK 7] ? Invalid timestamp format: {failure_timestamp} - {e}"
                        )

                if equipment_code and failure_info and failure_date:
                    db = SessionLocal()
                    try:
                        # STEP 2: SAVE TO LOCAL DATABASE
                        logger.info("[TASK 7] Step 2: Saving to local database with change detection...")
                        db_service = EquipmentFailureDbService(db)
                        save_result = db_service.save_if_changed(
                            equipment_code=str(equipment_code),
                            description=str(failure_info),
                            failure_date=failure_date,
                            source="plc",
                        )
                        
                        if save_result.get("saved"):
                            logger.info(
                                f"[TASK 7] ? Equipment failure saved to DB\n"
                                f"  Record ID: {save_result.get('record_id')}\n"
                                f"  Equipment: {equipment_code}\n"
                                f"  Description: {failure_info}"
                            )
                            
                            # STEP 3: SYNC TO ODOO API
                            logger.info("[TASK 7] Step 3: Syncing to Odoo via API...")
                            try:
                                failure_api_service = await get_equipment_failure_api_service(db)
                                
                                # Format datetime untuk Odoo
                                failure_date_str = failure_date.strftime("%Y-%m-%d %H:%M:%S")
                                
                                logger.info(
                                    f"[TASK 7] Calling Odoo API create_failure_report:\n"
                                    f"  URL: {get_settings().odoo_base_url}/api/scada/equipment-failure\n"
                                    f"  Equipment: {equipment_code}\n"
                                    f"  Description: {failure_info}\n"
                                    f"  Date: {failure_date_str}"
                                )
                                
                                odoo_result = await failure_api_service.create_failure_report(
                                    equipment_code=equipment_code,
                                    description=failure_info,
                                    date=failure_date_str,
                                )
                                
                                if odoo_result.get("success"):
                                    logger.info(
                                        f"[TASK 7] ? Odoo sync successful\n"
                                        f"  Status: {odoo_result.get('status')}\n"
                                        f"  Message: {odoo_result.get('message')}\n"
                                        f"  Data: {odoo_result.get('data')}"
                                    )
                                else:
                                    logger.error(
                                        f"[TASK 7] ? Odoo sync failed\n"
                                        f"  Status: {odoo_result.get('status')}\n"
                                        f"  Message: {odoo_result.get('message')}"
                                    )
                            except Exception as odoo_error:
                                logger.error(
                                    f"[TASK 7] ? Exception during Odoo sync: {odoo_error}",
                                    exc_info=True
                                )
                        else:
                            logger.debug(
                                f"[TASK 7] ? Skipped DB save (duplicate detection)\n"
                                f"  Reason: {save_result.get('reason')}\n"
                                f"  Equipment: {equipment_code}"
                            )
                    finally:
                        db.close()
                else:
                    logger.debug(
                        f"[TASK 7] ? Missing data for DB save:\n"
                        f"  equipment_code={equipment_code}\n"
                        f"  failure_info={failure_info}\n"
                        f"  failure_date={failure_date}"
                    )
                
            else:
                logger.debug("[TASK 7] No equipment failure detected or read failed")
                
        except Exception as e:
            logger.error(f"[TASK 7] Error reading equipment failure from PLC: {e}", exc_info=True)
        
        logger.info("[TASK 7] ========== END Equipment Failure Monitoring Task ==========\n")
            
    except Exception as exc:
        logger.exception("[TASK 7] Error in equipment failure monitoring task: %s", str(exc))


async def system_log_cleanup_task():
    """
    Task 6: Cleanup old logs from system_log table.

    Rules:
    - Delete logs older than LOG_RETENTION_DAYS
    - Keep latest LOG_CLEANUP_KEEP_LAST rows as safety
    """
    settings = get_settings()
    retention_days = settings.log_retention_days
    keep_last = settings.log_cleanup_keep_last

    if retention_days < 1:
        logger.warning(
            "[TASK 6] Skip cleanup: LOG_RETENTION_DAYS must be >= 1, got %s",
            retention_days,
        )
        return

    cutoff = datetime.now(timezone.utc) - timedelta(days=retention_days)

    db = SessionLocal()
    try:
        query = db.query(SystemLog).filter(SystemLog.timestamp < cutoff)
        if keep_last > 0:
            keep_subquery = (
                select(SystemLog.id)
                .order_by(desc(SystemLog.timestamp))
                .limit(keep_last)
            )
            query = query.filter(~SystemLog.id.in_(keep_subquery))

        deleted = query.delete(synchronize_session=False)
        db.commit()
        logger.info(
            "[TASK 6] Log cleanup completed. deleted=%s cutoff=%s keep_last=%s",
            deleted,
            cutoff.isoformat(),
            keep_last,
        )
    except Exception as exc:
        db.rollback()
        logger.exception("[TASK 6] Error in log cleanup task: %s", str(exc))
    finally:
        db.close()


async def manual_weighing_sync_task():
    """
    Task 5: Read manual weighing data dari PLC dan sync ke Odoo.

    Flow:
    1. Read manual weighing reference area dari PLC
    2. Validate payload (MO, product, quantity)
    3. Sync ke endpoint Odoo /api/scada/material-consumption
    4. Mark handshake sebagai sudah terbaca setelah sync sukses
    """
    try:
        logger.info("[TASK 5] ===== START Manual Weighing Sync Task =====")
        service = get_manual_weighing_service()
        ok = service.read_and_sync()
        if ok:
            logger.info("[TASK 5] Manual weighing cycle completed")
        else:
            logger.warning("[TASK 5] Manual weighing cycle failed (will retry next interval)")
        logger.info("[TASK 5] ===== END Manual Weighing Sync Task =====")
    except Exception as exc:
        logger.exception("[TASK 5] Error in manual weighing sync task: %s", str(exc))


def _create_scheduler_instance() -> AsyncIOScheduler:
    return AsyncIOScheduler(
        job_defaults={
            'coalesce': True,
            'max_instances': 1,
            'misfire_grace_time': 30,
        }
    )


def _get_scheduler_task_configs() -> list[dict[str, Any]]:
    return [
        {
            "id": "auto_sync_mo",
            "label": "Task 1",
            "description": "Auto-sync MO dari Odoo ke mo_batch dan PLC WRITE area",
            "enabled_attr": "enable_task_1_auto_sync",
            "interval_attr": "sync_interval_minutes",
            "func": auto_sync_mo_task,
        },
        {
            "id": "plc_read_sync",
            "label": "Task 2",
            "description": "PLC read sync ke mo_batch",
            "enabled_attr": "enable_task_2_plc_read",
            "interval_attr": "plc_read_interval_minutes",
            "func": plc_read_sync_task,
        },
        {
            "id": "process_completed_batches",
            "label": "Task 3",
            "description": "Process completed batches ke Odoo dan history",
            "enabled_attr": "enable_task_3_process_completed",
            "interval_attr": "process_completed_interval_minutes",
            "func": process_completed_batches_task,
        },
        {
            "id": "monitor_batch_health",
            "label": "Task 4",
            "description": "Health monitoring scheduler",
            "enabled_attr": "enable_task_4_health_monitor",
            "interval_attr": "health_monitor_interval_minutes",
            "func": monitor_batch_health_task,
        },
        {
            "id": "manual_weighing_sync",
            "label": "Task 5",
            "description": "Manual weighing sync scheduler",
            "enabled_attr": "enable_task_5_manual_weighing",
            "interval_attr": "manual_weighing_interval_minutes",
            "func": manual_weighing_sync_task,
        },
        {
            "id": "system_log_cleanup",
            "label": "Task 6",
            "description": "System log cleanup scheduler",
            "enabled_attr": "enable_task_6_log_cleanup",
            "interval_attr": "log_cleanup_interval_minutes",
            "func": system_log_cleanup_task,
        },
        {
            "id": "equipment_failure_monitor",
            "label": "Task 7",
            "description": "Equipment failure monitoring scheduler",
            "enabled_attr": "enable_task_7_equipment_failure",
            "interval_attr": "equipment_failure_interval_minutes",
            "func": equipment_failure_monitoring_task,
        },
    ]


def _add_scheduler_jobs(current_scheduler: AsyncIOScheduler) -> int:
    settings = get_settings()
    task_count = 0

    for task in _get_scheduler_task_configs():
        enabled = bool(getattr(settings, task["enabled_attr"]))
        interval_minutes = int(getattr(settings, task["interval_attr"]))

        if enabled:
            current_scheduler.add_job(
                task["func"],
                trigger="interval",
                minutes=interval_minutes,
                id=task["id"],
                replace_existing=True,
            )
            logger.info(
                "? %s: %s added (interval: %s minutes)",
                task["label"],
                task["description"],
                interval_minutes,
            )
            task_count += 1
        else:
            logger.warning(
                "? %s: %s DISABLED (%s=false)",
                task["label"],
                task["description"],
                task["enabled_attr"].upper(),
            )

    return task_count


def get_scheduler_status() -> dict[str, Any]:
    settings = get_settings()
    is_running = bool(scheduler and scheduler.running)
    jobs_by_id = {
        job.id: job
        for job in (scheduler.get_jobs() if scheduler and scheduler.running else [])
    }

    tasks: list[dict[str, Any]] = []
    for task in _get_scheduler_task_configs():
        job = jobs_by_id.get(task["id"])
        interval_minutes = int(getattr(settings, task["interval_attr"]))

        tasks.append(
            {
                "id": task["id"],
                "label": task["label"],
                "description": task["description"],
                "configured_enabled": bool(getattr(settings, task["enabled_attr"])),
                "is_scheduled": job is not None,
                "interval_minutes": interval_minutes,
                "next_run_at": (
                    job.next_run_time.isoformat()
                    if job is not None and job.next_run_time is not None
                    else None
                ),
            }
        )

    return {
        "is_running": is_running,
        "runtime_override": scheduler_runtime_override,
        "enabled_from_env": settings.enable_auto_sync,
        "job_count": len(jobs_by_id),
        "tasks": tasks,
    }


def set_scheduler_enabled(enabled: bool) -> dict[str, Any]:
    if enabled:
        started = start_scheduler(force=True)
        status = get_scheduler_status()
        status["action"] = "started" if started else "already-running"
        return status

    stopped = stop_scheduler()
    status = get_scheduler_status()
    status["action"] = "stopped" if stopped else "already-stopped"
    return status


def start_scheduler(force: bool = False) -> bool:
    """Start enhanced background scheduler dengan multiple tasks."""
    global scheduler
    global scheduler_runtime_override
    
    settings = get_settings()

    if scheduler and scheduler.running:
        logger.info("Enhanced scheduler already running")
        if force and not settings.enable_auto_sync:
            scheduler_runtime_override = True
        return False
    
    if not settings.enable_auto_sync and not force:
        logger.info("Scheduler is DISABLED in .env (ENABLE_AUTO_SYNC=false)")
        return False
    
    scheduler = _create_scheduler_instance()
    task_count = _add_scheduler_jobs(scheduler)
    scheduler_runtime_override = force and not settings.enable_auto_sync
    
    scheduler.start()
    
    logger.info(
        f"??? Enhanced Scheduler STARTED with {task_count}/7 tasks enabled ???\n"
        f"  - Task 1: Auto-sync MO ({settings.sync_interval_minutes} min) - {'?' if settings.enable_task_1_auto_sync else '?'}\n"
        f"  - Task 2: PLC read sync ({settings.plc_read_interval_minutes} min) - {'?' if settings.enable_task_2_plc_read else '?'}\n"
        f"  - Task 3: Process completed ({settings.process_completed_interval_minutes} min) - {'?' if settings.enable_task_3_process_completed else '?'}\n"
        f"  - Task 4: Health monitoring ({settings.health_monitor_interval_minutes} min) - {'?' if settings.enable_task_4_health_monitor else '?'}\n"
        f"  - Task 5: Manual weighing ({settings.manual_weighing_interval_minutes} min) - {'?' if settings.enable_task_5_manual_weighing else '?'}\n"
        f"  - Task 6: Log cleanup ({settings.log_cleanup_interval_minutes} min) - {'?' if settings.enable_task_6_log_cleanup else '?'}\n"
        f"  - Task 7: Equipment failure ({settings.equipment_failure_interval_minutes} min) - {'?' if settings.enable_task_7_equipment_failure else '?'}"
    )
    return True


def stop_scheduler() -> bool:
    """Stop enhanced background scheduler."""
    global scheduler
    global scheduler_runtime_override
    
    if scheduler and scheduler.running:
        scheduler.shutdown()
        scheduler = None
        scheduler_runtime_override = False
        logger.info("? Enhanced scheduler stopped (all tasks terminated)")
        return True

    scheduler_runtime_override = False
    return False


@asynccontextmanager
async def scheduler_lifespan() -> AsyncGenerator[None, None]:
    """
    Context manager untuk FastAPI lifespan.
    Digunakan untuk start/stop scheduler saat app startup/shutdown.
    """
    start_scheduler()
    yield
    stop_scheduler()
