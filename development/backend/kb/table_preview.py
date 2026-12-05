import csv
import io
import re
from contextlib import contextmanager
from decimal import Decimal
from itertools import islice
from pathlib import Path

from fastapi import HTTPException, Query
from openpyxl import load_workbook
from openpyxl.utils.cell import get_column_letter

from kb.models import Version
from kb.parsing import read_local_text

DISPLAY_COLUMNS = 40
PAGE_SIZE = 30
STATISTICS_ROWS = 100_000


@contextmanager
def read_rows(path, sheet_name):
    if path.suffix.lower() == ".csv":
        yield ["CSV"], "CSV", csv.reader(io.StringIO(read_local_text(path)))
        return
    workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    try:
        sheets = workbook.sheetnames
        selected = sheet_name or sheets[0]
        if selected not in sheets:
            raise HTTPException(404, "工作表不存在")
        yield sheets, selected, workbook[selected].iter_rows(max_col=DISPLAY_COLUMNS, values_only=True)
    finally:
        workbook.close()


def label(value):
    return str(value)[:240] if value is not None else ""


def number(value, csv_column):
    if type(value) in (int, float):
        result = Decimal(str(value))
    elif csv_column and isinstance(value, str) and re.fullmatch(r"[+-]?(?:\d{1,36}(?:\.\d{0,30})?|\.\d{1,30})", value.strip()):
        result = Decimal(value.strip())
    else:
        return None
    return result if result.is_finite() else None


def statistics(rows, column, csv_column):
    count = scanned = blanks = non_numeric = 0
    total = Decimal(0)
    low = high = None
    for row in islice(rows, STATISTICS_ROWS):
        scanned += 1
        value = row[column - 1] if len(row) >= column else None
        if value is None or value == "":
            blanks += 1
            continue
        current = number(value, csv_column)
        if current is None:
            non_numeric += 1
            continue
        count += 1
        total += current
        low = min(low, current) if low is not None else current
        high = max(high, current) if high is not None else current
    return {
        "scanned": scanned, "truncated": next(rows, None) is not None, "numeric": count,
        "blank": blanks, "non_numeric": non_numeric, "sum": str(total) if count else None,
        "mean": str(total / count) if count else None,
        "min": str(low) if count else None, "max": str(high) if count else None,
    }


def install_table_preview(app, factory, storage):
    @app.get("/api/versions/{version_id}/table")
    def table(version_id: str, sheet: str = Query("", max_length=80),
              page: int = Query(1, ge=1, le=10000), column: int | None = Query(None, ge=1, le=DISPLAY_COLUMNS)):
        with factory() as session:
            version = session.get(Version, version_id)
            if not version or Path(version.path).suffix.lower() not in {".xlsx", ".csv"}:
                raise HTTPException(404, "此版本没有可统计的表格")
            path = storage.resolve(version.path)
        with read_rows(path, sheet) as (sheets, selected, rows):
            header = tuple(next(rows, ()))[:DISPLAY_COLUMNS]
            if column is not None:
                return statistics(rows, column, path.suffix.lower() == ".csv")
            displayed = list(islice(rows, (page - 1) * PAGE_SIZE, page * PAGE_SIZE + 1))
            width = max((index + 1 for row in [header, *displayed] for index, cell in enumerate(row[:DISPLAY_COLUMNS])
                         if cell is not None and cell != ""), default=0)
            return {"sheet": selected, "sheets": sheets, "page": page, "has_more": len(displayed) > PAGE_SIZE,
                    "headers": [label(header[index] if index < len(header) else None) or get_column_letter(index + 1)
                                for index in range(width)],
                    "rows": [[label(row[index] if index < len(row) else None) for index in range(width)] for row in displayed[:PAGE_SIZE]]}
