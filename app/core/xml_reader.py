"""Чтение таблиц выписок SpreadsheetML."""
from pathlib import Path
import re
from xml.etree import ElementTree

from app.core.grid import GridSheet
from app.core.models import AnalysisResult, SheetResult
from app.core.reader import process_sheet


_NS = "urn:schemas-microsoft-com:office:spreadsheet"
_NAMESPACES = {
    "ss": _NS,
    "x": "urn:schemas-microsoft-com:office:excel",
    "o": "urn:schemas-microsoft-com:office:office",
    "html": "http://www.w3.org/TR/REC-html40",
    "dt": "urn:schemas-microsoft-com:datatypes",
}
_DECLARATION = re.compile(r"^\s*<\?xml[^>]+\?>")
_ENCODING = re.compile(rb'<\?xml[^>]*encoding\s*=\s*[\'"]([\w.-]+)', re.IGNORECASE)
_PREFIX = re.compile(r"(?:</?|\s)([A-Za-z_][\w.-]*):[A-Za-z_][\w.-]*(?:\s|=|/?>)")
_INVALID_CHARS = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
_BARE_AMPERSAND = re.compile(r"&(?!amp;|lt;|gt;|quot;|apos;|#\d+;|#x[0-9a-fA-F]+;)")


def _xml_root(raw):
    try:
        return ElementTree.fromstring(raw)
    except (ElementTree.ParseError, LookupError, ValueError):
        declaration = _ENCODING.search(raw[:256])
        encoding = declaration[1].decode("ascii") if declaration else "utf-8-sig"
        try:
            text = raw.decode(encoding).lstrip("\ufeff")
        except UnicodeDecodeError:
            if declaration:
                raise
            text = raw.decode("windows-1251")
        text = _DECLARATION.sub("", text, count=1)
        declared = set(re.findall(r"\bxmlns:([A-Za-z_][\w.-]*)\s*=", text))
        missing = (set(_PREFIX.findall(text)) - declared) & _NAMESPACES.keys()
        additions = "".join(f' xmlns:{name}="{_NAMESPACES[name]}"' for name in sorted(missing))
        text = re.sub(r"(<(?:[\w.-]+:)?Workbook)(?=\s|>)",
                      lambda match: match[1] + additions, text, count=1)
        text = _BARE_AMPERSAND.sub("&amp;", _INVALID_CHARS.sub("", text))
        return ElementTree.fromstring(text)


def _children(element, tag):
    return [child for child in element if child.tag in (tag, f"{{{_NS}}}{tag}")]


def _attribute(element, name, default=None):
    return element.get(f"{{{_NS}}}{name}", element.get(name, default))


def _grid(table):
    for row in _children(table, "Row"):
        cells = []
        for cell in _children(row, "Cell"):
            column = int(_attribute(cell, "Index", len(cells) + 1))
            span = int(_attribute(cell, "MergeAcross", 0))
            if column <= len(cells) or span < 0 or column + span > 16384:
                raise ValueError("некорректная позиция ячейки SpreadsheetML")
            cells.extend([None] * (column - len(cells) - 1))
            data = _children(cell, "Data")
            cells.append("".join(data[0].itertext()).strip() if data else None)
            cells.extend([None] * span)
        yield cells


def parse_xml_file(filepath: str) -> AnalysisResult:
    result = AnalysisResult(filepath=filepath)
    try:
        root = _xml_root(Path(filepath).read_bytes())
        for worksheet in _children(root, "Worksheet"):
            title = _attribute(worksheet, "Name", Path(filepath).stem)
            tables = _children(worksheet, "Table")
            for number, table in enumerate(tables, start=1):
                name = title if len(tables) == 1 else f"{title} · {number}"
                result.sheets.append(process_sheet(GridSheet(list(_grid(table)), title=name)))
    except (OSError, ElementTree.ParseError, ValueError, LookupError) as error:
        return AnalysisResult(filepath=filepath, error=f"Не удалось прочитать XML: {error}")

    if not result.sheets:
        result.sheets.append(SheetResult(sheet_name="XML", error="Таблицы SpreadsheetML не найдены"))
    return result
