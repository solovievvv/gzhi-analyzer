from decimal import Decimal
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from openpyxl import Workbook

from app.core.housing_report import above_threshold, percentage, read_housing_report


class HousingReportTests(unittest.TestCase):
    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "report.xlsx"

    def write(self, records):
        workbook = Workbook()
        sheet = workbook.active
        sheet.append(["Сведения о поступлении взносов, отчёт по состоянию на 30.11.2026"])
        sheet.append(["№", "Адрес", "Муниципальное образование", None, "Сумма по Актам КС-2 (руб.)"])
        sheet.append([None, None, None, "Оплачено собственниками", None,
                      "Остаток (исх.сальдо)", None, "Начислено собственникам"])
        sheet.append([None, None, None, "всего", None, "всего", None, "всего"])
        sheet.append([1, 2, 3, 4, 5, 6, 7, 8])
        for record in records:
            sheet.append(record)
        workbook.save(self.path)

    def test_reads_shifted_columns_and_aggregates_same_snapshot(self):
        self.write([
            [34, "ул. Садовая, 1", "Район", "70 000,00", "60000", "10000", None, "100000.004"],
            [35, "ул. Садовая, 2", "Район", "100,02", 0, "100,02", None, "100.00"],
            [None, "Итого", None, "70100,02", "60000", "10100,02", None, "100100,004"],
        ])
        report = read_housing_report(self.path)
        self.assertEqual(report.as_of, "30.11.2026")
        self.assertEqual(len(report.houses), 2)
        self.assertEqual(report.total_accrued, Decimal("100100.004"))
        self.assertEqual(report.total_paid, Decimal("70100.02"))
        first, second = report.houses
        self.assertEqual(first.balance, Decimal(10000))
        self.assertEqual(first.debt, Decimal("30000.004"))
        self.assertTrue(first.high_accepted_works)
        self.assertFalse(first.high_balance)
        self.assertFalse(first.high_debt)
        self.assertTrue(second.high_balance)
        self.assertEqual(second.debt, 0)

    def test_strict_threshold_and_nonpositive_basis(self):
        for part, base, expected in (("60", "100", False), ("60.001", "100", True),
                                     ("59.999", "100", False), ("100", "0", False), ("100", "-1", False)):
            with self.subTest(part=part, base=base):
                self.assertEqual(above_threshold(Decimal(part), Decimal(base)), expected)
        self.assertIsNone(percentage(Decimal(100), Decimal(0)))

    def test_rejects_repeated_address_and_unreadable_amount(self):
        row = [1, "ул. Садовая, 1", "Район", "20", 0, 20, None, 100]
        self.write([row, [2, *row[1:]]])
        with self.assertRaisesRegex(ValueError, "адрес повторяется"):
            read_housing_report(self.path)
        row[3] = None
        self.write([row])
        with self.assertRaisesRegex(ValueError, "D6"):
            read_housing_report(self.path)

    def test_rejects_unrelated_workbook(self):
        workbook = Workbook()
        workbook.active.append(["Дата", "Дт", "Кт"])
        workbook.save(self.path)
        with self.assertRaisesRegex(ValueError, "Нужен один лист"):
            read_housing_report(self.path)


if __name__ == "__main__":
    unittest.main()
