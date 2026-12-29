from datetime import date
from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from app.core.bank_housing_report import build_bank_housing_report
from app.core.filters import exclusion, repair_decision
from app.core.grid import GridSheet
from app.core.housing_report import above_threshold, address_key, percentage, read_plan
from app.core.models import AnalysisResult, FolderResult, SheetResult, TransactionRow
from app.core.reader import process_sheet
from app.core.deduplicator import deduplicate_folder


class HousingReportTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "report.xlsx"

    def write(self, records, title="Плановый сбор"):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Сведения по состоянию на 30.11.2026"])
        sheet.append(["№", "Адрес", "Другое", None, title])
        sheet.append([1, 2, 3, 4, 5])
        for number, (name, value) in enumerate(records, 1):
            sheet.append([number, name, "Ошибка в постороннем поле", None, value])
        workbook.save(self.path)
        workbook.close()

    def test_repeat_and_replace_plan(self):
        bank = AnalysisResult("/ул. Садовая, д. 1/a.xlsx", [
            SheetResult("Банк", [TransactionRow(date.today(), 0, 100, "", 1)])])
        self.write([("ул. Садовая, 1", "70,004"), ("ул. Садовая, 2", 80)])
        for _ in range(2):
            plan = read_plan(self.path)
            self.assertEqual(plan.period, "30.11.2026")
            house = build_bank_housing_report(bank, collections=plan).houses[0]
            self.assertEqual(house.debt, Decimal("-29.996"))
        self.write([("ул. Садовая, 2", 80), ("улица Садовая дом 1", 150)])
        updated = read_plan(self.path)
        self.assertEqual(build_bank_housing_report(bank, collections=updated).houses[0].debt, 50)
        self.assertIsNone(build_bank_housing_report(bank).houses[0].debt)

    def test_plan_types_and_ambiguous_values(self):
        self.write([("ул. Луговая, д. 1", 5)], "Плановые расходы")
        self.assertRaises(ValueError, read_plan, self.path)
        self.assertEqual(read_plan(self.path, True).values["луговая 1"], 5)
        self.write([("ул. А, д. 1", 2), ("улица А дом 1", 4)])
        self.assertRaisesRegex(ValueError, "Неоднозначный", read_plan, self.path)
        self.write([("ул. А, д. 1", "ошибка")])
        self.assertRaisesRegex(ValueError, "E4", read_plan, self.path)

    def test_address(self):
        self.assertEqual(address_key("г. Казань, ул. Садовая, д. 10, корп. 2"),
                         address_key("город Казань улица Садовая дом 10к2"))
        self.assertNotEqual(address_key("ул. А, д. 1к2"), address_key("ул. А, д. 12"))

    def test_exclusions_and_gross_turnover(self):
        sheet = process_sheet(GridSheet([
            ["Дата", "Дебет", "Кредит", "Назначение"],
            ["01.01.25", None, 1500000, "Перечисление собственных средств"],
            ["02.01.25", None, 100000, "Перечислены %% по дог. банк. счета"],
            ["03.01.25", None, 50000, "Возврат комиссии"],
            ["04.01.25", None, 150000, "Возврат депозита по договору вклада"],
        ]))
        house = build_bank_housing_report(AnalysisResult("/bank.xlsx", [sheet])).houses[0]
        self.assertEqual((house.incoming, house.paid, house.deposits), (1800000, 1500000, 150000))
        self.assertEqual(house.incoming, house.paid + house.interest + house.refunds + house.deposits)
        self.assertEqual(exclusion("аванс 30% ндс 20%"), "")

    def test_percentage_in_payment_terms_is_not_bank_interest(self):
        for text in ("Взнос 30% по договору", "Перечисление 30 % по договору",
                     "Взносы, НДС 20 процентов", "Перечисление 50 процентов по счёту"):
            with self.subTest(text=text):
                self.assertEqual(exclusion(text), "")
        for text in ("Выплата % по договору", "Перечислены %% по дог. банк. счета",
                     "Уплачены проценты по вкладу", "Начисление процентов за январь"):
            with self.subTest(text=text):
                self.assertEqual(exclusion(text), "Проценты")

    def test_house_suffixes_are_preserved(self):
        for suffix in ("Г", "Д"):
            self.assertNotEqual(address_key("ул. Садовая, д. 24 " + suffix), address_key("ул. Садовая, д. 24"))
            self.assertEqual(address_key("ул. Садовая, д. 24 " + suffix), address_key("Садовая 24" + suffix))

    def test_thresholds(self):
        for value in (500000, 599999, 600000, 1000000, 2000000):
            decision, _, _ = repair_decision("по договору", value, 2000000)
            self.assertEqual(decision, value >= 600000)
        self.assertEqual(repair_decision("кап.ремонт", 50, 200)[::2], (False, True))
        self.assertEqual(repair_decision("комиссия", 60, 200)[::2], (True, True))
        self.assertEqual(repair_decision("оплата по договору кс-2", 60, None)[::2], (False, True))
        self.assertTrue(repair_decision("кап,рем,отмостки", 60, 0)[0])
        self.assertFalse(above_threshold(60, 100))
        self.assertTrue(above_threshold(Decimal("60.001"), 100))
        self.assertIsNone(percentage(1, 0))

    def test_overlapping_tax_forms(self):
        files = []
        for name, purpose in [("a", "За работы, НДС"), ("b", "За работы. НДС")]:
            sheet = process_sheet(GridSheet([
                ["Выписка по счету"], ["№", *"40705810362000000292"],
                ["Дата операции", "Реквизиты документа", None, "Назначение платежа"],
                [None, "номер", "дата", None, "По дебету", "По кредиту"],
                ["01.01.25", 10, "01.01.25", purpose, 120, None],
                ["01.01.25", 11, "01.01.25", purpose, 120, None],
            ]))
            files.append(AnalysisResult("/bank/" + name, [sheet]))
        result = deduplicate_folder(FolderResult("/bank", files))
        self.assertEqual(result.total_deduplicated, 2)
        self.assertEqual(result.total_debit, 240)
