from itertools import permutations
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from openpyxl import Workbook

from app.core.grid import GridSheet
from app.core.reader import process_file, process_folder, process_sheet


def write_workbook(path, rows):
    workbook = Workbook()
    for row in rows:
        workbook.active.append(row)
    workbook.save(path)


class StatementVariants(unittest.TestCase):
    def test_shifted_purpose_and_date_with_signed_amounts(self):
        sheet = GridSheet([
            ["Служебная дата", "01.01.2024"],
            ["Назначение платежа", "", "По кредиту", "", "По дебету", "Дата операции"],
            ["Оплата", "", "20", "", "10", "02.01.2024"],
            ["Сторно", "", "", "", "-125,50", "03.01.2024"],
            ["Перевод во вклад", "", "", "", "1 000,00", "04.01.2024"],
        ])
        result = process_sheet(sheet)
        self.assertEqual((result.debit, result.credit, result.excluded_rows), (-115.50, 20, 1))
        self.assertEqual([row.date.day for row in result.transactions], [2, 3])

    def test_all_orders_of_operation_columns(self):
        fields = [
            ("Дата операции", "02.01.2024", "03.01.2024"),
            ("Номер документа", 42.0, "43"),
            ("Назначение платежа", "Итого за работы по договору", "Перевод во вклад"),
            ("Д-т", "1.234,56", "50,00"),
            ("К-т", "(20,50)", None),
        ]
        for order in permutations(fields):
            with self.subTest(order=[field[0] for field in order]):
                rows = [[None, *values] for values in zip(*order)]
                result = process_sheet(GridSheet(rows))
                self.assertEqual((result.debit, result.credit, result.excluded_rows), (1234.56, -20.50, 1))
                self.assertEqual(result.transactions[0].document_id, "42")

    def test_operation_date_takes_precedence_over_document_date(self):
        result = process_sheet(GridSheet([
            ["Дата документа", "Дата проведения операции", "Дт", "Кт"],
            ["01.02.2024", "02.02.2024", 10, 11],
        ]))
        self.assertEqual(result.transactions[0].date.day, 2)

    def test_account_columns_in_two_row_header_do_not_replace_amount_columns(self):
        for headers in ([
            ["Дата", None, None, "Сумма по дебету", "Сумма по кредиту", "Назначение"],
            [None, "Дебет", "Кредит", "Руб.", "Руб.", None],
        ], [
            ["Дата", "Дебет", "Кредит", "Сумма по дебету", "Сумма по кредиту", "Назначение"],
        ]):
            with self.subTest(header_rows=len(headers)):
                result = process_sheet(GridSheet(headers + [
                    ["01.02.2024", "40702810000000000001", "40702810000000000002", 0, 100, "Сбор"],
                    ["Оборот", None, None, 0, 100, None],
                ]))
                self.assertEqual(result.credit, 100)
                self.assertIs(result.reconciled, True)

    def test_moving_columns_between_blocks_and_summary_afterwards(self):
        sheet = GridSheet([
            ["Дата", "По дебету", "По кредиту"],
            ["01.01.24", 100, 0],
            ["Оборот", 100, 0],
            ["Дата", "", "Кт", "Дт"],
            ["02.01.24", "", 200, 0],
            ["Оборот", "", 200, 0],
            ["Дата", "Сумма по дебету счёта", "Сумма по кредиту счёта"],
            ["За период", 100, 200],
        ])
        result = process_sheet(sheet)
        self.assertEqual((result.debit, result.credit), (100, 200))
        self.assertIs(result.reconciled, True)

    def test_detached_balance_block_supplies_bank_total_without_adding_operations(self):
        result = process_sheet(GridSheet([
            ["Дата", "По дебету", "По кредиту"],
            ["01.02.2024", 100, 0], ["02.02.2024", 0, 200],
            ["Результаты за период"],
            [None, "Дебет", None, "Кредит"],
            [None, 2, None, 4],
            ["Входящий остаток", 1000, None, 0],
            ["Итого оборотов", 100, None, 200],
            ["Исходящий остаток", 1100, None, 0],
        ]))
        self.assertEqual(len(result.transactions), 2)
        self.assertEqual((result.debit, result.credit), (100, 200))
        self.assertIs(result.reconciled, True)

    def test_fractional_difference_does_not_count_as_reconciled(self):
        result = process_sheet(GridSheet([
            ["Дата", "Дт", "Кт"],
            ["01.01.24", 0, "0,10"],
            ["02.01.24", 0, "0,20"],
            ["Оборот", 0, "0,31"],
        ]))
        self.assertEqual(result.credit, 0.30)
        self.assertIs(result.reconciled, False)

    def test_comma_in_empty_amount_cell_does_not_hide_the_other_amount(self):
        result = process_sheet(GridSheet([
            ["Дата", "Дт", "Кт"],
            ["01.02.2024", ",", "200,32"], ["02.02.2024", "100,31", " , "],
            ["Оборот", "100,31", "200,32"],
        ]))
        self.assertEqual((result.debit, result.credit), (100.31, 200.32))
        self.assertIs(result.reconciled, True)

    def test_unlabelled_tail_is_skipped_only_when_bank_turnover_confirms_it(self):
        for declared, purpose, expected, reconciled in [
            (100, None, 100, True), (150, None, 150, True), (100, "Оплата", 150, False),
        ]:
            with self.subTest(declared=declared, purpose=purpose):
                result = process_sheet(GridSheet([
                    ["Дата", "Дт", "Кт", "Назначение"], ["01.02.2024", 0, 100, "Сбор"],
                    [None, None, 50, purpose],
                    [None, "Сумма по дебету счёта", "Сумма по кредиту счёта"],
                    [None, 0, declared],
                ]))
                self.assertEqual(result.credit, expected)
                self.assertIs(result.reconciled, reconciled)

    def test_recursive_folder_preserves_distinct_and_ambiguous_payments(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            nested = root / "address" / "2024"
            nested.mkdir(parents=True)
            rows = [
                ["Номер счёта", "40702810000000000001"],
                ["Дата", "Номер документа", "Дт", "Кт", "Назначение"],
                ["01.01.24", "11", 0, 100, "Сбор"],
                ["01.01.24", "12", 0, 100, "Сбор"],
            ]
            write_workbook(root / "a.xlsx", rows)
            write_workbook(nested / "b.xlsx", rows[:3] + [["02.01.24", "13", 0, 50, "Сбор"]])
            write_workbook(nested / "c.xlsx", [
                ["Дата", "Дт", "Кт"], ["01.01.24", 0, 100], ["01.01.24", 0, 100],
            ])
            progress = []
            result = process_folder(directory, lambda current, total: progress.append((current, total)))
        self.assertEqual(len(result.files), 3)
        self.assertEqual((result.raw_total_credit, result.total_credit, result.total_deduplicated), (550, 450, 1))
        self.assertEqual(progress, [(0, 3), (3, 3)])

    def test_exact_copy_can_be_removed_but_different_accounts_stay(self):
        with TemporaryDirectory() as directory:
            root = Path(directory)
            for name, account in (("a.xlsx", "40702810000000000001"), ("b.xlsx", "40702810000000000002")):
                write_workbook(root / name, [
                    ["Расчётный счёт", account], ["Дата", "Номер документа", "Дт", "Кт"],
                    ["01.01.24", "23", 0, 100],
                ])
            copyfile(root / "a.xlsx", root / "a-copy.xlsx")
            result = process_folder(directory)
        self.assertEqual((result.raw_total_credit, result.total_credit, result.total_deduplicated), (300, 200, 1))

    def test_partial_coverage_does_not_yield_full_reconciliation(self):
        result = process_sheet(GridSheet([
            ["Дата", "Дт", "Кт"], ["01.01.24", 0, 100], ["Оборот", 0, 100],
            ["Дата", "Дт", "Кт"], ["02.01.24", 0, 200],
        ]))
        self.assertEqual(result.credit, 300)
        self.assertIsNone(result.reconciled)

    def test_pdf_accepts_following_page_but_not_unrelated_table_of_same_width(self):
        def table(rows, top):
            return SimpleNamespace(bbox=(10, top, 400, top + 50), extract=lambda: rows)

        pages = [
            SimpleNamespace(find_tables=lambda: [table([
                ["Дата", "По дебету", "По кредиту", "Назначение"],
                ["01.01.24", "", "100", "Сбор"],
            ], 20)]),
            SimpleNamespace(find_tables=lambda: [
                table([["02.01.24", "", "200", "Сбор"], ["Оборот", "0", "300", ""]], 20),
                table([["03.01.24", "0", "999", "Справочная сумма"]], 200),
            ]),
        ]
        with patch("pdfplumber.open") as pdf_open:
            pdf_open.return_value.__enter__.return_value = SimpleNamespace(pages=pages)
            from app.core.pdf_reader import parse_pdf_file
            result = parse_pdf_file("statement.pdf")
        self.assertEqual(result.total_credit, 300)
        self.assertIs(result.reconciled, True)

    def test_xml_utf8_or_cp1251_with_sparse_and_merged_cells(self):
        template = """<?xml version="1.0" encoding="{encoding}"?>
<Workbook xmlns="urn:schemas-microsoft-com:office:spreadsheet"{namespace}>
<Worksheet ss:Name="Лист"><Table>
<Row><Cell ss:MergeAcross="2"><Data>Шапка</Data></Cell><Cell><Data>Назначение платежа</Data></Cell></Row>
<Row><Cell><Data>Дата совершения операции</Data></Cell><Cell><Data>По дебету</Data></Cell><Cell><Data>По кредиту</Data></Cell></Row>
<Row><Cell><Data>01.01.2024</Data></Cell><Cell ss:Index="3">
<Data>123,45</Data></Cell><Cell><Data>Сбор</Data></Cell></Row>
<Row><Cell><Data>Оборот за период</Data></Cell><Cell/><Cell><Data>123,45</Data></Cell></Row>
</Table></Worksheet></Workbook>"""
        with TemporaryDirectory() as directory:
            for encoding, namespace in [
                ("utf-8", ' xmlns:ss="urn:schemas-microsoft-com:office:spreadsheet"'),
                ("windows-1251", ""),
            ]:
                with self.subTest(encoding=encoding):
                    path = Path(directory) / "statement.xml"
                    path.write_bytes(template.format(encoding=encoding, namespace=namespace).encode(encoding))
                    result = process_file(str(path))
                    self.assertEqual(result.total_credit, 123.45)
                    self.assertIs(result.reconciled, True)


class ReconciliationRetries(unittest.TestCase):
    def test_numeric_credit_under_purpose_header_requires_matching_bank_total(self):
        rows = [
            ["Дата операции", "Реквизиты документа", None, "Сумма операции", None, "Назначение платежа"],
            [None, "номер", "дата", "по дебету", "по кредиту"],
            ["01.01.25", "01", "25", "0-00", None, "150-25", None, "Взносы"],
            ["02.01.25", "01", "26", "5-00", None, "0-00", None, "Комиссия"],
            ["Остаток по счету", "Сумма по дебету счета", "Сумма по кредиту счета"],
            [0, 5, 150.25],
        ]
        with TemporaryDirectory() as directory:
            path = Path(directory) / "bank.xlsx"
            write_workbook(path, rows)
            sheet = process_file(str(path)).sheets[0]
            self.assertTrue(sheet.reconciled)
            self.assertEqual((sheet.credit, sheet.debit), (150.25, 5))
            self.assertEqual(sheet.transactions[0].description, "Взносы")
            rows[-1][-1] = 999
            write_workbook(path, rows)
            self.assertFalse(process_file(str(path)).reconciled)

    def test_formula_tail_and_manual_totals_do_not_duplicate_operations(self):
        from zipfile import ZipFile
        rows = [
            ["Дата", "Дебет", "Кредит", "Назначение"],
            ["01.01.25", None, 150, "Взносы"],
            ["02.01.25", 5, None, "Комиссия"],
            [None, "=SUM(B2:B3)", "=SUM(C2:C3)", None, 5],
            ["Остаток по счету", "Сумма по дебету счета", "Сумма по кредиту счета"],
            [0, 5, 150],
        ]
        with TemporaryDirectory() as directory:
            original = Path(directory) / "source.xlsx"
            path = Path(directory) / "with-cache.xlsx"
            write_workbook(original, rows)
            with ZipFile(original) as source, ZipFile(path, "w") as target:
                for name in source.namelist():
                    data = source.read(name)
                    if name.endswith("/sheet1.xml"):
                        data = data.replace(b"</f><v></v>", b"</f><v>5</v>", 1)
                        data = data.replace(b"</f><v></v>", b"</f><v>150</v>", 1)
                    target.writestr(name, data)
            sheet = process_file(str(path)).sheets[0]
            self.assertTrue(sheet.reconciled)
            self.assertEqual((sheet.credit, sheet.debit), (150, 5))


if __name__ == "__main__":
    unittest.main()
