"""XLSX, CSV and DOCX. These formats have no fixed pages or coordinates; they are split into logical
pages (a sheet, a block of rows, a block of paragraphs) and their tables are kept cell by cell."""

import csv
import io
from decimal import Decimal

import docx
import openpyxl
from docx.table import Table
from docx.text.paragraph import Paragraph

from app.core.config import Settings
from app.core.errors import ParseError
from app.documents.parsers.common import ParsedPage, ParsedTable, Parser


def _fmt(v: object) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return format(Decimal(repr(v)).normalize(), "f")
    return str(v).strip()


def _rows_text(rows: list[list[str]]) -> str:
    return "\n".join("\t".join(r).rstrip() for r in rows)


class XlsxParser(Parser):
    def __init__(self, path: str, settings: Settings):
        self.settings = settings
        try:
            self.wb = openpyxl.load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:  # noqa: BLE001
            raise ParseError(f"Cannot open workbook: {exc}") from exc
        self.sheets = self.wb.sheetnames
        self.page_count = len(self.sheets)

    def close(self) -> None:
        self.wb.close()

    def parse_page(self, index: int) -> ParsedPage:
        name = self.sheets[index]
        ws = self.wb[name]
        rows: list[list[str]] = []
        cells = 0
        page = ParsedPage(index, "", "openpyxl", printed_label=name)
        for raw in ws.iter_rows(values_only=True):
            row = [_fmt(v) for v in raw]
            while row and row[-1] == "":
                row.pop()
            cells += len(row)
            if cells > self.settings.spreadsheet_max_cells:
                page.warnings.append(f"Sheet truncated after {self.settings.spreadsheet_max_cells} cells")
                break
            rows.append(row)
        while rows and not rows[-1]:
            rows.pop()
        width = max((len(r) for r in rows), default=0)
        rows = [r + [""] * (width - len(r)) for r in rows]
        page.text = _rows_text(rows)
        if rows:
            page.tables.append(ParsedTable(rows=rows, method="openpyxl", label=name))
        else:
            page.warnings.append("Sheet is empty")
        if ws.sheet_state != "visible":
            page.warnings.append(f"Sheet is {ws.sheet_state}")
        return page


class CsvParser(Parser):
    def __init__(self, path: str, settings: Settings):
        self.settings = settings
        raw = open(path, "rb").read()  # noqa: SIM115  (size already capped at upload)
        for enc in ("utf-8-sig", "cp1252"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            raise ParseError("CSV is not valid UTF-8 or Windows-1252")
        try:
            dialect = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        self.rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), dialect)]
        per = settings.csv_rows_per_page
        self.page_count = max(1, -(-len(self.rows) // per))

    def parse_page(self, index: int) -> ParsedPage:
        per = self.settings.csv_rows_per_page
        chunk = self.rows[index * per : (index + 1) * per]
        width = max((len(r) for r in chunk), default=0)
        chunk = [r + [""] * (width - len(r)) for r in chunk]
        label = f"rows {index * per + 1}-{index * per + len(chunk)}"
        page = ParsedPage(index, _rows_text(chunk), "csv", printed_label=label)
        if chunk:
            page.tables.append(ParsedTable(rows=chunk, method="csv", label=label))
        return page


class DocxParser(Parser):
    def __init__(self, path: str, settings: Settings):
        self.settings = settings
        try:
            self.doc = docx.Document(path)
        except Exception as exc:  # noqa: BLE001
            raise ParseError(f"Cannot open document: {exc}") from exc
        body = self.doc.element.body
        self.blocks = [c for c in body.iterchildren() if c.tag.endswith(("}p", "}tbl"))]
        per = settings.docx_blocks_per_page
        self.page_count = max(1, -(-len(self.blocks) // per))

    def parse_page(self, index: int) -> ParsedPage:
        per = self.settings.docx_blocks_per_page
        parts: list[str] = []
        tables: list[ParsedTable] = []
        for el in self.blocks[index * per : (index + 1) * per]:
            if el.tag.endswith("}p"):
                text = Paragraph(el, self.doc).text.strip()
                if text:
                    parts.append(text)
            else:
                rows = [[c.text.strip() for c in r.cells] for r in Table(el, self.doc).rows]
                if rows:
                    tables.append(ParsedTable(rows=rows, method="docx"))
                    parts.append(_rows_text(rows))
        return ParsedPage(index, "\n".join(parts), "docx", tables=tables, printed_label=None)
