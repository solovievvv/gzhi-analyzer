"""
Чтение xlsx/xls и извлечение транзакций по листам.

Поддерживаемые форматы:
  - .xlsx, .xlsm  — через openpyxl
  - .xls          — пробуем как xlsx (часто переименованные xlsx),
                    затем через xlrd (настоящий бинарный xls)
"""
from typing import Callable, Optional
import io
import os
import re
from hashlib import sha256
import openpyxl

from app.core.grid import GridSheet
from app.core.models import (
    TransactionRow, SheetResult, AnalysisResult, FolderResult
)
from app.core.money import amount, cents, money_sum
from app.core.reconcile import is_turnover_label
from app.core.filters import is_deposit_transfer
from app.core.date_parser import parse_date
from app.core.deduplicator import deduplicate_folder


# ── Загрузка файла ────────────────────────────────────────────────────────────

def _load_workbook(filepath: str):
    """
    Открывает файл и возвращает openpyxl Workbook.
    Определяет формат по содержимому (сигнатуре), а не по расширению.
    """
    with open(filepath, "rb") as f:
        raw = f.read()

    if not raw:
        raise RuntimeError("файл пустой (0 байт)")

    # PK = ZIP-архив = xlsx/xlsm (даже если расширение .xls)
    if raw[:2] == b"PK":
        return openpyxl.load_workbook(io.BytesIO(raw), data_only=True)

    # D0 CF = OLE2 = настоящий бинарный .xls (BIFF5/8 в OLE-контейнере)
    if raw[:2] == b"\xd0\xcf":
        return _xls_via_xlrd(raw)

    # BOF 0x09xx = старый BIFF без OLE-контейнера (Excel 2.0–4.0).
    # openpyxl такие не открывает, xlrd — читает. CODEPAGE часто нет → cp1251.
    if raw[:1] == b"\x09" and raw[1:2] in (b"\x00", b"\x02", b"\x04", b"\x08"):
        return _xls_via_xlrd(raw, encoding_override="cp1251")

    # Последняя попытка — просто openpyxl
    return openpyxl.load_workbook(io.BytesIO(raw), data_only=True)


def _xls_via_xlrd(raw: bytes, encoding_override: Optional[str] = None):
    """Открывает бинарный/BIFF .xls через xlrd и конвертирует в openpyxl."""
    try:
        import xlrd
    except ImportError:
        raise RuntimeError(
            "Файл в формате .xls (старый Excel). Установите xlrd: pip install xlrd"
        )
    kwargs = {"file_contents": raw}
    if encoding_override:
        kwargs["encoding_override"] = encoding_override
    return _xlrd_to_openpyxl(xlrd.open_workbook(**kwargs))


def _xlrd_to_openpyxl(xls_wb):
    """
    Конвертирует xlrd Workbook в openpyxl Workbook в памяти.
    Сохраняет значения ячеек и имена листов.
    """
    import xlrd
    from datetime import datetime, date as date_type
    from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE

    wb = openpyxl.Workbook()
    wb.remove(wb.active)

    for sheet_idx in range(xls_wb.nsheets):
        xls_ws = xls_wb.sheet_by_index(sheet_idx)
        ws = wb.create_sheet(title=xls_ws.name)

        for r in range(xls_ws.nrows):
            for c in range(xls_ws.ncols):
                cell = xls_ws.cell(r, c)
                ctype = cell.ctype

                if ctype == xlrd.XL_CELL_EMPTY:
                    value = None
                elif ctype == xlrd.XL_CELL_TEXT:
                    value = cell.value
                elif ctype == xlrd.XL_CELL_NUMBER:
                    value = cell.value
                    # Целые числа без дробной части
                    if isinstance(value, float) and value.is_integer():
                        value = int(value)
                elif ctype == xlrd.XL_CELL_DATE:
                    try:
                        tup = xlrd.xldate_as_tuple(cell.value, xls_wb.datemode)
                        value = datetime(*tup) if tup[3:] != (0, 0, 0) else date_type(*tup[:3])
                    except Exception:
                        value = cell.value
                elif ctype == xlrd.XL_CELL_BOOLEAN:
                    value = bool(cell.value)
                else:
                    value = cell.value

                # openpyxl отклоняет управляющие символы — чистим (иначе
                # IllegalCharacterError и весь файл не читается).
                if isinstance(value, str):
                    value = ILLEGAL_CHARACTERS_RE.sub("", value)

                ws.cell(row=r + 1, column=c + 1, value=value)

    return wb


# ── Поиск заголовков ─────────────────────────────────────────────────────────

# Сводная таблица: «Сумма по дебету/кредиту СЧЁТА» (итог по счёту) или «Остаток».
# ВАЖНО: «Сумма по дебету» БЕЗ слова «счёта» — это, наоборот, колонка суммы
# операции в ДЕТАЛЬНОЙ таблице (формат Сбербанка «счёт»), её отбрасывать нельзя.
_SUMMARY_HEADER_RE = re.compile(
    r"сумма\s+по\s+(?:деб\w*|кред\w*)\s+сч[её]т|остаток",
    re.IGNORECASE,
)


def is_summary_header(*texts: str) -> bool:
    """
    True если заголовок относится к СВОДНОЙ таблице («Сумма по … счёта»,
    «Остаток по счёту»), а не к детальной таблице операций («по дебету»/«по кредиту»
    или «Сумма по дебету» без слова «счёта»).
    Используется и для xlsx, и для docx/pdf (общий классификатор таблиц).
    """
    joined = " ".join(t for t in texts if t)
    return bool(_SUMMARY_HEADER_RE.search(joined))


_DEBIT_HEADER = re.compile(r"^(?:(?:сумма\s+)?по\s+)?деб[еи]т(?:[уа]|овый оборот)?(?:\b|$)")
_CREDIT_HEADER = re.compile(r"^(?:(?:сумма\s+)?по\s+)?кредит(?:[уа]|овый оборот)?(?:\b|$)")
_DATE_HEADER = re.compile(r"^дата(?:\b|$)")
_TRANSACTION_DATE = re.compile(r"операц|проводк|списан|зачислен")
_DESCRIPTION_HEADER = re.compile(r"^(?:назначение|содержание|описание|примечание|комментарий)\b")
_DOCUMENT_HEADER = re.compile(r"^(?:[№n]|номер)\s*(?:плат[её]жного\s+)?док(?:умент[а-я]*|[.])?(?:\s|$)")
_ACCOUNT_HEADER = re.compile(r"^(?:расч[её]тный\s+сч[её]т|номер\s+сч[её]та|выписка\s+по\s+сч[её]ту|лицевой\s+сч[её]т|сч[её]т)\b")
_ACCOUNT_NUMBER = re.compile(r"(?<![0-9])[0-9]{20}(?![0-9])")
_OPENING_BALANCE = re.compile(r"^(?:вход\w* остаток|остаток на начало)\b")
_CLOSING_BALANCE = re.compile(r"^(?:исход\w* остаток|остаток на конец)\b")
_STATEMENT_PERIOD = re.compile(
    r"(?:период\s*[:：]?\s*(?:с\s+)?|\bс\s+)(\d{1,2}\.\d{1,2}\.\d{2,4})\s+(?:по|до)\s+(\d{1,2}\.\d{1,2}\.\d{2,4})\b"
)
_SUMMARY_ROW = re.compile(r"^(?:обороты?|итого|всего оборотов|остаток по сч[её]ту)\b")


def normalized_text(value):
    return " ".join(value.lower().split()) if isinstance(value, str) else ""


def table_headers(sheet):
    """Шапки с двумя раздельными колонками оборотов."""
    headers = []
    for row in sheet.iter_rows():
        debit = credit = None
        for cell in row:
            label = normalized_text(cell.value)
            if (label in ("дт", "д-т") or _DEBIT_HEADER.match(label)) and _prefer_amount_header(label, debit):
                debit = cell
            if (label in ("кт", "к-т") or _CREDIT_HEADER.match(label)) and _prefer_amount_header(label, credit):
                credit = cell
        if debit is not None and credit is not None and debit.column != credit.column:
            headers.append((debit.row, debit.column, credit.column,
                            is_summary_header(normalized_text(debit.value), normalized_text(credit.value))))
    blocks = []
    adjacent = []
    for header in headers:
        if adjacent and header[0] > adjacent[-1][0] + 1:
            blocks.append(_choose_adjacent_header(sheet, adjacent, header[0]))
            adjacent = []
        adjacent.append(header)
    if adjacent:
        blocks.append(_choose_adjacent_header(sheet, adjacent, sheet.max_row + 1))
    return blocks


def _prefer_amount_header(label, current):
    return current is None or (label.startswith("сумма") and not normalized_text(current.value).startswith("сумма"))


def _choose_adjacent_header(sheet, headers, next_row):
    if len(headers) == 1:
        return headers[0]
    start = headers[-1][0] + 1
    end = min(start + 16, next_row)

    def score(header):
        row, debit, credit, summary = header
        compatible = 0
        for index in range(start, end):
            values = [_value(sheet, index, col) for col in (debit, credit)]
            amounts = [amount(value) for value in values]
            if any(value is not None and 0 < abs(value) <= 10**12 for value in amounts) and all(
                _is_placeholder(value) or (parsed is not None and abs(parsed) <= 10**12)
                for value, parsed in zip(values, amounts)
            ):
                compatible += 1
        explicit = sum(normalized_text(_value(sheet, row, col)).startswith("сумма") for col in (debit, credit))
        return compatible, explicit, not summary

    return max(headers, key=score)


def _header_columns(sheet, row, debit, credit):
    fields = [None, None, None]
    date_priority = False
    for index in (row, row - 1, row + 1):
        if not 1 <= index <= sheet.max_row:
            continue
        if index != row and any(
            amount(_value(sheet, index, col)) is not None for col in (debit, credit)
        ):
            continue
        for cell in sheet[index]:
            if cell.column in (debit, credit):
                continue
            label = normalized_text(cell.value)
            for i, pattern in enumerate((_DATE_HEADER, _DESCRIPTION_HEADER, _DOCUMENT_HEADER)):
                priority = i == 0 and bool(_TRANSACTION_DATE.search(label))
                if (fields[i] is None or (priority and not date_priority)) and pattern.match(label):
                    fields[i] = cell.column
                    if i == 0:
                        date_priority = priority
    if fields[2] is None and row > 1:
        # В двухстрочной форме ФНС «номер» находится под реквизитами документа.
        parent = ""
        for cell in sheet[row]:
            parent = normalized_text(_value(sheet, row - 1, cell.column)) or parent
            if normalized_text(cell.value) == "номер" and "реквизиты документа" in parent:
                fields[2] = cell.column
    return fields


def _value(sheet, row, col):
    return sheet.cell(row=row, column=col).value if col else None


def _looks_like_date(value):
    return not isinstance(value, str) or bool(re.match(r"^\s*\d{1,4}[.,/\-]\d", value))


def _detect_date_column(sheet, start, end, width, debit, credit):
    counts = {}
    for col in range(1, width + 1):
        if col in (debit, credit):
            continue
        values = [_value(sheet, r, col) for r in range(start, min(end + 1, start + 35))]
        values = [value for value in values if value is not None and value != ""]
        matches = sum(_looks_like_date(value) and parse_date(value) is not None for value in values)
        if matches > len(values) / 2:
            counts[col] = (matches, matches / len(values))
    return max(counts, key=counts.get) if counts else None


def find_columns(sheet) -> tuple[Optional[int], Optional[int], Optional[int], Optional[int]]:
    headers = table_headers(sheet)
    if not headers:
        return None, None, None, None
    row, debit, credit, _ = next((h for h in headers if not h[3]), headers[0])
    date, _, _ = _header_columns(sheet, row, debit, credit)
    if date is None:
        date = _detect_date_column(sheet, row + 1, sheet.max_row, sheet.max_column, debit, credit)
    return row, date, debit, credit


def _is_placeholder(value):
    # Некоторые выгрузки оставляют в пустой колонке суммы десятичный разделитель.
    return value is None or (isinstance(value, str) and value.strip() in ("", "-", "—", "–", ","))


def _is_numbering(sheet, row, width, debit, credit):
    left, right = amount(_value(sheet, row, debit)), amount(_value(sheet, row, credit))
    if left is None or right is None or left == right or min(left, right) < 1 or max(left, right) > max(width, 50):
        return False
    values = [_value(sheet, row, col) for col in range(1, width + 1)]
    values = [amount(value) for value in values if not _is_placeholder(value)]
    return (len(values) > 2 and all(value is not None and value == int(value) for value in values)
            and values == list(range(int(values[0]), int(values[0]) + len(values))))


def _statement_account(sheet, first_header):
    accounts = set()
    for row in range(1, first_header):
        cells = [str(cell.value) if cell.value is not None else "" for cell in sheet[row]]
        compact = " ".join(v.strip() for v in cells if v.strip())
        digits = re.search(r"(?<![0-9] )\b(?:[0-9] ){19}[0-9]\b(?! [0-9]\b)", compact)
        if digits:
            context = " ".join(normalized_text(c.value) for i in range(max(1, row-1), min(first_header, row+3))
                               for c in sheet[i])
            if "счет" in context or "счёт" in context:
                accounts.add(digits.group().replace(" ", ""))
        for i, cell in enumerate(cells):
            if _ACCOUNT_HEADER.match(normalized_text(cell)):
                match = _ACCOUNT_NUMBER.search(cell)
                if match is None:
                    following = next((value for value in cells[i + 1:] if value.strip()), "")
                    match = _ACCOUNT_NUMBER.fullmatch(following.strip())
                if match:
                    accounts.add(match.group())
    return next(iter(accounts)) if len(accounts) == 1 else None


def _statement_end(sheet, first_header):
    dates = set()
    for row in range(1, first_header):
        text = " ".join(normalized_text(cell.value) for cell in sheet[row] if normalized_text(cell.value))
        for cell in sheet[row]:
            if "дата окончания периода" in normalized_text(cell.value) and row > 1:
                end = parse_date(_value(sheet, row - 1, cell.column))
                if end:
                    dates.add(end)
        text = text.replace("/", ".").replace(" г по ", " по ")
        for start, end in _STATEMENT_PERIOD.findall(text):
            start_date, end_date = parse_date(start), parse_date(end)
            if start_date and end_date and start_date <= end_date:
                dates.add(end_date)
    return next(iter(dates)) if len(dates) == 1 else None


def _closing_amount(sheet, row, debit, credit, width):
    for col in range(1, min(debit, credit)):
        label = normalized_text(_value(sheet, row, col))
        if _CLOSING_BALANCE.match(label):
            values = [amount(_value(sheet, row, i)) for i in range(col + 1, width + 1)]
            if ":" in label:
                values.append(amount(label.rsplit(":", 1)[-1]))
            amounts = {cents(value) for value in values if value is not None and abs(value) <= 10**12}
            nonzero = amounts - {0}
            if amounts and len(nonzero) <= 1:
                return next(iter(nonzero), 0)
    return None


def _description(sheet, row, description_col, start_col, width):
    if description_col:
        value = _value(sheet, row, description_col)
        return str(value).strip() if value is not None else ""
    return " ".join(
        value.strip() for col in range(start_col, width + 1)
        if isinstance(value := _value(sheet, row, col), str) and value.strip()
    )


def _summary_turnover(sheet, headers, max_row, width):
    found = []
    for i, (row, debit, credit, summary) in enumerate(headers):
        if not summary:
            continue
        end = headers[i + 1][0] if i + 1 < len(headers) else max_row + 1
        for index in range(row + 1, min(row + 5, end)):
            if _is_numbering(sheet, index, width, debit, credit):
                continue
            d, c = amount(_value(sheet, index, debit)), amount(_value(sheet, index, credit))
            if d is not None or c is not None:
                found.append((cents(d or 0), cents(c or 0)))
                break
    return found[0] if len(set(found)) == 1 else None


def _unlabelled_tail(sheet, transactions, columns, width):
    tail = []
    for transaction in reversed(transactions):
        if transaction.date is not None:
            return tail
        if any(not _is_placeholder(_value(sheet, transaction.row_idx, col))
               for col in range(1, width + 1) if col not in columns):
            return []
        tail.append(transaction)
    return []


def process_sheet(sheet) -> SheetResult:
    result = SheetResult(sheet_name=sheet.title)
    headers = table_headers(sheet)
    if not headers:
        result.error = "Столбцы 'Дебит' и 'Кредит' не найдены"
        return result

    max_row, width = sheet.max_row, sheet.max_column
    has_details = any(not h[3] for h in headers)
    account = _statement_account(sheet, headers[0][0])
    result.statement_account = account
    result.closing_date = _statement_end(sheet, headers[0][0])
    closing_amounts = set()
    raw_d_total = raw_c_total = 0
    block_checks = []
    first_columns = None
    detached_totals = []
    previous_dated = False

    for i, (header, debit, credit, is_summary) in enumerate(headers):
        if has_details and is_summary:
            continue
        end = headers[i + 1][0] - 1 if i + 1 < len(headers) else max_row
        date_col, purpose_col, doc_col = _header_columns(sheet, header, debit, credit)
        if date_col is None:
            date_col = _detect_date_column(sheet, header + 1, end, width, debit, credit)
        desc_start = max(date_col or 0, debit, credit) + 1
        raw_d = raw_c = 0
        turnovers = []
        opening = closing = dated = False
        initial_rows, initial_excluded = len(result.transactions), result.excluded_rows

        for row in range(header + 1, end + 1):
            d_value = _value(sheet, row, debit)
            c_value = _value(sheet, row, credit)
            d, c = amount(d_value), amount(c_value)
            date_value = _value(sheet, row, date_col)
            tx_date = parse_date(date_value) if _looks_like_date(date_value) else None
            labels = [normalized_text(_value(sheet, row, col)) for col in range(1, min(debit, credit))
                      if tx_date is None or col != purpose_col]
            opens = any(_OPENING_BALANCE.match(label) for label in labels)
            closes = any(_CLOSING_BALANCE.match(label) for label in labels)
            if opens or closes or any(_SUMMARY_ROW.match(label) for label in labels):
                opening |= opens
                closing |= closes
                if closes and result.closing_date:
                    balance = _closing_amount(sheet, row, debit, credit, width)
                    if balance is not None:
                        closing_amounts.add(balance)
                if any(is_turnover_label(label) for label in labels) and (d is not None or c is not None):
                    turnovers.append((cents(d or 0), cents(c or 0)))
                result.skipped_rows += 1
                continue

            if tx_date is None and (turnovers or _is_numbering(sheet, row, width, debit, credit)):
                result.skipped_rows += 1
                continue
            if (d is None and not _is_placeholder(d_value)) or (c is None and not _is_placeholder(c_value)):
                result.skipped_rows += 1
                continue
            if d is not None and abs(d) > 10**12:
                d = None
            if c is not None and abs(c) > 10**12:
                c = None
            if d is None and c is None:
                result.skipped_rows += 1
                continue

            d_cents, c_cents = cents(d or 0), cents(c or 0)
            dated |= tx_date is not None
            raw_d += d_cents
            raw_c += c_cents
            description = _description(sheet, row, purpose_col, desc_start, width)
            doc = _value(sheet, row, doc_col)
            if isinstance(doc, float) and doc.is_integer():
                doc = int(doc)
            target = result.transactions
            if is_deposit_transfer(description):
                result.excluded_rows += 1
                target = result.deposits
            target.append(TransactionRow(
                date=tx_date,
                debit=d_cents / 100,
                credit=c_cents / 100,
                description=description,
                row_idx=row,
                account=account,
                document_id=str(doc).strip() if doc is not None else None,
            ))

        unique_turnovers = set(turnovers)
        declared = next(iter(unique_turnovers)) if len(unique_turnovers) == 1 else None
        if previous_dated and not dated and opening and closing and declared is not None:
            # Отдельная таблица остатков и оборотов после таблицы операций.
            del result.transactions[initial_rows:]
            del result.deposits[initial_excluded:]
            result.excluded_rows = initial_excluded
            detached_totals.append(declared)
            continue
        previous_dated |= dated
        raw_d_total += raw_d
        raw_c_total += raw_c
        if first_columns is None:
            first_columns = debit, credit
        block_checks.append(((raw_d, raw_c), declared))

    result.raw_debit = raw_d_total / 100
    result.raw_credit = raw_c_total / 100
    if len(closing_amounts) == 1:
        result.closing_balance_cents = next(iter(closing_amounts))
    if has_details:
        summary = _summary_turnover(sheet, headers, max_row, width)
        if summary and result.closing_date:
            for header, debit, credit, is_summary in headers:
                if not is_summary:
                    continue
                labels = {normalized_text(c.value): c.column for c in sheet[header]}
                start = next((col for label, col in labels.items() if "остаток" in label and "на начало" in label), None)
                end = next((col for label, col in labels.items() if "остаток" in label and "на конец" in label), None)
                if start and end:
                    for index in range(header + 1, min(header + 5, max_row + 1)):
                        values = [amount(_value(sheet, index, col)) for col in (start, debit, credit, end)]
                        if None in values:
                            continue
                        opening, d, c, closing = map(cents, values)
                        if (d, c) == summary and opening + c - d == closing:
                            closing_amounts.add(closing)
            result.closing_balance_cents = next(iter(closing_amounts)) if len(closing_amounts) == 1 else None
        overall_totals = set(detached_totals)
        if summary is not None:
            overall_totals.add(summary)
        if len(overall_totals) > 1:
            result.reconciled = False
            return result
        overall = next(iter(overall_totals), None)
        if len(block_checks) == 1:
            raw, declared = block_checks[0]
            bank = overall if overall is not None else declared
            if bank is not None and (declared is None or declared == bank) and raw != bank:
                # В некоторых выгрузках за операциями идут числа без реквизитов строки.
                tail = _unlabelled_tail(sheet, result.transactions, first_columns, width)
                adjusted = (raw[0] - sum(cents(tx.debit) for tx in tail),
                            raw[1] - sum(cents(tx.credit) for tx in tail))
                if tail and adjusted == bank:
                    del result.transactions[-len(tail):]
                    result.skipped_rows += len(tail)
                    raw_d_total, raw_c_total = adjusted
                    result.raw_debit, result.raw_credit = raw_d_total / 100, raw_c_total / 100
                    block_checks[0] = adjusted, declared
        checks = [raw == declared for raw, declared in block_checks if declared is not None]
        if len(checks) == len(block_checks):
            bank_d = sum(declared[0] for _, declared in block_checks)
            bank_c = sum(declared[1] for _, declared in block_checks)
            result.declared_debit, result.declared_credit = bank_d / 100, bank_c / 100
            result.reconciled = all(checks) and (overall is None or overall == (bank_d, bank_c))
        elif overall is not None:
            result.declared_debit, result.declared_credit = overall[0] / 100, overall[1] / 100
            result.reconciled = all(checks) and overall == (raw_d_total, raw_c_total)
        elif False in checks:
            result.reconciled = False
    return result


# ── Обработка файла и папки ───────────────────────────────────────────────────

def _is_total_formula(value):
    if not isinstance(value, str) or not value.startswith("="):
        return False
    references = re.findall(r"[A-Z]+\$?\d+", value, re.I)
    return len(references) >= 2 and bool(re.search(r"SUM\(|SUBTOTAL\(|[+-]", value, re.I))


def _review_mismatch(filepath, sheet, parsed):
    """Проверяем сдвиг данных и формулы под выпиской только при расхождении с банком."""
    details = [h for h in table_headers(sheet) if not h[3]]
    if len(details) != 1:
        return parsed
    header, debit, credit, _ = details[0]
    _, purpose, document = _header_columns(sheet, header, debit, credit)
    transactions = parsed.transactions + parsed.deposits
    dated = [tx.row_idx for tx in transactions if tx.date]
    if not dated:
        return parsed

    # В некоторых выгрузках в колонке назначения фактически стоит кредит,
    # а текст операции расположен через пустую колонку справа.
    if (purpose == credit + 1 and purpose + 2 <= sheet.max_column
            and not parsed.raw_credit and parsed.declared_credit
            and all(_is_placeholder(_value(sheet, row, credit)) for row in dated)
            and all(amount(_value(sheet, row, purpose)) is not None for row in dated)
            and any(normalized_text(_value(sheet, row, purpose + 2)) for row in dated)):
        rows = [list(row) for row in sheet.values]
        for row in dated:
            values = rows[row - 1]
            values[credit - 1] = values[purpose - 1]
            values[purpose - 1] = values[purpose + 1]
            # Номер документа в этой форме смещён вместе с датой документа.
            if (document and document + 2 < debit and not parse_date(values[document])
                    and parse_date(values[document + 1])):
                values[document - 1] = values[document]
        candidate = process_sheet(GridSheet(rows, sheet.title))
        if candidate.reconciled and len(candidate.transactions) + len(candidate.deposits) == len(transactions):
            return candidate

    last = max(dated)
    tail = {tx.row_idx for tx in transactions if tx.row_idx > last and not tx.document_id and not tx.description}
    if not tail:
        return parsed
    with open(filepath, "rb") as stream:
        if stream.read(2) != b"PK":
            return parsed
        stream.seek(0)
        formulas = openpyxl.load_workbook(stream, read_only=True, data_only=False)
        try:
            source = formulas[sheet.title]
            source.reset_dimensions()
            for index, row in enumerate(source.iter_rows(min_row=last + 1, max_row=max(tail),
                                                         max_col=max(debit, credit)), last + 1):
                if index not in tail:
                    continue
                values = [row[col - 1].value for col in (debit, credit) if _value(sheet, index, col) is not None]
                if not values or not all(_is_total_formula(v) for v in values):
                    return parsed
        finally:
            formulas.close()
    # Сводка может содержать дополнительные вычисления и пометки «счёт», «депозит».
    rows = [list(row) for row in sheet.values]
    for index in tail:
        rows[index - 1] = [None] * sheet.max_column
    return process_sheet(GridSheet(rows, sheet.title))


def process_file(filepath: str) -> AnalysisResult:
    kind = _detect_kind(filepath)

    if kind == "xml":
        from app.core.xml_reader import parse_xml_file
        return parse_xml_file(filepath)
    if kind == "docx":
        from app.core.docx_reader import parse_docx_file
        return parse_docx_file(filepath)
    if kind == "pdf":
        from app.core.pdf_reader import parse_pdf_file
        return parse_pdf_file(filepath)

    try:
        wb = _load_workbook(filepath)
    except Exception as e:
        raise RuntimeError(f"Не удалось открыть файл: {e}")

    result = AnalysisResult(filepath=filepath)
    for sheet in wb.worksheets:
        parsed = process_sheet(sheet)
        if parsed.reconciled is False:
            parsed = _review_mismatch(filepath, sheet, parsed)
        result.sheets.append(parsed)
    return result


SUPPORTED_EXT = (".xlsx", ".xlsm", ".xls", ".xml", ".docx", ".doc", ".pdf")


def process_folder(folderpath: str, progress: Optional[Callable[[int, int], None]] = None) -> FolderResult:
    result = FolderResult(folderpath=folderpath)

    def record_walk_error(error):
        result.files.append(AnalysisResult(filepath=error.filename or folderpath, error=str(error)))

    files = sorted(
        os.path.join(root, name)
        for root, _, names in os.walk(folderpath, onerror=record_walk_error)
        for name in names
        if name.lower().endswith(SUPPORTED_EXT) and not name.startswith("~$")
        and not os.path.islink(os.path.join(root, name))
    )
    if not files and not result.files:
        raise RuntimeError(
            "В папке не найдено поддерживаемых файлов (xlsx, xls, xml, docx, doc, pdf)"
        )
    total = len(files)
    if progress:
        progress(0, total)
    for index, filepath in enumerate(files, start=1):
        # Ошибка одного файла не должна ломать обработку всей папки: ловим её
        # и помечаем файл ошибкой чтения, продолжая с остальными.
        try:
            parsed = process_file(filepath)
            with open(filepath, "rb") as stream:
                fingerprint = sha256()
                for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                    fingerprint.update(chunk)
            parsed.fingerprint = fingerprint.hexdigest()
            result.files.append(parsed)
        except Exception as e:
            ar = AnalysisResult(filepath=filepath, error=str(e))
            result.files.append(ar)
        if progress and (index == total or index % 20 == 0):
            progress(index, total)
    # Фиксируем итоги БЕЗ дедупликации до того, как дедупликатор изменит
    # транзакции — чтобы показать оба итога (с дедупом / без) для прозрачности.
    result.raw_debit = money_sum(f.total_debit for f in result.files)
    result.raw_credit = money_sum(f.total_credit for f in result.files)
    deduplicate_folder(result)
    return result


# ── Определение типа файла ────────────────────────────────────────────────────

def _detect_kind(filepath: str) -> str:
    """
    Определяет тип файла по сигнатуре и расширению:
      'xml' | 'docx' | 'pdf' | 'table' (xlsx/xlsm/xls).
    Приоритет — сигнатуре (устойчиво к неверным расширениям).
    """
    ext = filepath.lower().rsplit(".", 1)[-1] if "." in filepath else ""
    try:
        with open(filepath, "rb") as f:
            head = f.read(128)
    except Exception:
        head = b""

    prefix = head.removeprefix(b"\xef\xbb\xbf").lstrip()
    if prefix.startswith((b"<?xml", b"<Workbook")):
        return "xml"
    if prefix.startswith(b"%PDF"):
        return "pdf"
    if head[:2] == b"PK":
        # OOXML: различаем Word (docx) и Excel (xlsx) по содержимому архива
        try:
            import zipfile
            with zipfile.ZipFile(filepath) as z:
                names = z.namelist()
                if any(n.startswith("word/") for n in names):
                    return "docx"
                if any(n.startswith("xl/") for n in names):
                    return "table"
        except Exception:
            pass
        return "table"
    if ext in ("xml", "pdf"):
        return ext
    if ext in ("docx", "doc"):
        # Не ZIP в начале (напр. старый бинарный .doc) — отдаём docx-ридеру,
        # он вернёт понятную ошибку обработки, а не исключение.
        return "docx"
    return "table"
