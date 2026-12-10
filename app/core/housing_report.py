"""Чтение отчёта о взносах на капитальный ремонт по домам."""
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import re

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from app.core.money import amount


SOURCE_FIELDS = {
    "municipality": "Муниципальное образование",
    "address": "Адрес",
    "accrued": "Начислено собственникам",
    "paid": "Оплачено собственниками",
    "balance": "Остаток (исх. сальдо)",
    "accepted_works": "Сумма по Актам КС-2",
}

FORMULAS = (
    "Долг = максимум из (начислено − оплачено) и 0. Доля долга = долг ÷ начислено × 100%.",
    "Остаток берётся из колонки «Остаток (исх. сальдо) — всего». Доля остатка = сальдо ÷ оплачено × 100%.",
    "Доля по КС-2 = сумма по актам КС-2 ÷ оплачено собственниками × 100%.",
    "Порог > 60% проверяется до округления. При базе ≤ 0 процент не рассчитывается.",
)


def percentage(part, base):
    return part * 100 / base if base > 0 else None


def above_threshold(part, base):
    return base > 0 and part * 5 > base * 3


@dataclass(frozen=True)
class House:
    municipality: str
    address: str
    accrued: Decimal
    paid: Decimal
    balance: Decimal
    accepted_works: Decimal

    @property
    def debt(self):
        return max(self.accrued - self.paid, Decimal(0))

    @property
    def high_debt(self):
        return above_threshold(self.debt, self.accrued)

    @property
    def high_balance(self):
        return above_threshold(self.balance, self.paid)

    @property
    def high_accepted_works(self):
        return above_threshold(self.accepted_works, self.paid)


@dataclass(frozen=True)
class HousingReport:
    as_of: str
    houses: tuple[House, ...]

    @property
    def total_accrued(self):
        return sum(house.accrued for house in self.houses)

    @property
    def total_paid(self):
        return sum(house.paid for house in self.houses)


def _label(value):
    text = str(value or "").casefold().replace("ё", "е")
    return " ".join(re.sub(r"\.(?=[а-я])", ". ", text).split())


def _columns(header):
    columns = {}
    for field, name in SOURCE_FIELDS.items():
        target = _label(name)
        matches = {i for row in header for i, value in enumerate(row)
                   if _label(value) == target or (field == "accepted_works" and _label(value).startswith(target + " "))}
        if len(matches) != 1:
            return None
        columns[field] = matches.pop()
    return columns


def read_housing_report(path):
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        candidates = []
        for sheet in workbook.worksheets:
            first_rows = list(sheet.iter_rows(max_row=24, values_only=True))
            metadata = " ".join(str(cell) for row in first_rows for cell in row if isinstance(cell, str))
            stamp = re.search(r"по\s+состоянию\s+на\s+(\d{2}\.\d{2}\.\d{4})", metadata, re.I)
            for i, row in enumerate(first_rows):
                if _label(SOURCE_FIELDS["address"]) not in map(_label, row):
                    continue
                columns = _columns(first_rows[i:i + 4])
                if columns is not None:
                    candidates.append((sheet, i + 2, columns, stamp[1] if stamp else None))
                    break

        if len(candidates) != 1:
            raise ValueError("Нужен один лист с адресами, начислениями, оплатами, исходящим сальдо и суммой по КС-2.")
        sheet, start, columns, as_of = candidates[0]
        if as_of is None:
            raise ValueError("В заголовке отчёта не найдена дата «по состоянию на ДД.ММ.ГГГГ».")
        datetime.strptime(as_of, "%d.%m.%Y")
        return HousingReport(as_of, tuple(_read_houses(sheet, start, columns)))
    finally:
        workbook.close()


def _read_houses(sheet, start, columns):
    seen = set()
    started = False
    for number, row in enumerate(sheet.iter_rows(min_row=start, values_only=True), start):
        municipality = str(row[columns["municipality"]] or "").strip()
        address = str(row[columns["address"]] or "").strip()
        numbers = {field: row[columns[field]] for field in ("accrued", "paid", "balance", "accepted_works")}
        # Подстроки многоуровневой шапки и строка нумерации идут перед первым адресом.
        header_only = not municipality and not address and all(amount(value) is None for value in numbers.values())
        if not started and (header_only or _label(address).isdigit() or _label(address) == "адрес"):
            continue
        if not any(value is not None for value in row):
            continue
        if any(_label(value) in ("итого", "всего", "общий итог") for value in (municipality, address, row[0])):
            continue
        if not municipality or not address:
            raise ValueError(f"Строка {number}: нет адреса или муниципального образования.")
        key = _label(municipality), _label(address)
        if key in seen:
            raise ValueError(f"Строка {number}: адрес повторяется — {address}.")
        seen.add(key)
        started = True
        parsed = {}
        for field, value in numbers.items():
            parsed[field] = amount(value)
            if parsed[field] is None:
                letter = get_column_letter(columns[field] + 1)
                raise ValueError(f"Ячейка {letter}{number}: нужна сумма «{SOURCE_FIELDS[field]}».")
        yield House(municipality, address, **parsed)
    if not started:
        raise ValueError("В отчёте нет строк с домами.")
