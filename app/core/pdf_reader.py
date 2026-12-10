"""Чтение таблиц текстовых PDF с продолжениями на следующих страницах."""
from app.core.date_parser import parse_date
from app.core.grid import GridSheet
from app.core.models import AnalysisResult, SheetResult
from app.core.money import amount
from app.core.reader import find_columns, normalized_text, process_sheet, table_headers
from app.core.reconcile import is_turnover_label


def _is_turnover(row, debit, credit):
    return any(is_turnover_label(normalized_text(value)) for value in row[:min(debit, credit) - 1])


def _continuation(rows, date, debit, credit):
    if any(max(debit, credit, date or 0) > len(row) for row in rows):
        return []
    accepted = []
    for row in rows:
        financial = amount(row[debit - 1]) is not None or amount(row[credit - 1]) is not None
        dated = date is not None and parse_date(row[date - 1]) is not None
        if financial and (dated or _is_turnover(row, debit, credit)):
            accepted.append(row)
    return accepted


def _closed_by_turnover(rows, debit, credit):
    for row in reversed(rows):
        if len(row) >= max(debit, credit) and (amount(row[debit - 1]) is not None
                                            or amount(row[credit - 1]) is not None):
            return _is_turnover(row, debit, credit)
    return False


def parse_pdf_file(filepath: str) -> AnalysisResult:
    result = AnalysisResult(filepath=filepath)
    active = None
    try:
        import pdfplumber

        with pdfplumber.open(filepath) as pdf:
            for number, page in enumerate(pdf.pages):
                for table in sorted(page.find_tables(), key=lambda item: (item.bbox[1], item.bbox[0])):
                    rows = [[value.strip() if isinstance(value, str) else value for value in row]
                            for row in table.extract()]
                    grid = GridSheet(rows)
                    headers = table_headers(grid)
                    if any(not header[3] for header in headers):
                        if active is not None:
                            _finish(result, active[0])
                        _, date, debit, credit = find_columns(grid)
                        active = rows, table.bbox, grid.max_column, number, date, debit, credit
                        continue

                    if active is None or headers:
                        continue
                    combined, box, columns, last_page, date, debit, credit = active
                    if (number - last_page > 1 or grid.max_column != columns
                            or abs(box[0] - table.bbox[0]) > 12 or abs(box[2] - table.bbox[2]) > 12
                            or (number == last_page and table.bbox[1] - box[3] > 24)
                            or _closed_by_turnover(combined, debit, credit)):
                        continue
                    continuation = _continuation(rows, date, debit, credit)
                    if continuation:
                        combined.extend(continuation)
                        active = combined, table.bbox, columns, number, date, debit, credit

        if active is not None:
            _finish(result, active[0])
    except Exception as error:
        return AnalysisResult(filepath=filepath, error=f"Не удалось прочитать PDF: {error}")

    if not result.sheets:
        result.sheets.append(SheetResult(
            sheet_name="PDF", error="Таблица операций не найдена. Для сканов требуется распознавание текста.",
        ))
    return result


def _finish(result, rows):
    title = f"Таблица PDF {len(result.sheets) + 1}"
    result.sheets.append(process_sheet(GridSheet(rows, title=title)))
