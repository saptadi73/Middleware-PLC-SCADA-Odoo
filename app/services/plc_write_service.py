"""
PLC Write Service
Menggunakan MASTER_BATCH_REFERENCE.json sebagai mapping memory PLC.
Includes handshake logic to prevent overwriting unread data.
"""
import json
import logging
import math
import os
import re
import socket
import struct
import time
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional

from app.core.config import get_settings
from app.services.fins_client import FinsUdpClient
from app.services.fins_frames import build_memory_write_frame, parse_memory_write_response
from app.services.plc_handshake_service import get_handshake_service

logger = logging.getLogger(__name__)


PLC_NAME_MAX_LENGTH = 16
_PRODUCT_NAMES_FILE = Path(__file__).resolve().parent.parent / "reference" / "PLC_PRODUCT_NAMES.json"


@lru_cache
def _load_plc_product_names() -> Dict[str, str]:
    return json.loads(_PRODUCT_NAMES_FILE.read_text(encoding="utf-8"))


def to_plc_product_name(name: str) -> str:
    """
    Nama produk untuk PLC (maksimal 16 huruf), tanpa internal reference Odoo.

    "[SPR/STOR/FG/KONS/4.3.2] JAB FEED PLUS 50 KG" -> "JF PLUS 50 KG"
    Nama singkat diatur di app/reference/PLC_PRODUCT_NAMES.json.
    """
    clean = " ".join(re.sub(r"^\s*\[[^\]]*\]", "", name).split())
    short = _load_plc_product_names().get(clean.upper(), clean)
    if len(short) > PLC_NAME_MAX_LENGTH:
        logger.warning(
            "Nama produk '%s' lebih dari %s huruf dan terpotong di PLC. "
            "Tambahkan nama singkat di PLC_PRODUCT_NAMES.json.",
            clean,
            PLC_NAME_MAX_LENGTH,
        )
    return short[:PLC_NAME_MAX_LENGTH]


class PLCWriteService:
    """Service untuk write data ke PLC menggunakan FINS protocol."""

    DEFAULT_MAX_BATCH_SLOTS = 10
    
    def __init__(self):
        self.settings = get_settings()
        self.mapping: Dict[str, List[Dict[str, Any]]] = {}
        self._load_reference()
    
    def _load_reference(self):
        """Load MASTER_BATCH_REFERENCE.json sebagai mapping reference."""
        reference_path = Path(__file__).parent.parent / "reference" / "MASTER_BATCH_REFERENCE.json"
        
        if not reference_path.exists():
            logger.warning(f"MASTER_BATCH_REFERENCE.json not found at {reference_path}")
            return
        
        with open(reference_path, "r", encoding="utf-8") as f:
            self.mapping = json.load(f)
        
        logger.info(f"Loaded PLC memory mapping: {len(self.mapping)} batches")

    def get_max_batch_slots(self) -> int:
        """Return highest WRITE batch slot available in MASTER_BATCH_REFERENCE."""
        batch_numbers: list[int] = []
        for key in self.mapping:
            match = re.match(r"(?:WRITE_)?BATCH(\d+)$", str(key).strip().upper())
            if match:
                batch_numbers.append(int(match.group(1)))

        if batch_numbers:
            return max(batch_numbers)

        return self.DEFAULT_MAX_BATCH_SLOTS

    def _resolve_batch_name(self, batch_name: str) -> str:
        """Resolve mapping key for batch name (supports BATCHxx and WRITE_BATCHxx)."""
        normalized = str(batch_name).strip().upper()

        candidates = [normalized]
        if normalized.startswith("WRITE_"):
            candidates.append(normalized.replace("WRITE_", "", 1))
        else:
            candidates.append(f"WRITE_{normalized}")

        for candidate in candidates:
            if candidate in self.mapping:
                return candidate

        raise ValueError(
            f"Batch {batch_name} not found in MASTER_BATCH_REFERENCE mapping"
        )
    
    def _parse_dm_address(self, dm_str: str) -> tuple[int, int]:
        """
        Parse DM address string menjadi (start_address, word_count).
        
        Examples:
            "D7000" -> (7000, 1)
            "D7001-7008" -> (7001, 8)
        """
        dm_str = dm_str.strip().upper()
        
        # Single address: D7000
        if "-" not in dm_str:
            match = re.match(r"D(\d+)", dm_str)
            if not match:
                raise ValueError(f"Invalid DM address format: {dm_str}")
            address = int(match.group(1))
            return (address, 1)
        
        # Range address: D7001-7008
        match = re.match(r"D(\d+)-(\d+)", dm_str)
        if not match:
            raise ValueError(f"Invalid DM range format: {dm_str}")
        
        start = int(match.group(1))
        end = int(match.group(2))
        count = end - start + 1
        
        if count <= 0:
            raise ValueError(f"Invalid DM range: {dm_str} (count={count})")
        
        return (start, count)

    def _normalize_silo_number(self, raw_number: int) -> int:
        if raw_number < 100:
            return 100 + raw_number
        return raw_number

    def _coalesce_default(self, value: Any, default: Any) -> Any:
        """Return default when source value is None or empty string."""
        if value is None:
            return default
        if isinstance(value, str) and value.strip() == "":
            return default
        return value

    def _build_silo_field_maps(self, batch_name: str) -> tuple[Dict[int, str], Dict[int, str]]:
        resolved_batch_name = self._resolve_batch_name(batch_name)
        id_fields: Dict[int, str] = {}
        consumption_fields: Dict[int, str] = {}

        for item in self.mapping.get(resolved_batch_name, []):
            info = str(item.get("Informasi") or "")
            info_upper = info.upper()
            if "SILO" not in info_upper and "LQ" not in info_upper:
                continue

            match = re.search(r"(?:SILO|LQ)(?:\s+ID)?\s+(\d+)", info_upper)
            if not match:
                continue

            raw_number = int(match.group(1))
            silo_number = self._normalize_silo_number(raw_number)

            if "CONSUMPTION" in info_upper:
                consumption_fields[silo_number] = info
            else:
                id_fields[silo_number] = info

        return id_fields, consumption_fields

    def _extract_batch_number(self, batch_name: str) -> int:
        resolved_batch_name = self._resolve_batch_name(batch_name)
        match = re.search(r"BATCH(\d+)$", resolved_batch_name)
        if not match:
            raise ValueError(f"Cannot extract batch number from {resolved_batch_name}")
        return int(match.group(1))

    def _get_batch_word_span(self, batch_name: str) -> tuple[int, int]:
        """Return contiguous PLC word span covering one WRITE batch slot."""
        resolved_batch_name = self._resolve_batch_name(batch_name)
        min_address: int | None = None
        max_address: int | None = None

        for item in self.mapping.get(resolved_batch_name, []):
            dm_str = str(item.get("DM") or "").strip()
            if not dm_str:
                continue

            start, word_count = self._parse_dm_address(dm_str)
            end = start + word_count - 1

            if min_address is None or start < min_address:
                min_address = start
            if max_address is None or end > max_address:
                max_address = end

        if min_address is None or max_address is None:
            raise ValueError(f"Batch span not found in mapping for {resolved_batch_name}")

        return min_address, (max_address - min_address + 1)
    
    def _convert_to_words(self, value: Any, data_type: str, length: Optional[float] = None, scale: Optional[float] = None, word_count: Optional[int] = None) -> List[int]:
        """
        Convert Python value ke list of 16-bit words untuk PLC.
        
        Args:
            value: Data yang akan di-convert
            data_type: "INT", "REAL", "ASCII", atau "BOOLEAN"
            length: Length dari data (untuk ASCII)
            scale: Scale factor (untuk REAL, tidak dipakai untuk INT)
            word_count: Expected number of words (for multi-word values)
        
        Returns:
            List of 16-bit integer values
        
        Supported Data Types:
            - BOOLEAN: Convert to 0 or 1 (1 word)
            - INT: Convert to signed 16-bit integer (1 word) or 32-bit (2 words) based on word_count
            - REAL: Convert with scale factor to signed integer (1 or 2 words based on word_count)
            - ASCII: Convert string to words (2 chars per word)
        """
        data_type = data_type.upper()
        
        if data_type == "BOOLEAN":
            # Boolean -> 0 atau 1 dalam 1 word
            return [1 if value else 0]
        
        elif data_type == "INT":
            # INT -> signed integer tanpa scale factor
            # Convert to integer
            if isinstance(value, (int, float)):
                int_value = int(value)  # No scale for INT
            else:
                try:
                    int_value = int(value)
                except (ValueError, TypeError):
                    raise ValueError(f"Cannot convert {value} to INT")
            
            # Determine if multi-word is needed
            # If word_count expected is 2+, use 32-bit signed integer (2 words)
            if word_count and word_count >= 2:
                # 32-bit signed range: -2147483648 to 2147483647
                if int_value < -2147483648 or int_value > 2147483647:
                    raise ValueError(f"Value {int_value} out of 32-bit range")
                
                # Split into 2 words (big-endian): high word, low word
                high_word = (int_value >> 16) & 0xFFFF
                low_word = int_value & 0xFFFF
                
                return [high_word, low_word]
            else:
                # Single word (16-bit) - use signed range
                if int_value < -32768 or int_value > 32767:
                    raise ValueError(f"Value {int_value} out of 16-bit signed range [-32768, 32767]")
                
                return [int_value & 0xFFFF]
        
        elif data_type == "REAL":
            # REAL -> integer dengan scale factor
            scale = scale if scale else 1.0
            
            # Convert to integer
            if isinstance(value, (int, float)):
                int_value = round(value * scale)
            else:
                try:
                    int_value = round(float(value) * scale)
                except (ValueError, TypeError):
                    raise ValueError(f"Cannot convert {value} to REAL")
            
            # Determine if multi-word is needed
            # If word_count expected is 2+, use 32-bit signed integer (2 words)
            if word_count and word_count >= 2:
                # 32-bit signed range: -2147483648 to 2147483647
                if int_value < -2147483648 or int_value > 2147483647:
                    raise ValueError(f"Value {int_value} out of 32-bit range")
                
                # Split into 2 words (big-endian): high word, low word
                # For positive: high = value >> 16, low = value & 0xFFFF
                high_word = (int_value >> 16) & 0xFFFF
                low_word = int_value & 0xFFFF
                
                return [high_word, low_word]
            else:
                # Single word (16-bit) - use signed range
                if int_value < -32768 or int_value > 32767:
                    raise ValueError(f"Value {int_value} out of 16-bit signed range [-32768, 32767]")
                
                return [int_value & 0xFFFF]
        
        elif data_type == "ASCII":
            # ASCII -> bytes, 2 bytes per word (big-endian)
            if not isinstance(value, str):
                value = str(value)
            
            # Calculate required words
            # Each word = 2 ASCII characters
            if length:
                expected_words = int(math.ceil(float(length) / 2.0))
            else:
                expected_words = (len(value) + 1) // 2
            
            # Pad string to even length
            padded = value.ljust(expected_words * 2, "\x00")
            
            # Convert to words (2 chars = 1 word, big-endian)
            words = []
            for i in range(0, len(padded), 2):
                char1 = ord(padded[i]) if i < len(padded) else 0
                char2 = ord(padded[i + 1]) if i + 1 < len(padded) else 0
                word = (char1 << 8) | char2
                words.append(word)
            
            return words[:expected_words]
        
        else:
            raise ValueError(f"Unsupported data type: {data_type}")
    
    def write_field(self, batch_name: str, field_name: str, value: Any) -> None:
        """
        Write single field ke PLC memory.
        
        Args:
            batch_name: Nama batch (e.g., "BATCH01")
            field_name: Informasi field (e.g., "NO-MO", "SILO ID 101")
            value: Nilai yang akan ditulis
        """
        resolved_batch_name = self._resolve_batch_name(batch_name)
        
        # Find field definition
        field_def = None
        for item in self.mapping[resolved_batch_name]:
            if item["Informasi"] == field_name:
                field_def = item
                break
        
        if not field_def:
            raise ValueError(f"Field {field_name} not found in {resolved_batch_name}")
        
        # Parse address
        dm_str = field_def["DM"]
        address, expected_count = self._parse_dm_address(dm_str)
        
        # Convert value to words
        data_type = field_def["Data Type"]
        length = field_def.get("length")
        scale = field_def.get("scale")
        
        # Pass expected word count for proper multi-word handling
        words = self._convert_to_words(value, data_type, length, scale, word_count=expected_count)
        
        # Validate word count
        if len(words) != expected_count:
            # Use debug level for known cases where padding is expected
            log_level = logging.DEBUG if len(words) < expected_count else logging.WARNING
            logger.log(
                log_level,
                f"Word count mismatch for {field_name}: expected {expected_count}, got {len(words)}. "
                f"Adjusting to match expected count."
            )
            # Pad or truncate to match expected count
            if len(words) < expected_count:
                words.extend([0] * (expected_count - len(words)))
            else:
                words = words[:expected_count]
        
        # Write to PLC
        self._write_to_plc(address, words)
        
        logger.info(f"Written {field_name} to DM {address}: {words} (value={value})")
    
    def write_batch(self, batch_name: str, data: Dict[str, Any], skip_handshake_check: bool = False) -> None:
        """
        Write multiple fields ke PLC untuk satu batch mengikuti MASTER_BATCH_REFERENCE.json.
        
        Args:
            batch_name: Nama batch (e.g., "BATCH01")
            data: Dictionary dengan key=field_name, value=data
            skip_handshake_check: If True, skip checking status_read_data (for testing only)
        
        Field names HARUS match dengan "Informasi" field di MASTER_BATCH_REFERENCE.json
        
        Handshake Logic:
            - Before writing, checks D7076 (status_read_data for WRITE area)
            - If D7076 = 0: PLC hasn't read previous batch yet, SKIP write to prevent overwrite
            - If D7076 = 1: PLC has read, safe to write new batch
            - After writing, D7076 is automatically set to 0 by Middleware
        
        Example:
            write_batch("BATCH01", {
                "BATCH": 1,
                "NO-MO": "WH/MO/00002",
                "NO-BoM": "JF SUPER 2A 25",
                "finished_goods": "JF SUPER 2A 25",
                "Quantity Goods_id": 2000000,
                "SILO ID 101 (SILO BESAR)": 101,
                "SILO ID 101 Consumption": 14415,
                ...
            })
        """
        resolved_batch_name = self._resolve_batch_name(batch_name)
        batch_number = self._extract_batch_number(resolved_batch_name)
        
        # Handshake check: Verify PLC has read previous batch
        if not skip_handshake_check:
            handshake = get_handshake_service()
            plc_has_read = handshake.check_write_batch_status(batch_number)
            
            if not plc_has_read:
                logger.warning(
                    f"[{resolved_batch_name}] Handshake check failed: PLC hasn't read previous batch slot yet. "
                    f"Skipping write to prevent data overwrite."
                )
                raise RuntimeError(
                    f"Cannot write {resolved_batch_name}: PLC handshake not ready for slot {batch_number}. "
                    f"Wait for PLC to read current batch first."
                )
            
            logger.info(
                f"[{resolved_batch_name}] Handshake check passed: PLC ready for new batch in slot {batch_number}"
            )
        
        success_count = 0
        error_count = 0
        skipped_count = 0
        failed_fields: list[str] = []
        
        logger.info(f"[{resolved_batch_name}] Writing {len(data)} fields to PLC...")
        
        for field_name, value in data.items():
            try:
                # Find field in mapping
                field_def = None
                for item in self.mapping[resolved_batch_name]:
                    if item["Informasi"] == field_name:
                        field_def = item
                        break
                
                if not field_def:
                    logger.warning(
                        f"[{resolved_batch_name}] Field '{field_name}' not found in MASTER_BATCH_REFERENCE mapping. "
                        f"Available fields: {[item['Informasi'] for item in self.mapping[resolved_batch_name]]}"
                    )
                    skipped_count += 1
                    continue
                
                # Write field
                self.write_field(resolved_batch_name, field_name, value)
                success_count += 1
                
            except Exception as exc:
                logger.error(
                    f"[{resolved_batch_name}] Error writing field '{field_name}' with value {value}: {exc}",
                    exc_info=True
                )
                if self._is_retryable_write_error(exc):
                    logger.warning(
                        "[%s] Retrying field '%s' once after transient PLC error.",
                        resolved_batch_name,
                        field_name,
                    )
                    time.sleep(0.2)
                    try:
                        self.write_field(resolved_batch_name, field_name, value)
                        success_count += 1
                        continue
                    except Exception as retry_exc:
                        logger.error(
                            f"[{resolved_batch_name}] Retry failed for field '{field_name}' with value {value}: {retry_exc}",
                            exc_info=True
                        )
                        exc = retry_exc

                error_count += 1
                failed_fields.append(field_name)
                # Stop immediately to reduce partial writes within the same slot
                break
        
        # After successful write, reset handshake flag to 0
        # (indicating Middleware has written new data, PLC should read it)
        if not skip_handshake_check and error_count == 0:
            handshake = get_handshake_service()
            handshake.reset_write_area_status(batch_no=batch_number)
            logger.info(
                f"[{resolved_batch_name}] Reset handshake flag for slot {batch_number} - waiting for PLC to read"
            )
        
        logger.info(
            f"[{resolved_batch_name}] Write completed: "
            f"✓ {success_count} success, "
            f"⚠ {skipped_count} skipped, "
            f"✗ {error_count} errors"
        )
        
        if error_count > 0:
            raise RuntimeError(
                f"Failed to write {resolved_batch_name}: {error_count} field(s) failed "
                f"({', '.join(failed_fields)}). Check logs for details."
            )

    def _is_retryable_write_error(self, exc: Exception | None) -> bool:
        """Return True when the write error looks transient and worth retrying."""
        current = exc
        while current is not None:
            if "timeout" in str(current).lower():
                return True
            current = current.__cause__ if isinstance(current, Exception) else None
        return False
    
    def _write_to_plc(self, address: int, values: List[int]) -> None:
        """
        Low-level write ke PLC menggunakan FINS protocol.
        
        Args:
            address: DM address (e.g., 7000)
            values: List of 16-bit integer values
        """
        max_attempts = 3
        last_error: Exception | None = None

        for attempt in range(1, max_attempts + 1):
            try:
                with FinsUdpClient(
                    ip=self.settings.plc_ip,
                    port=self.settings.plc_port,
                    timeout_sec=self.settings.plc_timeout_sec,
                ) as client:
                    frame = build_memory_write_frame(
                        area="DM",
                        address=address,
                        values=values,
                        client_node=self.settings.client_node,
                        plc_node=self.settings.plc_node,
                        sid=0x00,
                    )

                    client.send_raw_hex(frame.hex())
                    response = client.recv()
                    parse_memory_write_response(response.raw)
                return
            except (TimeoutError, socket.timeout) as exc:
                last_error = exc
                if attempt < max_attempts:
                    logger.warning(
                        "PLC write timeout at D%s (attempt %s/%s). Retrying...",
                        address,
                        attempt,
                        max_attempts,
                    )
                    time.sleep(0.1)
                    continue
                break

        raise RuntimeError(
            f"PLC write timeout at D{address} after {max_attempts} attempts"
        ) from last_error
    
    def write_mo_batch_to_plc(
        self,
        mo_batch_data: Dict[str, Any],
        batch_number: int = 1,
        skip_handshake_check: bool = False,
        hold: bool = False,
    ) -> None:
        """
        Write data dari mo_batch table ke PLC mengikuti MASTER_BATCH_REFERENCE.json mapping.
        
        Args:
            mo_batch_data: Dictionary dengan data dari mo_batch table
            batch_number: Nomor slot batch PLC aktif sesuai MASTER_BATCH_REFERENCE
            hold: True = biarkan status_read_data=1 sehingga PLC belum mengambil
                slot ini; lepaskan nanti lewat handshake.release_write_slot()
        
        Field mapping:
            - BATCH: Nomor slot batch PLC aktif
            - NO-MO: Manufacturing Order ID (ASCII 16 chars)
            - NO-BoM: Bill of Materials / Finished Goods (ASCII 16 chars)
            - finished_goods: Nama finished goods (ASCII 16 chars)
            - Quantity Goods_id: Target quantity (REAL)
            - SILO ID 101-113: Silo IDs per silo (REAL)
            - SILO ID XX Consumption: Target consumption per silo (REAL)
            - status_manufacturing: Status selesai (0/1)
            - Status Operation: Status operasi (0/1)
            - weight_finished_good: Actual weight hasil (REAL)
        """
        max_batch_slots = self.get_max_batch_slots()
        if batch_number < 1 or batch_number > max_batch_slots:
            raise ValueError(
                f"Batch number must be 1-{max_batch_slots}, got {batch_number}"
            )
        
        batch_name = f"BATCH{batch_number:02d}"
        resolved_batch_name = self._resolve_batch_name(batch_name)
        
        # Build PLC write data following MASTER_BATCH_REFERENCE.json mapping
        # Truncate strings to 16 chars for ASCII fields (8 words max)
        mo_id = str(mo_batch_data.get("mo_id", ""))[:16]
        finished_goods = to_plc_product_name(
            str(mo_batch_data.get("finished_goods") or mo_batch_data.get("mo_id", ""))
        )
        
        plc_data = {
            "BATCH": batch_number,
            "NO-MO": mo_id,
            "NO-BoM": finished_goods,
            "finished_goods": finished_goods,
            "Quantity Goods_id": mo_batch_data.get("consumption", 0),
        }
        
        # Map silos + liquid tanks (101-115)
        silo_id_fields, consumption_fields = self._build_silo_field_maps(resolved_batch_name)
        silo_number_to_letter = {101 + idx: letter for idx, letter in enumerate("abcdefghijklm")}
        liquid_field_names = {
            114: ("lq114", "consumption_lq_tetes"),
            115: ("lq115", "consumption_lq_fml"),
        }

        for silo_number in sorted(silo_id_fields.keys()):

            # Equipment ID field name from reference (e.g., "SILO ID 101", "LQ ID 114")
            silo_id_field = silo_id_fields.get(silo_number)
            if silo_id_field:
                if silo_number in silo_number_to_letter:
                    letter = silo_number_to_letter[silo_number]
                    silo_value = self._coalesce_default(
                        mo_batch_data.get(f"silo_{letter}"),
                        silo_number,
                    )
                else:
                    id_key = liquid_field_names.get(silo_number, (None, None))[0]
                    silo_value = (
                        self._coalesce_default(mo_batch_data.get(id_key), silo_number)
                        if id_key
                        else silo_number
                    )
                plc_data[silo_id_field] = silo_value
                logger.debug(f"Set {silo_id_field} = {silo_value}")
            else:
                logger.debug(f"Silo ID field not found for {silo_number} in {resolved_batch_name}")

            # Equipment consumption field name from reference
            consumption_field = consumption_fields.get(silo_number)
            if consumption_field:
                if silo_number in silo_number_to_letter:
                    letter = silo_number_to_letter[silo_number]
                    consumption_value = mo_batch_data.get(f"consumption_silo_{letter}", 0)
                else:
                    consumption_key = liquid_field_names.get(silo_number, (None, None))[1]
                    consumption_value = mo_batch_data.get(consumption_key, 0) if consumption_key else 0
                plc_data[consumption_field] = float(consumption_value) if consumption_value else 0
                logger.debug(f"Set {consumption_field} = {plc_data[consumption_field]}")
            else:
                logger.debug(f"Silo consumption field not found for {silo_number} in {resolved_batch_name}")
        
        # Write status fields (Note: field names must match MASTER_BATCH_REFERENCE exactly)
        # Middleware policy for WRITE area defaults:
        # - status_manufacturing = 0
        # - status_operation = 0
        # - status_read_data = 0
        # PLC side will update these fields during process lifecycle.
        for item in self.mapping.get(resolved_batch_name, []):
            info = item.get("Informasi", "").lower()
            
            if "status" in info and ("manufacturing" in info or "manufaturing" in info):
                plc_data[item["Informasi"]] = False
                logger.debug(f"Set status field: {item['Informasi']} = {plc_data[item['Informasi']]}")
            
            if "status" in info and "operation" in info:
                plc_data[item["Informasi"]] = False
                logger.debug(f"Set operation field: {item['Informasi']} = {plc_data[item['Informasi']]}")

            if "status" in info and "read" in info:
                plc_data[item["Informasi"]] = hold
                logger.debug(f"Set read flag field: {item['Informasi']} = {plc_data[item['Informasi']]}")
            
            if "weight" in info and "finished" in info:
                plc_data[item["Informasi"]] = mo_batch_data.get("actual_weight_quantity_finished_goods", 0)
                logger.debug(f"Set weight field: {item['Informasi']} = {plc_data[item['Informasi']]}")
        
        # Write to PLC
        self.write_batch(
            resolved_batch_name,
            plc_data,
            skip_handshake_check=skip_handshake_check,
        )
        
        logger.info(
            f"✓ MO batch data written to PLC {resolved_batch_name}: "
            f"mo_id={mo_batch_data.get('mo_id')}, "
            f"batch={batch_number}/{max_batch_slots}, "
            f"fields={len(plc_data)}"
        )


    def clear_batch_slot(self, batch_number: int) -> tuple[int, int]:
        """Clear one WRITE batch slot by zeroing its full PLC word span."""
        max_batch_slots = self.get_max_batch_slots()
        if batch_number < 1 or batch_number > max_batch_slots:
            raise ValueError(
                f"Batch number must be 1-{max_batch_slots}, got {batch_number}"
            )

        resolved_batch_name = self._resolve_batch_name(f"BATCH{batch_number:02d}")
        start_address, word_count = self._get_batch_word_span(resolved_batch_name)
        self._write_to_plc(start_address, [0] * word_count)
        logger.info(
            "Cleared PLC WRITE slot %s at D%s..D%s",
            batch_number,
            start_address,
            start_address + word_count - 1,
        )
        return start_address, word_count

    def clear_all_batch_slots(self) -> list[dict[str, int]]:
        """Clear all mapped WRITE batch slots."""
        cleared: list[dict[str, int]] = []
        for batch_number in range(1, self.get_max_batch_slots() + 1):
            start_address, word_count = self.clear_batch_slot(batch_number)
            cleared.append(
                {
                    "batch_number": batch_number,
                    "start_address": start_address,
                    "word_count": word_count,
                }
            )
        return cleared


# Singleton instance
_plc_write_service: Optional[PLCWriteService] = None


def get_plc_write_service() -> PLCWriteService:
    """Get singleton instance of PLCWriteService."""
    global _plc_write_service
    if _plc_write_service is None:
        _plc_write_service = PLCWriteService()
    return _plc_write_service


def get_plc_write_batch_limit() -> int:
    """Expose active WRITE batch slot limit derived from mapping."""
    return get_plc_write_service().get_max_batch_slots()
