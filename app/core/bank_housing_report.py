"""Банковские показатели по адресам папок выписок."""
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from pathlib import Path
import re

from app.core.filters import exclusion, mentions_act, repair_decision
from app.core.housing_report import address_key, normalized as _text

from app.core.models import AnalysisResult, FolderResult
from app.core.money import cents


BANK_FORMULAS = (
    "Оплачено = кредит − проценты банка − возвраты − депозиты и вклады. Долг = плановый сбор − оплачено.",
    "Капремонт по плану расходов — отдельное списание ≥ 30% плана. Без положительного плана — оценка по назначению.",
    "Обороты включают вклады. Повторы исключены. Прочерк означает отсутствие данных.",
)

_HOUSE = re.compile(r"(?:^|[\s,])(?:д\.?|дом)\s*\d|(?:ул\.|улица )[^,]+,?\s+\d")


@dataclass(frozen=True)
class Detail:
    address: str
    date: date | None
    amount: Decimal
    reason: str
    description: str
    source: str
    review: bool
    expense_plan: Decimal | None = None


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
    collection: Decimal | None
    expense_plan: Decimal | None
    interest: Decimal
    refunds: Decimal
    deposits: Decimal

    @property
    def paid(self):
        return self.contributions if self.operations else None

    @property
    def debt(self):
        if self.collection is not None and self.paid is not None:
            return self.collection - self.paid


@dataclass(frozen=True)
class BankHousingReport:
    houses: tuple[BankHouse, ...]
    first_date: date | None
    last_date: date | None
    details: tuple[Detail, ...]

    def unique_addresses(self):
        return {address_key(house.address): house for house in self.houses if house.address}


def _address_from_path(path, root):
    folders = list(path.parent.relative_to(root).parts)
    if _HOUSE.search(_text(root.name)):
        folders.insert(0, root.name)
    addresses = {address_key(name): name for name in folders if _HOUSE.search(_text(name))}
    return next(iter(addresses.values())) if len(addresses) == 1 else ""


def _closing_balance(files, cutoff):
    observations = defaultdict(dict)
    for file in files:
        if file.error:
            return None, None
        for sheet in file.sheets:
            if sheet.error and sheet.error != "Столбцы 'Дебит' и 'Кредит' не найдены":
                return None, None
            if not (sheet.transactions or sheet.deposits or sheet.closing_balance_cents is not None):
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
           for file in files for sheet in file.sheets for tx in sheet.transactions + sheet.deposits):
        return None, None
    return Decimal(sum(next(iter(values)) for _, values in latest)) / 100, until


def build_bank_housing_report(result: AnalysisResult | FolderResult, cutoff: date | None = None,
                              collections=None, expenses=None, manual_address=""):
    if isinstance(result, FolderResult):
        files, root = result.files, Path(result.folderpath)
    else:
        files, root = [result], Path(result.filepath).parent
    groups = defaultdict(list)
    for file in files:
        path = Path(file.filepath)
        address = _address_from_path(path, root) or manual_address
        groups[address_key(address)].append((address, file))

    report = []
    details = []
    first = last = None
    for key, group in groups.items():
        collection = collections.values.get(key) if collections and key else None
        plan = expenses.values.get(key) if expenses and key else None
        excluded = defaultdict(int)
        address = group[0][0]
        incoming = outgoing = contributions = repairs = undated = review = operations = 0
        for _, file in group:
            review += int(file.status != "ok" or file.has_errors or file.reconciled is not True
                          or bool(file.possible_duplicate_count))
            for sheet in file.sheets:
                if sheet.error:
                    continue
                for tx in sheet.transactions + sheet.deposits:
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
                    source = f"{file.filename} · {sheet.sheet_name} · {tx.row_idx}"
                    if credit:
                        category = exclusion(text)
                        if category:
                            excluded[category] += credit
                        else:
                            contributions += credit
                        check_credit = mentions_act(text)
                        if category or check_credit:
                            reason = category or "Взнос"
                            if check_credit:
                                reason += " · упоминание КС-2"
                            details.append(Detail(address, tx.date, Decimal(credit) / 100, reason,
                                                  tx.description, source, check_credit))
                    if debit:
                        value = Decimal(debit) / 100
                        qualifies, reason, check = repair_decision(text, value, plan)
                        if qualifies:
                            repairs += debit
                        if qualifies or check or (plan and plan > 0):
                            details.append(Detail(address, tx.date, value, reason, tx.description, source, check, plan))
        balance, balance_date = (None, None)
        accounts = {s.statement_account for _, f in group for s in f.sheets if s.transactions or s.deposits}
        if address or isinstance(result, AnalysisResult) or len(accounts) == 1:
            balance, balance_date = _closing_balance([file for _, file in group], cutoff)
        report.append(BankHouse(address, Decimal(incoming) / 100, Decimal(outgoing) / 100,
                                Decimal(contributions) / 100, Decimal(repairs) / 100, balance, balance_date,
                                len(group), review, undated, operations, collection, plan,
                                Decimal(excluded["Проценты"]) / 100, Decimal(excluded["Возврат"]) / 100,
                                Decimal(excluded["Депозит / вклад"]) / 100))

    report.sort(key=lambda house: (not house.address, _text(house.address)))
    return BankHousingReport(tuple(report), first, last, tuple(details))
