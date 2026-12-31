from pathlib import Path
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.worksheet.table import Table, TableStyleInfo
from openpyxl.utils import get_column_letter

ROOT = Path(__file__).resolve().parents[1]
OUT_DIR = ROOT / "outputs" / "product_memory_audit"
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT_FILE = OUT_DIR / "Odoo_Product_vs_PLC_Memory_Audit_Updated.xlsx"

PRIMARY = "233B50"
SECONDARY = "336B87"
LIGHT = "DCE6F1"
PALE = "F2F2F2"
AMBER = "FFF2CC"
RED = "F4CCCC"
GREEN = "D9EAD3"
WHITE = "FFFFFF"
thin = Side(style="thin", color="A6A6A6")
rule = Side(style="thin", color=SECONDARY)

mapping_rows = [
    ["silo101", "SILO A", "PKE PELLET", "8547", "PKE PELLET", "SPR/STOR/RM/BB/4.1.8", "MATCH"],
    ["silo102", "SILO B", "KOPRA", "8543", "KOPRA TEPUNG/MESH", "SPR/STOR/RM/BB/4.1.4; Odoo canonical name includes /MESH", "MATCH"],
    ["silo103", "SILO C", "POLLARD ANGSA", "8565", "POLLAR ANGSA", "SPR/STOR/RM/BB/4.1.28; Odoo canonical name differs", "MATCH"],
    ["silo104", "SILO D", "JAGUNG GILING", "1901", "JAGUNG GILING", "40044", "MATCH"],
    ["silo104", "SILO D", "BKK", "8552", "BKK", "SPR/STOR/RM/BB/4.1.14", "MATCH"],
    ["silo104", "SILO D", "CGM", "1973", "CGM", "40117", "MATCH"],
    ["silo105", "SILO E", "CGF", "8549", "CGF", "SPR/STOR/RM/BB/4.1.11", "MATCH"],
    ["silo106", "SILO F", "ONGGOK", "1996", "ONGGOK", "40140", "MATCH"],
    ["silo106", "SILO F", "JANGGEL", "8570", "JANGGEL JAGUNG GILING", "SPR/STOR/RM/BB/4.1.35", "MATCH"],
    ["silo106", "SILO F", "PKD", "8576", "PKD", "SPR/STOR/RM/BB/4.1.83", "MATCH"],
    ["silo107", "SILO G", "DDGS JAGUNG", "8551", "DDGS JAGUNG", "SPR/STOR/RM/BB/4.1.13", "MATCH"],
    ["silo108", "SILO H", "AMPOK JAGUNG", "8553", "AMPOK JAGUNG", "SPR/STOR/RM/BB/4.1.15", "MATCH"],
    ["silo109", "SILO I", "SAWIT", "8550", "SAWIT", "SPR/STOR/RM/BB/4.1.12", "MATCH"],
    ["silo110", "SILO J", "KULIT KOPI", "8546", "KOPI KULIT", "SPR/STOR/RM/BB/4.1.7; Odoo canonical name differs", "MATCH"],
    ["silo111", "SILO K", "KATUL", "8548", "KATUL BIASA", "SPR/STOR/RM/BB/4.1.9", "MATCH"],
    ["silo112", "SILO L", "KLENTENG", "8545", "KLENTENG", "SPR/STOR/RM/BB/4.1.6", "MATCH"],
    ["silo113", "SILO M", "BSJ", "8581", "BSJ", "SPR/STOR/SFG/BB/4.1.97", "MATCH"],
    ["lq114", "LQ114", "TETES", "8560", "TETES", "SPR/STOR/RM/BB/4.1.23", "MATCH"],
    ["lq115", "LQ115", "FML", "8561", "FML", "SPR/STOR/RM/BB/4.1.24", "MATCH"],
]

over16 = [
    (7283, 9563, "JABMILK GALON 5000 ML STROBERI", 30), (7279, 9559, "JABMILK GALON 5000 ML COKELAT", 29),
    (7280, 9560, "JABMILK GALON 5000 ML MELON", 27), (7282, 9562, "JABMILK GALON 5000 ML PLAIN", 27),
    (5429, 7671, "JABMILK 115 ML LESS SUGAR", 25), (6267, 8509, "SILASE - PLASTIK UV 30 KG", 25),
    (6268, 8510, "SILASE - PLASTIK UV 35 KG", 25), (7281, 9561, "JABMILK GALON 5000 ML ORI", 25),
    (5421, 7663, "JABMILK 150 ML STROBERI", 23), (5431, 7673, "JABMILK 250 ML STROBERI", 23),
    (5432, 7674, "JABMILK 950 ML STROBERI", 23), (6266, 8508, "JAB FEED SUPER PLUS UVP", 23),
    (7043, 9311, "JABMILK 225 ML STROBERI", 23), (7286, 9569, "JABMILK 115 ML STROBERI", 23),
    (5422, 7664, "JABMILK 250 ML COKELAT", 22), (5423, 7665, "JABMILK 950 ML COKELAT", 22),
    (5436, 7678, "JABMILK 150 ML COKELAT", 22), (5438, 7680, "YOGURT STROBERI 220 ML", 22),
    (5439, 7681, "YOGURT ORIGINAL 220 ML", 22), (6260, 8502, "JAB FEED SAPOT 2 50 KG", 22),
    (6261, 8503, "JAB FEED SAPOT 3 50 KG", 22), (7042, 9310, "JABMILK 225 ML COKELAT", 22),
    (7285, 9568, "JABMILK 115 ML COKLAT", 21), (5427, 7669, "JABMILK 950 ML PLAIN", 20),
    (5428, 7670, "JABMILK 115 ML PLAIN", 20), (5433, 7675, "JABMILK 150 ML MELON", 20),
    (5434, 7676, "JABMILK 250 ML MELON", 20), (5435, 7677, "JABMILK 950 ML MELON", 20),
    (5440, 7682, "YOGURT ANGGUR 220 ML", 20), (7046, 9314, "JABMILK 225 ML PLAIN", 20),
    (5430, 7672, "JABMILK 150 ML KOPI", 19), (5437, 7679, "YOGURT MELON 220 ML", 19),
    (6258, 8500, "JAB FEED PLUS 50 KG", 19), (6259, 8501, "JAB FEED PLUS 25 KG", 19),
    (7039, 9303, "TEPUNG PAKAN KERING", 19), (7045, 9313, "JABMILK 225 ML KOPI", 19),
    (5420, 7662, "SUSU SEGAR PLASTIK", 18), (5424, 7666, "JABMILK 150 ML ORI", 18),
    (5425, 7667, "JABMILK 250 ML ORI", 18), (5426, 7668, "JABMILK 950 ML ORI", 18),
    (5441, 7683, "YOGURT LECI 220 ML", 18), (6262, 8504, "JAB FEED SUPER 1 A", 18),
    (7044, 9312, "JABMILK 225 ML ORI", 18), (6265, 8507, "JF SUPER 2A 25 KG", 17),
    (7292, 9576, "JAB FEED PAP PLUS", 17),
]

def title(ws, text, tab, last_col):
    ws["B2"] = text
    ws["B2"].font = Font(name="Helvetica Neue", size=14, bold=True, color=PRIMARY)
    ws["B3"] = tab
    ws["B3"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
    for c in range(2, last_col + 1): ws.cell(2, c).border = Border(bottom=rule)
    ws.sheet_view.showGridLines = False
    ws.column_dimensions["A"].width = 2

def header(ws, row, start, end):
    for c in range(start, end + 1):
        cell = ws.cell(row, c)
        cell.fill = PatternFill("solid", fgColor=PRIMARY)
        cell.font = Font(name="Helvetica Neue", size=10, bold=True, color=WHITE)
        cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        cell.border = Border(bottom=thin)

def body(ws, top, bottom, left, right):
    for row in ws.iter_rows(min_row=top, max_row=bottom, min_col=left, max_col=right):
        for cell in row:
            cell.font = Font(name="Helvetica Neue", size=10, color="222222")
            cell.alignment = Alignment(vertical="center", wrap_text=True)
        ws.row_dimensions[row[0].row].height = 22

def table(ws, ref, name):
    t = Table(displayName=name, ref=ref)
    t.tableStyleInfo = TableStyleInfo(name="TableStyleMedium2", showRowStripes=True, showColumnStripes=False)
    ws.add_table(t)

def widths(ws, max_col):
    for c in range(2, max_col + 1):
        letter = get_column_letter(c)
        width = 12
        for cell in ws[letter]:
            if cell.value is not None: width = max(width, min(len(str(cell.value)) + 2, 38))
        ws.column_dimensions[letter].width = width

wb = Workbook()
summary = wb.active
summary.title = "Summary"
title(summary, "Odoo Products vs PLC Memory Audit", "Summary", 8)
summary["B5"] = "Audit production Odoo: https://siskab.kanjabung.com, database odoo_prod"
summary["B5"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
summary["B7"] = "Finding"
summary["C7"] = "Result"
summary["D7"] = "Assessment"
header(summary, 7, 2, 4)
checks = [
    ["Product templates in Odoo", 1385, "All active at audit time"],
    ["Maximum product.template ID", 9583, "Fits current manual PLC INT range"],
    ["Manual product ID capacity", "PASS", "PLC manual weighing can carry current product IDs"],
    ["PLC reference product labels checked", 19, "Equipment product labels"],
    ["Exact/code-confirmed label matches", 19, "All PLC reference labels confirmed by Odoo default_code or canonical name"],
    ["Labels requiring review or creation", "=COUNTIF('Mapping Check'!H:H,\"REVIEW\")+COUNTIF('Mapping Check'!H:H,\"MISSING\")", "See Mapping Check"],
    ["MOs audited", 2195, "Production order records"],
    ["Unique MO products audited", 58, "Finished products used by MOs"],
    ["MO product names still over 16 chars after approved PLC short name", '=COUNTIF(\'MO Over 16\'!I:I,"STILL OVER 16")', "JAB FEED is shortened to JF/SPR; JABMILK remains unchanged"],
]
for r, row in enumerate(checks, 8):
    for c, value in enumerate(row, 2): summary.cell(r, c, value)
body(summary, 8, 16, 2, 4)
summary["B19"] = "Conclusion"
summary["B19"].font = Font(name="Helvetica Neue", size=10, bold=True, color=PRIMARY)
summary.merge_cells("B20:H20")
summary["B20"] = "Product IDs fit the current manual-weighing memory. All 19 PLC raw-material label mappings are confirmed against Odoo. Approved PLC short names are applied only to JAB FEED; JABMILK is unchanged. Thirty-eight products still exceed 16 characters and require additional short codes or a PLC memory redesign."
summary["B20"].alignment = Alignment(wrap_text=True, vertical="center")
summary["B20"].font = Font(name="Helvetica Neue", size=10, color="222222")
summary.row_dimensions[20].height = 44
summary["B22"] = "Recommended action"
summary["B22"].font = Font(name="Helvetica Neue", size=10, bold=True, color=PRIMARY)
summary.merge_cells("B23:H23")
summary["B23"] = "Use the PLC Name column for JAB FEED products, including JF SPR PLUS UVP. For the remaining overlength products, use product_tmpl_id/default_code or define additional approved short names before writing finished_goods."
summary["B23"].alignment = Alignment(wrap_text=True, vertical="center")
summary["B23"].font = Font(name="Helvetica Neue", size=10, color="222222")
summary.row_dimensions[23].height = 34
summary.freeze_panes = "B8"
widths(summary, 8)
summary.column_dimensions["B"].width = 34
summary.column_dimensions["C"].width = 25
summary.column_dimensions["D"].width = 62

mapping = wb.create_sheet("Mapping Check")
title(mapping, "PLC Reference Product Label Check", "Mapping Check", 8)
mapping["B5"] = "This is a business-label audit. Silo memory transmits equipment IDs and quantities; exact product names are not stored in the batch memory."
mapping["B5"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
headers = ["Equipment Code", "Equipment", "PLC Reference Product", "Odoo Template ID", "Odoo Candidate / Match", "Default Code / Note", "Required Action"]
for c, h in enumerate(headers, 2): mapping.cell(7, c, h)
header(mapping, 7, 2, 8)
for r, row in enumerate(mapping_rows, 8):
    vals = row[:6] + [row[6]]
    for c, value in enumerate(vals, 2): mapping.cell(r, c, value)
    status = row[6]
    mapping.cell(r, 8).fill = PatternFill("solid", fgColor=GREEN if status == "MATCH" else (RED if status == "MISSING" else AMBER))
body(mapping, 8, 7 + len(mapping_rows), 2, 8)
table(mapping, f"B7:H{7+len(mapping_rows)}", "MappingCheck")
mapping.freeze_panes = "B8"
widths(mapping, 8)
mapping.column_dimensions["F"].width = 38
mapping.column_dimensions["G"].width = 42
mapping.column_dimensions["H"].width = 18

memory = wb.create_sheet("Memory Checks")
title(memory, "PLC Memory Constraint Checks", "Memory Checks", 6)
headers = ["Memory Area", "Field", "PLC Address", "Capacity", "Odoo Data Checked", "Result"]
for c, h in enumerate(headers, 2): memory.cell(7, c, h)
header(memory, 7, 2, 7)
memory_rows = [
    ["Manual weighing", "Product template ID", "D9009, D9013 ... D9045", "INT, 1 word", "Max product.template ID = 9583", "PASS"],
    ["Batch READ/WRITE", "finished_goods", "D6017-D6024 / D7017-D6024", "ASCII, 8 words = 16 chars", "38 products still exceed 16 chars after approved JAB FEED short names", "ACTION NEEDED"],
    ["Batch READ/WRITE", "NO-MO", "D6001-D6008 / D7001-D7008", "ASCII, 8 words", "MO identifiers must be <= mapped capacity", "CHECK AT RUNTIME"],
    ["Silo/LQ consumption", "Equipment ID and quantity", "Mapped fields per batch", "Equipment code mapping", "Equipment IDs silo101-silo113 and lq114-lq115 exist in Odoo", "PASS"],
]
for r, row in enumerate(memory_rows, 8):
    for c, value in enumerate(row, 2): memory.cell(r, c, value)
body(memory, 8, 7 + len(memory_rows), 2, 7)
table(memory, f"B7:G{7+len(memory_rows)}", "MemoryChecks")
memory.freeze_panes = "B8"
widths(memory, 7)
memory.column_dimensions["C"].width = 32
memory.column_dimensions["F"].width = 46

over = wb.create_sheet("MO Over 16")
title(over, "MO Product Length Review for PLC finished_goods", "MO Over 16", 8)
over["B5"] = "Products originally exceeding 16 characters are shown with the approved PLC-facing name. Only the exact JAB FEED prefix is shortened to JF; JABMILK is unchanged."
over["B5"].font = Font(name="Helvetica Neue", size=10, italic=True, color="666666")
for c, h in enumerate(["Variant ID", "Template ID", "Odoo Product Name", "PLC Name", "Original Length", "PLC Length", "PLC Limit", "Result"], 2): over.cell(7, c, h)
header(over, 7, 2, 9)
for r, row in enumerate(over16, 8):
    if row[2] == "JAB FEED SUPER PLUS UVP":
        plc_name = "JF SPR PLUS UVP"
    else:
        plc_name = row[2].replace("JAB FEED", "JF", 1) if row[2].startswith("JAB FEED") else row[2]
    plc_length = len(plc_name)
    result = "FITS AFTER JF" if plc_length <= 16 else "STILL OVER 16"
    for c, value in enumerate([row[0], row[1], row[2], plc_name, row[3], plc_length, 16, result], 2): over.cell(r, c, value)
    over.cell(r, 9).fill = PatternFill("solid", fgColor=GREEN if plc_length <= 16 else RED)
body(over, 8, 7 + len(over16), 2, 9)
table(over, f"B7:I{7+len(over16)}", "MOOver16")
over.freeze_panes = "B8"
widths(over, 9)
over.column_dimensions["D"].width = 38
over.column_dimensions["E"].width = 30
over.column_dimensions["F"].width = 15
over.column_dimensions["G"].width = 15
over.column_dimensions["H"].width = 12
over.column_dimensions["I"].width = 18

sources = wb.create_sheet("Sources")
title(sources, "Audit Sources and Definitions", "Sources", 5)
for c, h in enumerate(["Source", "Purpose", "Observed Value", "Definition", "Audit Note"], 2): sources.cell(7, c, h)
header(sources, 7, 2, 6)
source_rows = [
    ["Odoo production", "Product catalog", "1,385 product.template; max ID 9,583", "Read-only XML-RPC audit", "Database odoo_prod"],
    ["app/reference/EQUIPMENT_REFERENCE.json", "Silo/LQ label map", "15 equipment labels", "silo101-silo113, lq114, lq115", "Names are business labels"],
    ["app/reference/MANUAL_REFERENCE.json", "Manual weighing", "Product ID stored as INT", "D9009, D9013 ... D9045", "Current IDs fit"],
    ["READ_DATA_PLC_MAPPING.json / MASTER_BATCH_REFERENCE.json", "Batch memory", "finished_goods uses 8 words", "16 ASCII characters", "Long names need code or redesign"],
    ["Odoo mrp.production", "MO product usage", "2,195 MOs; 58 unique products; 45 original names >16", "MO Over 16 shows approved PLC names; JAB FEED → JF only", "Read-only audit"],
]
for r, row in enumerate(source_rows, 8):
    for c, value in enumerate(row, 2): sources.cell(r, c, value)
body(sources, 8, 7 + len(source_rows), 2, 6)
table(sources, f"B7:F{7+len(source_rows)}", "AuditSources")
sources.freeze_panes = "B8"
widths(sources, 6)
sources.column_dimensions["C"].width = 42
sources.column_dimensions["E"].width = 45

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
