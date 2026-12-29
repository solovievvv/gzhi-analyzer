"""Импорт независимых планов по адресам домов."""
from dataclasses import dataclass
from decimal import Decimal
import re
import unicodedata

from openpyxl import load_workbook
from openpyxl.utils import get_column_letter

from app.core.money import amount


def percentage(part, base):
    if part is not None and base is not None and base > 0:
        return part * 100 / base


def above_threshold(part, base):
    return part is not None and base is not None and base > 0 and part * 5 > base * 3


def normalized(value):
    return " ".join(unicodedata.normalize("NFC", str(value or "")).casefold().replace("ё", "е").split())


def address_key(address):
    text = normalized(address)
    parts = [p.strip() for p in text.split(",")]
    text = " ".join(p for p in parts if not p.startswith(("респ.", "республика ", "г.п."))
                    and not p.endswith((" р-н", " район")))
    text = re.sub(r"\b(?:город|г|улица|ул|дом|д)\b[. ]*(?=\w)", " ", text)
    text = re.sub(r"\b(?:проспект|пр-кт|пр-т)\b", "пр-т", text)
    text = re.sub(r"(?<=\d)\s*(?:корпус|корп|к)\.?\s*(?=\d)", "к", text)
    text = re.sub(r"(?<=\d)\s+(?=[а-я]\b)", "", text)
    return " ".join(text.replace(".", " ").split())


@dataclass(frozen=True)
class Plan:
    period: str
    values: dict[str, Decimal | None]
    addresses: dict[str, str]


def read_plan(path, expenses=False):
    titles = ("плановые расходы", "плановые расходы на капитальный ремонт", "плановые расходы на капремонт") if expenses else ("плановый сбор",)
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        candidates = []
        for sheet in workbook.worksheets:
            sheet.reset_dimensions()
            header = list(sheet.iter_rows(max_row=50, values_only=True))
            labels = [(i, j, normalized(v).split(" (руб")[0].rstrip("., "))
                      for i, row in enumerate(header) for j, v in enumerate(row) if isinstance(v, str)]
            addresses = [(i, j) for i, j, label in labels if label in ("адрес", "адрес дома", "адрес мкд")]
            plans = [(i, j) for i, j, label in labels if label in titles]
            if len(addresses) == len(plans) == 1:
                (a, address), (b, plan) = addresses[0], plans[0]
                stamp = re.search(r"по состоянию на\s+(\d{2}\.\d{2}\.\d{4})", " ".join(v for _, _, v in labels))
                candidates.append((sheet, max(a, b) + 2, address, plan, stamp[1] if stamp else "дата не указана"))
        if len(candidates) != 1:
            raise ValueError(f"Нужен один лист с однозначными столбцами «Адрес» и «{titles[0].capitalize()}».")
        sheet, start, address, plan, period = candidates[0]
        values, names = {}, {}
        for number, row in enumerate(sheet.iter_rows(min_row=start, values_only=True), start):
            row = tuple(row) + (None,) * (max(address, plan) + 1 - len(row))
            name = str(row[address] or "").strip()
            if any(normalized(v) in ("итого", "всего", "общий итог") for v in (row[0], name)):
                continue
            if (not name and row[plan] is None) or (not names and name.isdigit()):
                continue
            if not name:
                raise ValueError(f"Строка {number} без адреса.")
            key = address_key(name)
            if not key or key in names:
                raise ValueError(f"Неоднозначный адрес в строке {number} — {name}.")
            value = amount(row[plan])
            if row[plan] not in (None, "") and value is None:
                raise ValueError(f"В ячейке {get_column_letter(plan + 1)}{number} нужна сумма.")
            values[key], names[key] = value, name
        if not names or not any(v is not None for v in values.values()):
            raise ValueError("В таблице нет домов с заполненными суммами.")
        return Plan(period, values, names)
    finally:
        workbook.close()
