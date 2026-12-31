import json
import re
from datetime import datetime
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.table import Table, TableStyleInfo


ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "outputs" / "plc_memory_allocation"
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT_FILE = OUT_DIR / "PLC_Memory_Allocation_Read_Write.xlsx"

READ_FILE = ROOT / "app" / "reference" / "READ_DATA_PLC_MAPPING.json"
WRITE_FILE = ROOT / "app" / "reference" / "MASTER_BATCH_REFERENCE.json"

read_map = json.loads(READ_FILE.read_text(encoding="utf-8"))
write_map = json.loads(WRITE_FILE.read_text(encoding="utf-8"))

PRIMARY = "233B50"
SECONDARY = "336B87"
LIGHT = "DCE6F1"
PALE = "F2F2F2"
INPUT = "FFF2CC"
WHITE = "FFFFFF"
RED = "F4CCCC"
GREEN = "D9EAD3"
thin_blue = Side(style="thin", color="A6A6A6")
bottom_rule = Side(style="thin", color=SECONDARY)


def parse_dm(value):
    match = re.fullmatch(r"D(\d+)(?:-(?:D)?(\d+))?", str(value).strip().upper())
    if not match:
        raise ValueError(f"Invalid DM address: {value}")
    start = int(match.group(1))
    end = int(match.group(2) or start)
    return start, end, end - start + 1


def slot_number(key):
    return int(re.search(r"(\d+)$", key).group(1))


def ordered_batches(mapping):
    return sorted(mapping.items(), key=lambda item: slot_number(item[0]))


def batch_summary(mapping, area):
    rows = []
    for key, fields in ordered_batches(mapping):
        spans = [parse_dm(field["DM"]) for field in fields]
        start = min(item[0] for item in spans)
        end = max(item[1] for item in spans)
        rows.append({
            "Area": area,
            "Slot": slot_number(key),
            "Mapping Key": key,
            "Start DM": f"D{start}",
            "End DM": f"D{end}",
            "Start Address": start,
            "End Address": end,
            "Word Count": end - start + 1,
            "Field Count": len(fields),
        })
    return rows


def field_rows(mapping, area):
    rows = []
    for key, fields in ordered_batches(mapping):
        slot = slot_number(key)
        for field in fields:
            start, end, count = parse_dm(field["DM"])
            rows.append({
                "Area": area,
                "Slot": slot,
                "Mapping Key": key,
                "No": field.get("No"),
                "Information": field.get("Informasi", ""),
                "Data Type": field.get("Data Type", ""),
                "DM": field.get("DM", ""),
                "Start Address": start,
                "End Address": end,
                "Word Count": count,
                "Scale": field.get("scale", ""),
                "Sample": field.get("Sample", ""),
            })
    return rows


def write_title(ws, title, tab_name, last_col):
    ws["B2"] = title
    ws["B2"].font = Font(name="Helvetica Neue", size=14, bold=True, color=PRIMARY)
    ws["B3"] = tab_name
    ws["B3"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
    for col in range(2, last_col + 1):
        ws.cell(2, col).border = Border(bottom=bottom_rule)
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 2
    ws.freeze_panes = "B6"


def style_header(row):
    for cell in row:
        cell.fill = PatternFill("solid", fgColor=PRIMARY)
        cell.font = Font(name="Helvetica Neue", size=10, bold=True, color=WHITE)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin_blue)


def style_body(ws, min_row, max_row, min_col, max_col):
    for row in ws.iter_rows(min_row=min_row, max_row=max_row, min_col=min_col, max_col=max_col):
        for cell in row:
            cell.font = Font(name="Helvetica Neue", size=10, color="222222")
            cell.alignment = Alignment(vertical="center", wrap_text=False)
        ws.row_dimensions[row[0].row].height = 18


def add_table(ws, start_row, end_row, end_col, name):
    ref = f"B{start_row}:{get_column_letter(end_col)}{end_row}"
    table = Table(displayName=name, ref=ref)
    table.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showFirstColumn=False, showLastColumn=False, showRowStripes=True, showColumnStripes=False)
    ws.add_table(table)


def autofit(ws, max_col):
    for col in range(2, max_col + 1):
        letter = get_column_letter(col)
        max_len = 0
        for cell in ws[letter]:
            if cell.value is not None:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[letter].width = min(max(max_len + 2, 11), 34)


def add_mapping_sheet(wb, title, tab_name, rows, table_name):
    ws = wb.create_sheet(tab_name)
    headers = list(rows[0].keys())
    write_title(ws, title, tab_name, len(headers) + 1)
    ws["B5"] = "Alamat DM adalah word PLC. Word Count dihitung inklusif dari Start Address sampai End Address."
    ws["B5"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
    for idx, header in enumerate(headers, start=2):
        ws.cell(7, idx, header)
    style_header(ws[7][1:len(headers) + 1])
    for r_idx, record in enumerate(rows, start=8):
        for c_idx, header in enumerate(headers, start=2):
            ws.cell(r_idx, c_idx, record[header])
    style_body(ws, 8, 7 + len(rows), 2, len(headers) + 1)
    add_table(ws, 7, 7 + len(rows), len(headers) + 1, table_name)
    ws.freeze_panes = "B8"
    autofit(ws, len(headers) + 1)
    return ws


read_summary = batch_summary(read_map, "READ")
write_summary = batch_summary(write_map, "WRITE")
read_fields = field_rows(read_map, "READ")
write_fields = field_rows(write_map, "WRITE")

wb = Workbook()
summary = wb.active
summary.title = "Summary"
write_title(summary, "PLC Memory Allocation Read and Write", "Summary", 10)
summary["B5"] = "Konfigurasi production yang terakhir diuji pada 28 Desember 2026"
summary["B5"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")

config = [
    ("PLC IP", "192.168.1.1", "Alamat aktif production terakhir"),
    ("PLC Port", 9600, "Port FINS UDP"),
    ("PLC Protocol", "UDP", "Protocol aplikasi"),
    ("Client Node", 1, "Node FINS middleware"),
    ("PLC Node", 2, "Node FINS PLC"),
    ("Timeout (sec)", 2.0, "PLC_TIMEOUT_SEC"),
    ("Task 2 PLC Read", "Enabled", "ENABLE_TASK_2_PLC_READ"),
    ("Read Interval (min)", 5, "PLC_READ_INTERVAL_MINUTES"),
]
summary["B7"] = "Active PLC Connection"
summary["B7"].fill = PatternFill("solid", fgColor=SECONDARY)
summary["B7"].font = Font(name="Helvetica Neue", size=10, bold=True, color=WHITE)
for c in range(2, 5):
    summary.cell(7, c).fill = PatternFill("solid", fgColor=SECONDARY)
    summary.cell(7, c).border = Border(bottom=thin_blue)
for row_idx, (label, value, source) in enumerate(config, start=8):
    summary.cell(row_idx, 2, label)
    summary.cell(row_idx, 3, value)
    summary.cell(row_idx, 4, source)
    summary.cell(row_idx, 3).fill = PatternFill("solid", fgColor=INPUT)
    for col in range(2, 5):
        summary.cell(row_idx, col).font = Font(name="Helvetica Neue", size=10, color="222222")
        summary.cell(row_idx, col).alignment = Alignment(vertical="center")

summary["B18"] = "Memory Allocation Overview"
for c in range(2, 11):
    summary.cell(18, c).fill = PatternFill("solid", fgColor=SECONDARY)
    summary.cell(18, c).border = Border(bottom=thin_blue)
summary["B18"].font = Font(name="Helvetica Neue", size=10, bold=True, color=WHITE)
overview_headers = ["Area", "Slots", "First DM", "Last DM", "Words / Slot", "Total Words", "Fields / Slot", "Mapping Source", "Handshake"]
for idx, header in enumerate(overview_headers, start=2):
    summary.cell(19, idx, header)
style_header(summary[19][1:len(overview_headers) + 1])
overview_rows = [
    ("READ", 10, "D6000", "D6976", read_summary[0]["Word Count"], "=C20*F20", read_summary[0]["Field Count"], "READ_DATA_PLC_MAPPING.json", "status_read_data per slot"),
    ("WRITE", 10, "D7000", "D7976", write_summary[0]["Word Count"], "=C21*F21", write_summary[0]["Field Count"], "MASTER_BATCH_REFERENCE.json", "status_read_data per slot"),
]
for r_idx, row in enumerate(overview_rows, start=20):
    for c_idx, value in enumerate(row, start=2):
        summary.cell(r_idx, c_idx, value)
style_body(summary, 20, 21, 2, 10)
for cell in (summary["G20"], summary["G21"]):
    cell.number_format = "#,##0"
summary["B24"] = "Important notes"
summary["B24"].font = Font(name="Helvetica Neue", size=10, bold=True, color=PRIMARY)
notes = [
    "READ area is read from PLC and synchronized into middleware database.",
    "WRITE area is written by middleware for PLC execution, subject to handshake status.",
    "Each batch slot spans 75 consecutive DM words and contains 39 mapped fields.",
    "READ handshake flags are D6076, D6176, D6276, D6376, D6476, D6576, D6676, D6776, D6876, D6976.",
    "WRITE handshake flags are D7076, D7176, D7276, D7376, D7476, D7576, D7676, D7776, D7876, D7976.",
    "The latest live PLC read test reached the service but failed at D6000, so the memory allocation is documented from the configured mapping, not from a successful live value read.",
]
for idx, note in enumerate(notes, start=25):
    summary.cell(idx, 2, note)
    summary.cell(idx, 2).font = Font(name="Helvetica Neue", size=10, color="222222")
    summary.merge_cells(start_row=idx, start_column=2, end_row=idx, end_column=10)
    summary.cell(idx, 2).alignment = Alignment(wrap_text=True, vertical="center")
    summary.row_dimensions[idx].height = 28 if idx == 30 else 18
summary.freeze_panes = "B8"
autofit(summary, 10)
summary.column_dimensions["B"].width = 24
summary.column_dimensions["C"].width = 20
summary.column_dimensions["D"].width = 31

add_mapping_sheet(wb, "PLC READ Memory Mapping", "PLC Read Mapping", read_fields, "PLCReadMapping")
add_mapping_sheet(wb, "PLC WRITE Memory Mapping", "PLC Write Mapping", write_fields, "PLCWriteMapping")

handshake = wb.create_sheet("Handshake")
write_title(handshake, "PLC Handshake Memory Allocation", "Handshake", 9)
handshake["B5"] = "Status fields are taken from the active READ and WRITE JSON mapping files."
handshake["B5"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
handshake_headers = ["Area", "Slot", "Status Manufacturing", "Status Operation", "Status Read Data", "Batch Start DM", "Batch End DM", "Middleware Action"]
for idx, header in enumerate(handshake_headers, start=2):
    handshake.cell(7, idx, header)
style_header(handshake[7][1:len(handshake_headers) + 1])
handshake_rows = []
for area, mapping in (("READ", read_map), ("WRITE", write_map)):
    for key, fields in ordered_batches(mapping):
        by_info = {str(f.get("Informasi", "")).strip().lower(): f.get("DM", "") for f in fields}
        spans = [parse_dm(f["DM"]) for f in fields]
        handshake_rows.append([
            area,
            slot_number(key),
            by_info.get("status manufaturing", ""),
            by_info.get("status operation", ""),
            by_info.get("status_read_data", ""),
            f"D{min(s[0] for s in spans)}",
            f"D{max(s[1] for s in spans)}",
            "Middleware reads and marks READ status" if area == "READ" else "Middleware checks status before WRITE",
        ])
for r_idx, row in enumerate(handshake_rows, start=8):
    for c_idx, value in enumerate(row, start=2):
        handshake.cell(r_idx, c_idx, value)
style_body(handshake, 8, 7 + len(handshake_rows), 2, 9)
add_table(handshake, 7, 7 + len(handshake_rows), 9, "PLCHandshakeMapping")
handshake.freeze_panes = "B8"
autofit(handshake, 9)

sources = wb.create_sheet("Sources")
write_title(sources, "Configuration Sources", "Sources", 5)
source_headers = ["Source", "Purpose", "Path / Value", "Reviewed", "Notes"]
for idx, header in enumerate(source_headers, start=2):
    sources.cell(7, idx, header)
style_header(sources[7][1:len(source_headers) + 1])
source_rows = [
    ("READ mapping", "PLC READ allocation", str(READ_FILE.relative_to(ROOT)), "2026-12-28", "Used by PLCReadService"),
    ("WRITE mapping", "PLC WRITE allocation", str(WRITE_FILE.relative_to(ROOT)), "2026-12-28", "Used by PLCWriteService"),
    ("Production .env", "Active connection settings", "Server: /home/server/Middleware-PLC-SCADA-Odoo/.env", "2026-12-28", "PLC_IP last tested as 192.168.1.1"),
    ("Production API", "Runtime confirmation", "GET /api/plc/config", "2026-12-28", "Returned PLC port/protocol/node settings"),
]
for r_idx, row in enumerate(source_rows, start=8):
    for c_idx, value in enumerate(row, start=2):
        sources.cell(r_idx, c_idx, value)
style_body(sources, 8, 7 + len(source_rows), 2, 6)
add_table(sources, 7, 7 + len(source_rows), 6, "PLCSources")
sources.freeze_panes = "B8"
autofit(sources, 6)

for ws in wb.worksheets:
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_margins.left = 0.25
    ws.page_margins.right = 0.25
    ws.page_margins.top = 0.25
    ws.page_margins.bottom = 0.25
    for row in ws.iter_rows():
        for cell in row:
            if cell.value is not None and cell.alignment.vertical is None:
                cell.alignment = Alignment(vertical="center", wrap_text=cell.alignment.wrap_text)

wb.calculation.fullCalcOnLoad = True
wb.calculation.forceFullCalc = True
wb.save(OUT_FILE)
print(OUT_FILE)
