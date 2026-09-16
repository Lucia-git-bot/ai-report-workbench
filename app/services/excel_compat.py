"""Shared XLS/XLSX validation and read-only workbook compatibility."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import xlrd
from openpyxl import Workbook, load_workbook


SUPPORTED_EXCEL_SUFFIXES = frozenset({".xls", ".xlsx"})
UNSUPPORTED_EXCEL_MESSAGE = "仅支持 XLS / XLSX Excel 文件。"
UNREADABLE_EXCEL_MESSAGE = (
    "无法读取Excel文件，请确认文件未损坏、未加密，且为有效的 XLS/XLSX 文件。"
)


class ExcelCompatibilityError(Exception):
    """An uploaded workbook is unsupported or cannot be parsed safely."""


def excel_suffix(source: str | Path | object) -> str:
    name = getattr(source, "name", source)
    return Path(str(name)).suffix.lower()


def is_supported_excel(source: str | Path | object) -> bool:
    return excel_suffix(source) in SUPPORTED_EXCEL_SUFFIXES


def require_supported_excel(source: str | Path | object) -> str:
    suffix = excel_suffix(source)
    if suffix not in SUPPORTED_EXCEL_SUFFIXES:
        raise ExcelCompatibilityError(UNSUPPORTED_EXCEL_MESSAGE)
    return suffix


def _xls_cell_value(book: xlrd.book.Book, cell: xlrd.sheet.Cell) -> Any:
    if cell.ctype in {xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK}:
        return None
    if cell.ctype == xlrd.XL_CELL_DATE:
        return xlrd.xldate_as_datetime(cell.value, book.datemode)
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return bool(cell.value)
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERROR!")
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        number = float(cell.value)
        return int(number) if number.is_integer() else number
    return cell.value


def _load_xls(source: str | Path | object) -> Workbook:
    if isinstance(source, (str, Path)):
        book = xlrd.open_workbook(filename=str(source), on_demand=True)
    else:
        position = source.tell() if hasattr(source, "tell") else None
        contents = source.read()
        if position is not None and hasattr(source, "seek"):
            source.seek(position)
        book = xlrd.open_workbook(file_contents=contents, on_demand=True)
    workbook = Workbook()
    workbook.remove(workbook.active)
    try:
        for source_sheet in book.sheets():
            sheet = workbook.create_sheet(source_sheet.name)
            for row_index in range(source_sheet.nrows):
                for column_index in range(source_sheet.ncols):
                    value = _xls_cell_value(
                        book, source_sheet.cell(row_index, column_index)
                    )
                    if value is not None:
                        sheet.cell(row=row_index + 1, column=column_index + 1, value=value)
            for row_low, row_high, column_low, column_high in source_sheet.merged_cells:
                sheet.merge_cells(
                    start_row=row_low + 1,
                    end_row=row_high,
                    start_column=column_low + 1,
                    end_column=column_high,
                )
    finally:
        book.release_resources()
    return workbook


def load_excel_workbook(
    source: str | Path | object,
    *,
    read_only: bool = True,
    data_only: bool = True,
):
    """Return an openpyxl-compatible workbook for either XLSX or legacy XLS."""

    suffix = require_supported_excel(source)
    try:
        if suffix == ".xlsx":
            return load_workbook(source, read_only=read_only, data_only=data_only)
        return _load_xls(source)
    except ExcelCompatibilityError:
        raise
    except Exception as exc:
        raise ExcelCompatibilityError(UNREADABLE_EXCEL_MESSAGE) from exc


__all__ = [
    "ExcelCompatibilityError",
    "SUPPORTED_EXCEL_SUFFIXES",
    "UNREADABLE_EXCEL_MESSAGE",
    "UNSUPPORTED_EXCEL_MESSAGE",
    "excel_suffix",
    "is_supported_excel",
    "load_excel_workbook",
    "require_supported_excel",
]
