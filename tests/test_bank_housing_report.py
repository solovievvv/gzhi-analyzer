from datetime import date
from decimal import Decimal
import unittest

from app.core.bank_housing_report import address_key, build_bank_housing_report
from app.core.grid import GridSheet
from app.core.models import AnalysisResult, FolderResult, SheetResult, TransactionRow
from app.core.reader import process_sheet


ROOT = "/statements"
ADDRESS = "Респ. Татарстан, г. Казань, Вахитовский р-н, ул. Садовая, д. 7"
DAY = date(2025, 1, 31)


class BankHousingReportTests(unittest.TestCase):
    def test_bank_totals_use_directions_and_recognize_explicit_payment_purposes(self):
        sheet = process_sheet(GridSheet([
            ["Номер счета: 40702810000000000001"],
            ["Выписка за период с 01.01.2025 по 31.01.2025"],
            ["Дата", "Назначение", "Дебет", "Кредит"],
            ["01.01.2025", "Взносы на капитальный ремонт", None, "700,15"],
            ["02.01.2025", "Проценты на взносы на кап. ремонт", None, "27,00"],
            ["03.01.2025", "Начислено на капремонт", None, "20,00"],
            ["04.01.2025", "Сторно взноса на капремонт", None, "-10,00"],
            ["05.01.2025", "Оплата за кап. ремонт", "300,00", None],
            ["06.01.2025", "Комиссия за оплату капремонта", "5,00", None],
            ["Исходящий остаток", None, "0,00", "1 000,15"],
        ]))
        result = build_bank_housing_report(AnalysisResult(f"{ROOT}/{ADDRESS}/file.xlsx", [sheet]))
        (house,) = result.houses
        assert house.address == ADDRESS
        assert (house.incoming, house.outgoing) == (Decimal("737.15"), Decimal("305.00"))
        assert (house.contributions, house.repair_payments) == (Decimal("690.15"), Decimal("300.00"))
        assert (house.balance, house.balance_date) == (Decimal("1000.15"), DAY)
        assert result.unique_addresses()[address_key("г. Казань, ул. Садовая, д. 7")] == house


    def test_cutoff_and_unassigned_file_keep_bank_coverage_separate(self):
        rows = [
            TransactionRow(DAY, 0, 40, "Взносы на капремонт", 1),
            TransactionRow(date(2025, 2, 1), 0, 25, "Взносы на капремонт", 2),
            TransactionRow(None, 0, 15, "Взносы на капремонт", 3),
        ]
        statement = AnalysisResult(f"{ROOT}/{ADDRESS}/2025/statement.xlsx", [SheetResult("Движение", rows)])
        aggregate = AnalysisResult(f"{ROOT}/aggregate.xlsx", [SheetResult("Движение", rows)])
        folder = FolderResult(ROOT, [statement, aggregate])

        all_dates = build_bank_housing_report(folder)
        house, unassigned = all_dates.houses
        assert house.contributions == unassigned.contributions == Decimal(80)
        assert unassigned.address == ""
        as_of = build_bank_housing_report(folder, DAY)
        assert as_of.houses[0].contributions == Decimal(40)
        assert as_of.houses[0].undated_rows == 1
        assert as_of.first_date == as_of.last_date == DAY


    def test_account_balances_are_combined_only_when_comparable(self):
        files = [
            AnalysisResult(f"{ROOT}/{ADDRESS}/{account}.xlsx", [
                SheetResult("Движение", statement_account=account, closing_date=DAY, closing_balance_cents=value),
            ])
            for account, value in [("1", 1025), ("2", 3075), ("1", 1025)]
        ]
        folder = FolderResult(ROOT, files)
        assert build_bank_housing_report(folder).houses[0].balance == Decimal(41)

        files[2].sheets[0].closing_balance_cents = 1000
        assert build_bank_housing_report(folder).houses[0].balance is None

        files[2].sheets[0].closing_balance_cents = 1025
        files[1].sheets[0].closing_date = date(2025, 1, 30)
        assert build_bank_housing_report(folder).houses[0].balance is None

        files[1].sheets[0].closing_date = DAY
        files.append(AnalysisResult(f"{ROOT}/{ADDRESS}/invalid.xlsx", error="Повреждено"))
        assert build_bank_housing_report(folder).houses[0].balance is None
