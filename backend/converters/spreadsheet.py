"""Spreadsheet converters (XLSX, CSV, JSON, PDF) with resource & formula safety."""

from __future__ import annotations

import csv
from datetime import date, datetime, time as dt_time
from decimal import Decimal
from io import BytesIO, StringIO
import json
import re
from typing import Any
import zipfile

import openpyxl
from openpyxl.utils import get_column_letter
from reportlab.lib import colors
from reportlab.lib.pagesizes import landscape, letter
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from config import settings
from converters.office import check_deadline
from converters.options import add_conversion_warning
from converters.text import (
    register_devanagari_font,
    register_unicode_font,
    contains_devanagari,
)
from utilities.filenames import unique_filename
from validators import ValidationError

MIME_XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MIME_CSV = "text/csv; charset=utf-8"
MIME_JSON = "application/json; charset=utf-8"
MIME_PDF = "application/pdf"

ALLOWED_DELIMITERS: tuple[str, ...] = (",", ";", "\t", "|")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t=", "\r=")
_LEADING_ZERO_RE = re.compile(r"^0\d+$")
_INT_RE = re.compile(r"^-?(?:0|[1-9]\d*)$")
_FLOAT_RE = re.compile(r"^-?(?:0|[1-9]\d*)\.\d+$")
_ISO_DATETIME_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?$"
)
_ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_INVALID_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]]+")


def sanitize_sheet_title(raw: str, fallback: str = "Sheet1") -> str:
    """Return a valid Excel worksheet name (<=31 chars, stripped invalid chars)."""
    cleaned = _INVALID_SHEET_CHARS_RE.sub("_", raw.strip()).strip("'")
    cleaned = cleaned[:31].strip()
    return cleaned or fallback


def validate_csv_delimiter(raw: str | None) -> str | None:
    """Validate an optional CSV delimiter override."""
    if raw is None or raw == "":
        return None
    if raw in ("\\t", "tab", "TAB"):
        return "\t"
    if raw in ALLOWED_DELIMITERS:
        return raw
    raise ValidationError(
        "Unsupported CSV delimiter. Allowed values: ',', ';', tab, '|'.",
        code="VALIDATION_ERROR",
    )


def sniff_csv_delimiter(text: str) -> str:
    """Detect the likely CSV delimiter from the first 4 KiB sample."""
    sample = text[:4096]
    if not sample.strip():
        return ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters="".join(ALLOWED_DELIMITERS))
        if dialect.delimiter in ALLOWED_DELIMITERS:
            return dialect.delimiter
    except csv.Error:
        pass
    counts = {d: sample.count(d) for d in ALLOWED_DELIMITERS}
    best = max(counts, key=lambda d: counts[d])
    return best if counts[best] > 0 else ","


def _serialize_cell_value(value: Any) -> Any:
    """Convert cell values to JSON/CSV-friendly primitives preserving ISO dates."""
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, datetime):
        if (
            value.hour == 0
            and value.minute == 0
            and value.second == 0
            and value.microsecond == 0
            and value.tzinfo is None
        ):
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, dt_time):
        return value.isoformat()
    if isinstance(value, (int, float)):
        return value
    if isinstance(value, Decimal):
        return float(value)
    return str(value)


def _format_csv_cell(value: Any, *, neutralize_formulas: bool = True) -> str:
    """Format one cell as UTF-8 text and optionally neutralize CSV formula prefixes."""
    ser = _serialize_cell_value(value)
    if ser is None:
        return ""
    text = str(ser)
    if neutralize_formulas and text and text[0] in ("=", "+", "-", "@"):
        if not (_INT_RE.match(text) or _FLOAT_RE.match(text)):
            return f"'{text}"
    return text


def _parse_text_cell_to_excel(raw: str) -> tuple[Any, str | None]:
    """Convert a CSV string into an Excel cell value preserving leading zeros & dates."""
    if raw == "":
        return None, None
    # Guard against active spreadsheet formulas in untrusted CSV input
    if raw[0] in _FORMULA_PREFIXES and not (_INT_RE.match(raw) or _FLOAT_RE.match(raw)):
        return f"'{raw}", "@"
    # Preserve identifiers with leading zeros (e.g., ZIP codes, SKUs: "00123")
    if _LEADING_ZERO_RE.match(raw):
        return raw, "@"
    if _ISO_DATETIME_RE.match(raw):
        try:
            return datetime.fromisoformat(raw.replace(" ", "T")), "yyyy-mm-dd hh:mm:ss"
        except ValueError:
            pass
    if _ISO_DATE_RE.match(raw):
        try:
            return date.fromisoformat(raw), "yyyy-mm-dd"
        except ValueError:
            pass
    if _INT_RE.match(raw) and len(raw.lstrip("-")) <= 15:
        return int(raw), None
    if _FLOAT_RE.match(raw):
        try:
            return float(raw), None
        except ValueError:
            pass
    return raw, None


def _select_sheet_names(
    available: list[str],
    sheet_selector: str | None,
) -> list[str]:
    if sheet_selector is None or not sheet_selector.strip():
        return available
    target = sheet_selector.strip()
    if target in available:
        return [target]
    if target.isdigit():
        idx = int(target)
        if 1 <= idx <= len(available):
            return [available[idx - 1]]
    raise ValidationError(
        f"Worksheet '{target}' not found. Available sheets: {', '.join(available[:10])}.",
        code="VALIDATION_ERROR",
    )


_XML_FORMULA_RE = re.compile(rb"<(?:[A-Za-z0-9_]+:)?f(?:\s|>)")


def _xlsx_has_formulas(file_bytes: bytes) -> bool:
    """Fast streamed ZIP XML scan checking whether any worksheet defines a formula."""
    try:
        with zipfile.ZipFile(BytesIO(file_bytes)) as zf:
            for name in zf.namelist():
                if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                    with zf.open(name) as entry:
                        carry = b""
                        while True:
                            chunk = entry.read(65536)
                            if not chunk:
                                break
                            window = carry + chunk
                            if _XML_FORMULA_RE.search(window):
                                return True
                            carry = window[-64:]
    except Exception:
        return True
    return False


def _read_xlsx_sheets(
    file_bytes: bytes,
    *,
    sheet_selector: str | None = None,
    formula_mode: str = "values",
) -> tuple[dict[str, list[list[Any]]], bool]:
    """Read XLSX worksheets in streaming read_only mode enforcing resource caps."""
    data_only = formula_mode != "formulas"
    missing_formula_cache = False
    wb_values = openpyxl.load_workbook(
        BytesIO(file_bytes), read_only=True, data_only=data_only
    )
    wb_formulas = None
    try:
        sheet_names = list(wb_values.sheetnames)
        if len(sheet_names) > settings.max_spreadsheet_sheets:
            raise ValidationError(
                f"Workbook exceeds the {settings.max_spreadsheet_sheets}-sheet limit.",
                code="VALIDATION_ERROR",
            )
        selected = _select_sheet_names(sheet_names, sheet_selector)
        if data_only and _xlsx_has_formulas(file_bytes):
            wb_formulas = openpyxl.load_workbook(
                BytesIO(file_bytes), read_only=True, data_only=False
            )

        out: dict[str, list[list[Any]]] = {}
        total_rows = 0
        total_cells = 0
        for name in selected:
            check_deadline("Spreadsheet parsing timed out.")
            ws = wb_values[name]
            ws_f = wb_formulas[name] if wb_formulas is not None else None
            rows: list[list[Any]] = []
            max_cols = 0
            iter_f = ws_f.iter_rows(values_only=True) if ws_f is not None else None
            for row in ws.iter_rows(values_only=True):
                total_rows += 1
                if total_rows > settings.max_spreadsheet_rows:
                    raise ValidationError(
                        f"Spreadsheet exceeds the {settings.max_spreadsheet_rows}-row limit.",
                        code="VALIDATION_ERROR",
                    )
                if len(row) > settings.max_spreadsheet_cols:
                    raise ValidationError(
                        f"Spreadsheet exceeds the {settings.max_spreadsheet_cols}-column limit.",
                        code="VALIDATION_ERROR",
                    )
                total_cells += len(row)
                if total_cells > settings.max_spreadsheet_cells:
                    raise ValidationError(
                        f"Spreadsheet exceeds the {settings.max_spreadsheet_cells}-cell limit.",
                        code="VALIDATION_ERROR",
                    )
                f_row = next(iter_f, ()) if iter_f is not None else ()
                if data_only and not missing_formula_cache and f_row:
                    for v_cell, f_cell in zip(row, f_row):
                        if (
                            v_cell is None
                            and isinstance(f_cell, str)
                            and f_cell.startswith("=")
                        ):
                            missing_formula_cache = True
                serialized = [_serialize_cell_value(cell) for cell in row]
                max_cols = max(max_cols, len(serialized))
                rows.append(serialized)
            # Pad rows uniformly up to max_cols
            normalized_rows = [r + [None] * (max_cols - len(r)) for r in rows]
            out[name] = normalized_rows
        return out, missing_formula_cache
    finally:
        wb_values.close()
        if wb_formulas is not None:
            wb_formulas.close()


def _read_csv_rows(
    file_bytes: bytes, *, delimiter: str | None = None
) -> list[list[str]]:
    text = file_bytes.decode("utf-8-sig", errors="replace")
    delim = delimiter if delimiter is not None else sniff_csv_delimiter(text)
    reader = csv.reader(StringIO(text, newline=""), delimiter=delim)
    rows: list[list[str]] = []
    max_cols = 0
    for row in reader:
        check_deadline("CSV parsing timed out.")
        if len(rows) + 1 > settings.max_spreadsheet_rows:
            raise ValidationError(
                f"CSV exceeds the {settings.max_spreadsheet_rows}-row limit.",
                code="VALIDATION_ERROR",
            )
        if len(row) > settings.max_spreadsheet_cols:
            raise ValidationError(
                f"CSV exceeds the {settings.max_spreadsheet_cols}-column limit.",
                code="VALIDATION_ERROR",
            )
        max_cols = max(max_cols, len(row))
        rows.append(row)
    return [r + [""] * (max_cols - len(r)) for r in rows]


def _rows_to_csv_bytes(rows: list[list[Any]], *, delimiter: str = ",") -> bytes:
    out = StringIO()
    writer = csv.writer(out, delimiter=delimiter, lineterminator="\n")
    for row in rows:
        writer.writerow([_format_csv_cell(cell) for cell in row])
    return out.getvalue().encode("utf-8")


def _rows_to_records(rows: list[list[Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    header_raw = rows[0]
    headers: list[str] = []
    seen: dict[str, int] = {}
    for idx, cell in enumerate(header_raw, 1):
        name = (
            str(cell).strip()
            if cell is not None and str(cell).strip()
            else f"column_{idx}"
        )
        count = seen.get(name, 0) + 1
        seen[name] = count
        headers.append(name if count == 1 else f"{name}_{count}")
    records: list[dict[str, Any]] = []
    for row in rows[1:]:
        records.append(
            {
                headers[i]: (row[i] if i < len(row) else None)
                for i in range(len(headers))
            }
        )
    return records


def _sheets_to_xlsx_bytes(sheets: dict[str, list[list[Any]]]) -> bytes:
    if len(sheets) > settings.max_spreadsheet_sheets:
        raise ValidationError(
            f"Workbook exceeds the {settings.max_spreadsheet_sheets}-sheet limit.",
            code="VALIDATION_ERROR",
        )
    wb = openpyxl.Workbook()
    default_ws = wb.active
    first = True
    used_titles: set[str] = set()
    total_rows = 0

    for raw_title, rows in sheets.items():
        base_title = sanitize_sheet_title(raw_title)
        title = base_title
        suffix = 2
        while title.casefold() in used_titles:
            tail = f"_{suffix}"
            title = f"{base_title[: 31 - len(tail)]}{tail}"
            suffix += 1
        used_titles.add(title.casefold())

        if first:
            ws = default_ws
            ws.title = title
            first = False
        else:
            ws = wb.create_sheet(title=title)

        max_widths: dict[int, int] = {}
        for row in rows:
            total_rows += 1
            if total_rows > settings.max_spreadsheet_rows:
                raise ValidationError(
                    f"Spreadsheet exceeds the {settings.max_spreadsheet_rows}-row limit.",
                    code="VALIDATION_ERROR",
                )
            if len(row) > settings.max_spreadsheet_cols:
                raise ValidationError(
                    f"Spreadsheet exceeds the {settings.max_spreadsheet_cols}-column limit.",
                    code="VALIDATION_ERROR",
                )
            out_row: list[Any] = []
            num_formats: list[tuple[int, str]] = []
            for col_idx, cell_val in enumerate(row, 1):
                if isinstance(cell_val, str):
                    parsed, num_fmt = _parse_text_cell_to_excel(cell_val)
                    out_row.append(parsed)
                    if num_fmt is not None:
                        num_formats.append((col_idx, num_fmt))
                    display_len = len(str(parsed)) if parsed is not None else 0
                elif (
                    isinstance(cell_val, (datetime, date, int, float, bool))
                    or cell_val is None
                ):
                    out_row.append(cell_val)
                    display_len = len(str(cell_val)) if cell_val is not None else 0
                else:
                    text = json.dumps(cell_val, ensure_ascii=False)
                    out_row.append(text)
                    display_len = len(text)
                max_widths[col_idx] = min(
                    40, max(max_widths.get(col_idx, 8), display_len + 2)
                )
            ws.append(out_row)
            r_idx = ws.max_row
            for col_idx, num_fmt in num_formats:
                cell = ws.cell(row=r_idx, column=col_idx)
                cell.number_format = num_fmt
                if num_fmt == "@":
                    cell.data_type = "s"

        for col_idx, width in max_widths.items():
            ws.column_dimensions[get_column_letter(col_idx)].width = width

    buf = BytesIO()
    wb.save(buf)
    wb.close()
    return buf.getvalue()


def _parse_json_to_sheets(file_bytes: bytes) -> dict[str, list[list[Any]]]:
    data = json.loads(file_bytes.decode("utf-8-sig"))

    def _convert_records(records: list[Any]) -> list[list[Any]]:
        if not records:
            return []
        if all(isinstance(r, dict) for r in records):
            headers: list[str] = []
            seen: set[str] = set()
            for rec in records:
                for k in rec.keys():
                    ks = str(k)
                    if ks not in seen:
                        seen.add(ks)
                        headers.append(ks)
            rows: list[list[Any]] = [headers]
            for rec in records:
                rows.append([rec.get(h) for h in headers])
            return rows
        if all(isinstance(r, list) for r in records):
            return [list(r) for r in records]
        raise ValidationError(
            "JSON must be an array of objects, array of row arrays, or an object mapping sheet names to tabular arrays.",
            code="VALIDATION_ERROR",
        )

    if isinstance(data, list):
        return {"Sheet1": _convert_records(data)}
    if isinstance(data, dict):
        sheets: dict[str, list[list[Any]]] = {}
        for k, v in data.items():
            if not isinstance(v, list):
                raise ValidationError(
                    "Top-level JSON object values must be tabular arrays of objects or rows.",
                    code="VALIDATION_ERROR",
                )
            sheets[str(k)] = _convert_records(v)
        if not sheets:
            raise ValidationError(
                "JSON object contains no sheets.", code="VALIDATION_ERROR"
            )
        return sheets
    raise ValidationError(
        "Unsupported JSON structure for XLSX conversion. Expected tabular JSON array or sheet object.",
        code="VALIDATION_ERROR",
    )


def _sheets_to_pdf_bytes(sheets: dict[str, list[list[Any]]]) -> bytes:
    """Render tabular sheets into a landscape/portrait PDF via ReportLab Platypus."""
    max_cols = max(
        (max((len(r) for r in rows), default=1) for rows in sheets.values()), default=1
    )
    page_size = landscape(letter) if max_cols > 6 else letter
    buf = BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=page_size,
        leftMargin=28,
        rightMargin=28,
        topMargin=32,
        bottomMargin=32,
    )
    styles = getSampleStyleSheet()
    unicode_font = register_unicode_font()
    sample_text = " ".join(
        str(c)
        for rows in sheets.values()
        for r in rows[:25]
        for c in r
        if c is not None
    )
    deva_font = register_devanagari_font() if contains_devanagari(sample_text) else None

    heading_style = styles["Heading2"].clone("SheetHeading")
    heading_style.fontName = unicode_font
    heading_style.fontSize = 11
    cell_style = styles["Normal"].clone("SheetCell")
    cell_style.fontName = unicode_font
    cell_style.fontSize = 7 if max_cols > 8 else 8
    cell_style.leading = cell_style.fontSize + 2

    def _pick_font(text: str) -> str:
        if deva_font and contains_devanagari(text):
            return deva_font
        return unicode_font

    story: list[Any] = []
    usable_w = page_size[0] - 56
    pdf_row_cap = 2000
    truncated = False

    for sheet_name, rows in sheets.items():
        check_deadline("Spreadsheet PDF rendering timed out.")
        story.append(Paragraph(_escape_xml(sheet_name), heading_style))
        story.append(Spacer(1, 6))
        if not rows:
            story.append(Paragraph("(empty sheet)", cell_style))
            story.append(Spacer(1, 10))
            continue
        display_rows = rows[:pdf_row_cap]
        if len(rows) > pdf_row_cap:
            truncated = True
        col_count = max(1, max(len(r) for r in display_rows))
        max_pdf_cols = 20
        if col_count > max_pdf_cols:
            col_count = max_pdf_cols
            truncated = True
        col_w = usable_w / col_count
        table_data: list[list[Any]] = []
        for r in display_rows:
            row_cells: list[Any] = []
            for c_idx in range(col_count):
                val = r[c_idx] if c_idx < len(r) else None
                txt = "" if val is None else str(val)
                if len(txt) > 300:
                    txt = txt[:297] + "..."
                f_name = _pick_font(txt)
                if f_name != cell_style.fontName:
                    custom = cell_style.clone(f"SheetCell_{f_name}")
                    custom.fontName = f_name
                    row_cells.append(Paragraph(_escape_xml(txt), custom))
                else:
                    row_cells.append(Paragraph(_escape_xml(txt), cell_style))
            table_data.append(row_cells)

        tbl = Table(table_data, colWidths=[col_w] * col_count, repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#e2e8f0")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.HexColor("#0f172a")),
                    ("GRID", (0, 0), (-1, -1), 0.35, colors.HexColor("#cbd5e1")),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 4),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        story.append(tbl)
        story.append(Spacer(1, 14))

    if truncated:
        add_conversion_warning(
            "SPREADSHEET_PDF_TRUNCATED",
            "Large spreadsheet was capped to 2000 rows / 20 columns per sheet for PDF rendering.",
            editable=True,
            fallback_used=False,
        )

    doc.build(story)
    return buf.getvalue()


def _escape_xml(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def xlsx_to_csv(
    file_bytes: bytes,
    base_name: str,
    *,
    sheet: str | None = None,
    delimiter: str | None = None,
    formula_mode: str = "values",
) -> tuple[bytes, str, str]:
    """Convert XLSX to CSV (single CSV or ZIP when multiple worksheets exported)."""
    delim = delimiter if delimiter is not None else ","
    sheets, missing_cache = _read_xlsx_sheets(
        file_bytes, sheet_selector=sheet, formula_mode=formula_mode
    )
    if missing_cache:
        add_conversion_warning(
            "XLSX_FORMULA_UNCACHED",
            "Some formulas lacked cached values and exported as blank cells. Choose formula mode='formulas' to export formula text.",
            editable=True,
            fallback_used=False,
        )
    if len(sheets) == 1:
        _, rows = next(iter(sheets.items()))
        return _rows_to_csv_bytes(rows, delimiter=delim), f"{base_name}.csv", MIME_CSV

    used_names: set[str] = set()
    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for s_name, rows in sheets.items():
            entry = unique_filename(
                f"{base_name}_{s_name}.csv",
                used_names,
                fallback="sheet.csv",
                reserved=(),
                allow_unicode=True,
            )
            zf.writestr(entry, _rows_to_csv_bytes(rows, delimiter=delim))
    add_conversion_warning(
        "XLSX_MULTI_SHEET_ZIP",
        f"Workbook has {len(sheets)} worksheets; exported as a ZIP archive of CSV files.",
        editable=True,
        fallback_used=False,
    )
    return zip_buf.getvalue(), f"{base_name}_csvs.zip", "application/zip"


def csv_to_xlsx(
    file_bytes: bytes,
    base_name: str,
    *,
    delimiter: str | None = None,
) -> tuple[bytes, str, str]:
    """Convert UTF-8 CSV to XLSX preserving leading zeros, numbers, and ISO dates."""
    rows = _read_csv_rows(file_bytes, delimiter=delimiter)
    data = _sheets_to_xlsx_bytes({"Sheet1": rows})
    return data, f"{base_name}.xlsx", MIME_XLSX


def xlsx_to_json(
    file_bytes: bytes,
    base_name: str,
    *,
    sheet: str | None = None,
    formula_mode: str = "values",
) -> tuple[bytes, str, str]:
    """Convert XLSX to structured JSON (single sheet list or multi-sheet object)."""
    sheets, missing_cache = _read_xlsx_sheets(
        file_bytes, sheet_selector=sheet, formula_mode=formula_mode
    )
    if missing_cache:
        add_conversion_warning(
            "XLSX_FORMULA_UNCACHED",
            "Some formulas lacked cached values and exported as null.",
            editable=True,
            fallback_used=False,
        )
    if len(sheets) == 1:
        _, rows = next(iter(sheets.items()))
        payload: Any = _rows_to_records(rows)
    else:
        payload = {name: _rows_to_records(rows) for name, rows in sheets.items()}
    return (
        json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8"),
        f"{base_name}.json",
        MIME_JSON,
    )


def json_to_xlsx(file_bytes: bytes, base_name: str) -> tuple[bytes, str, str]:
    """Convert supported tabular JSON structures into an XLSX workbook."""
    sheets = _parse_json_to_sheets(file_bytes)
    data = _sheets_to_xlsx_bytes(sheets)
    return data, f"{base_name}.xlsx", MIME_XLSX


def xlsx_to_pdf(
    file_bytes: bytes,
    base_name: str,
    *,
    sheet: str | None = None,
    formula_mode: str = "values",
) -> tuple[bytes, str, str]:
    """Render XLSX sheets into a paginated ReportLab PDF."""
    sheets, missing_cache = _read_xlsx_sheets(
        file_bytes, sheet_selector=sheet, formula_mode=formula_mode
    )
    if missing_cache:
        add_conversion_warning(
            "XLSX_FORMULA_UNCACHED",
            "Some formulas lacked cached values and rendered blank in PDF.",
            editable=True,
            fallback_used=False,
        )
    return _sheets_to_pdf_bytes(sheets), f"{base_name}.pdf", MIME_PDF


def csv_to_pdf(
    file_bytes: bytes,
    base_name: str,
    *,
    delimiter: str | None = None,
) -> tuple[bytes, str, str]:
    """Render CSV data into a paginated ReportLab PDF."""
    rows = _read_csv_rows(file_bytes, delimiter=delimiter)
    return (
        _sheets_to_pdf_bytes({base_name or "CSV": rows}),
        f"{base_name}.pdf",
        MIME_PDF,
    )


def csv_to_json(
    file_bytes: bytes,
    base_name: str,
    *,
    delimiter: str | None = None,
) -> tuple[bytes, str, str]:
    """Convert UTF-8 CSV rows into a JSON array of objects using the header row."""
    rows = _read_csv_rows(file_bytes, delimiter=delimiter)
    records = _rows_to_records(rows)
    return (
        json.dumps(records, indent=2, ensure_ascii=False).encode("utf-8"),
        f"{base_name}.json",
        MIME_JSON,
    )


def json_to_csv(
    file_bytes: bytes,
    base_name: str,
    *,
    delimiter: str | None = None,
) -> tuple[bytes, str, str]:
    """Convert tabular JSON to UTF-8 CSV (or ZIP of CSVs for multi-sheet objects)."""
    delim = delimiter if delimiter is not None else ","
    sheets = _parse_json_to_sheets(file_bytes)
    if len(sheets) == 1:
        _, rows = next(iter(sheets.items()))
        return _rows_to_csv_bytes(rows, delimiter=delim), f"{base_name}.csv", MIME_CSV

    used_names: set[str] = set()
    zip_buf = BytesIO()
    with zipfile.ZipFile(zip_buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for s_name, rows in sheets.items():
            entry = unique_filename(
                f"{base_name}_{s_name}.csv",
                used_names,
                fallback="sheet.csv",
                reserved=(),
                allow_unicode=True,
            )
            zf.writestr(entry, _rows_to_csv_bytes(rows, delimiter=delim))
    add_conversion_warning(
        "JSON_MULTI_SHEET_ZIP",
        f"JSON object defines {len(sheets)} tables; exported as a ZIP archive of CSV files.",
        editable=True,
        fallback_used=False,
    )
    return zip_buf.getvalue(), f"{base_name}_csvs.zip", "application/zip"


def json_to_pdf(file_bytes: bytes, base_name: str) -> tuple[bytes, str, str]:
    """Render tabular JSON data into a paginated ReportLab PDF table."""
    sheets = _parse_json_to_sheets(file_bytes)
    return _sheets_to_pdf_bytes(sheets), f"{base_name}.pdf", MIME_PDF


def json_to_txt(file_bytes: bytes, base_name: str) -> tuple[bytes, str, str]:
    """Format valid UTF-8 JSON cleanly as indented plain text."""
    parsed = json.loads(file_bytes.decode("utf-8-sig"))
    pretty = json.dumps(parsed, indent=2, ensure_ascii=False) + "\n"
    return pretty.encode("utf-8"), f"{base_name}.txt", "text/plain; charset=utf-8"
