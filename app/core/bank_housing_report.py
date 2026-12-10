"""Банковские показатели по адресам папок выписок."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
import re
import unicodedata

from app.core.models import AnalysisResult, FolderResult
from app.core.money import cents


BANK_FORMULAS = (
    "Поступления = кредит, списания = дебет. Суммы берутся из операций после фильтра вкладов и обработки дублей.",
    "* Взносы и оплата капремонта распознаются по назначению платежа. Остальные операции входят только в обороты.",
    "Остаток показывается на дату исходящего сальдо из выписки. Расхождения и возможные повторы отмечаются для проверки.",
)

_HOUSE = re.compile(r"(?:^|[\s,])(?:д\.|дом\s+)\s*\d")
_LOCALITY = re.compile(r"^(?:г\.|город\s+|пгт\.?\s+|с\.|село\s+|п\.|пос[её]лок\s+|дер\.|деревня\s+)")
_DISTRICT = re.compile(r"(?:р-н|район)$")
_CAPITAL = re.compile(r"\bкап(?:\.?\s*|итальн\w*\s+)ремонт\w*\b")
_CONTRIBUTION = re.compile(r"\b(?:взнос\w*|сбор\w*)\b")
_REPAIR_PAYMENT = re.compile(
    r"\bоплата\s+(?:за\s+)?(?:(?:выполненн\w*\s+)?работ\w*|кап(?:\.|итальн\w*)?\s*ремонт\w*)\b"
)
_EXCLUDED = re.compile(r"\b(?:возврат\w*|перевод\w*|процент\w*|комисси\w*)\b")


def _text(value):
    return " ".join(unicodedata.normalize("NFC", value).casefold().replace("ё", "е").split())


def address_key(address):
    parts = []
    for part in _text(address).split(","):
        part = part.strip()
        if part.startswith(("респ.", "республика ", "г.п.")) or _DISTRICT.search(part):
            continue
        part = re.sub(r"\s*\.\s*", ".", part)
        parts.append(part)
    return ", ".join(parts)


def _matchable(address):
    normalized = _text(address)
    return _HOUSE.search(normalized) and any(_LOCALITY.match(part.strip()) for part in normalized.split(","))


@dataclass(frozen=True)
class BankHouse:
    address: str
    incoming: Decimal
    outgoing: Decimal
    contributions: Decimal
    repair_payments: Decimal
    balance: Decimal | None
    balance_date: date | None
    files: int
    files_for_review: int
    undated_rows: int
    operations: int


@dataclass(frozen=True)
class BankHousingReport:
    houses: tuple[BankHouse, ...]
    first_date: date | None
    last_date: date | None

    def unique_addresses(self):
        return {address_key(house.address): house for house in self.houses if _matchable(house.address)}


def _address_from_path(path, root):
    folders = list(path.parent.relative_to(root).parts)
    if _HOUSE.search(_text(root.name)):
        folders.insert(0, root.name)
    addresses = {address_key(name): name for name in folders if _HOUSE.search(_text(name))}
    return next(iter(addresses.values())) if len(addresses) == 1 else ""


def _closing_balance(files, cutoff):
    observations = defaultdict(dict)
    for file in files:
        if file.has_errors:
            return None, None
        for sheet in file.sheets:
            if not (sheet.transactions or sheet.closing_balance_cents is not None):
                continue
            account = sheet.statement_account
            date_of_balance = sheet.closing_date
            value = sheet.closing_balance_cents
            if not account:
                if len(files) != 1 or len(file.sheets) != 1:
                    return None, None
                account = file.filepath
            if date_of_balance is None or value is None or (cutoff and date_of_balance > cutoff):
                observations[account]
                continue
            observations[account].setdefault(date_of_balance, set()).add(value)
    if not observations or any(not dates for dates in observations.values()):
        return None, None
    latest = [(max(dates), dates[max(dates)]) for dates in observations.values()]
    dates = {day for day, _ in latest}
    if len(dates) != 1 or any(len(values) != 1 for _, values in latest):
        return None, None
    until = next(iter(dates))
    if any(tx.date and tx.date > until and (cutoff is None or tx.date <= cutoff)
           for file in files for sheet in file.sheets for tx in sheet.transactions):
        return None, None
    return Decimal(sum(next(iter(values)) for _, values in latest)) / 100, until


def build_bank_housing_report(result: AnalysisResult | FolderResult, cutoff: date | None = None):
    if isinstance(result, FolderResult):
        files, root = result.files, Path(result.folderpath)
    else:
        files, root = [result], Path(result.filepath).parent
    groups = defaultdict(list)
    for file in files:
        path = Path(file.filepath)
        address = _address_from_path(path, root)
        groups[address_key(address)].append((address, file))

    report = []
    first = last = None
    for group in groups.values():
        address = group[0][0]
        incoming = outgoing = contributions = repairs = undated = review = operations = 0
        for _, file in group:
            review += int(file.status != "ok" or file.has_errors or file.reconciled is not True
                          or bool(file.possible_duplicate_count))
            for sheet in file.sheets:
                if sheet.error:
                    continue
                for tx in sheet.transactions:
                    if tx.date is None:
                        undated += 1
                        if cutoff:
                            continue
                    elif cutoff and tx.date > cutoff:
                        continue
                    else:
                        first = min(first, tx.date) if first else tx.date
                        last = max(last, tx.date) if last else tx.date
                    credit, debit = cents(tx.credit), cents(tx.debit)
                    operations += 1
                    incoming += credit
                    outgoing += debit
                    text = _text(tx.description)
                    if _CAPITAL.search(text) and not _EXCLUDED.search(text):
                        if _CONTRIBUTION.search(text):
                            contributions += credit
                        if _REPAIR_PAYMENT.search(text):
                            repairs += debit

        balance, balance_date = (None, None)
        if address or isinstance(result, AnalysisResult):
            balance, balance_date = _closing_balance([file for _, file in group], cutoff)
        report.append(BankHouse(address, Decimal(incoming) / 100, Decimal(outgoing) / 100,
                                Decimal(contributions) / 100, Decimal(repairs) / 100, balance, balance_date,
                                len(group), review, undated, operations))

    report.sort(key=lambda house: (not house.address, _text(house.address)))
    return BankHousingReport(tuple(report), first, last)
