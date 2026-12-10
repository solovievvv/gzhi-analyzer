import tkinter as tk
from decimal import Decimal, ROUND_HALF_UP
from tkinter import filedialog, messagebox, ttk

from app.core.housing_report import FORMULAS, percentage, read_housing_report


def _number(value):
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}".replace(",", " ").replace(".", ",")


def _percent(part, base):
    value = percentage(part, base)
    return "Не рассчитывается" if value is None else _number(value) + " %"


class HousingReportWindow(tk.Toplevel):
    def __init__(self, parent):
        super().__init__(parent)
        self.title("Отчёты по домам")
        self.geometry("1140x660")
        self.minsize(720, 440)
        self.report = None

        content = ttk.Frame(self, padding=14)
        content.pack(fill="both", expand=True)
        actions = ttk.Frame(content)
        actions.pack(fill="x")
        ttk.Button(actions, text="Загрузить отчёт XLSX…", command=self._open).pack(side="left")
        self.copy_button = ttk.Button(actions, text="Копировать таблицу", command=self._copy, state="disabled")
        self.copy_button.pack(side="right")
        self.summary = tk.StringVar(value="Выберите XLSX со сведениями о поступлении взносов.")
        ttk.Label(content, textvariable=self.summary).pack(anchor="w", pady=10)

        self.tabs = ttk.Notebook(content)
        self.tabs.pack(fill="both", expand=True)
        self.tables = [
            self._table("Все дома", ("Начислено, ₽", "Оплачено, ₽", "Долг, ₽", "Доля долга",
                                      "Сальдо, ₽", "Доля остатка", "КС-2, ₽", "Доля по КС-2")),
            self._table("Долг или остаток > 60%", ("Начислено, ₽", "Оплачено, ₽", "Долг, ₽", "Доля долга",
                                                  "Сальдо, ₽", "Доля остатка", "Что выше 60%")),
            self._table("Капремонт по КС-2 > 60%", ("КС-2, ₽", "Оплачено, ₽", "Доля по КС-2")),
        ]
        for formula in FORMULAS:
            ttk.Label(content, text=formula, wraplength=680, justify="left").pack(anchor="w", pady=(3, 0))

    def _table(self, name, columns):
        frame = ttk.Frame(self.tabs, padding=(0, 5))
        self.tabs.add(frame, text=name)
        names = ("Муниципальное образование", "Адрес дома", *columns)
        tree = ttk.Treeview(frame, columns=tuple(range(len(names))), show="headings", selectmode="browse")
        for i, title in enumerate(names):
            tree.heading(str(i), text=title)
            tree.column(str(i), width=180 if i == 0 else 300 if i == 1 else 132,
                        stretch=i == 1, anchor="w" if i < 2 else "e")
        vertical = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=0, column=0, sticky="nsew")
        vertical.grid(row=0, column=1, sticky="ns")
        horizontal.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree, names

    def _open(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("Отчёт Excel", "*.xlsx")])
        if path:
            try:
                self._populate(read_housing_report(path))
            except Exception as error:
                messagebox.showerror("Не удалось загрузить отчёт", str(error), parent=self)

    def _populate(self, report):
        self.report = report
        all_rows, balances, works = (tree for tree, _ in self.tables)
        for tree, _ in self.tables:
            tree.delete(*tree.get_children())

        for house in report.houses:
            identity = (house.municipality, house.address)
            balance = (_number(house.accrued), _number(house.paid),
                       _number(house.debt), _percent(house.debt, house.accrued),
                       _number(house.balance), _percent(house.balance, house.paid))
            all_rows.insert("", "end", values=(*identity, *balance, _number(house.accepted_works),
                                                _percent(house.accepted_works, house.paid)))
        relevant = [house for house in report.houses if house.high_debt or house.high_balance]
        relevant.sort(key=lambda h: max(
            percentage(h.debt, h.accrued) if h.high_debt else Decimal(0),
            percentage(h.balance, h.paid) if h.high_balance else Decimal(0),
        ), reverse=True)
        for house in relevant:
            kind = "Долг и остаток" if house.high_debt and house.high_balance else "Долг" if house.high_debt else "Остаток"
            balances.insert("", "end", values=(house.municipality, house.address, _number(house.accrued),
                                                _number(house.paid), _number(house.debt), _percent(house.debt, house.accrued),
                                                _number(house.balance), _percent(house.balance, house.paid), kind))

        expenses = sorted((house for house in report.houses if house.high_accepted_works),
                          key=lambda h: percentage(h.accepted_works, h.paid), reverse=True)
        for house in expenses:
            works.insert("", "end", values=(house.municipality, house.address, _number(house.accepted_works),
                                             _number(house.paid), _percent(house.accepted_works, house.paid)))

        self.summary.set(f"На {report.as_of} · домов: {len(report.houses)} · "
                         f"начислено {_number(report.total_accrued)} ₽ · оплачено {_number(report.total_paid)} ₽")
        self.tabs.tab(1, text=f"Долг или остаток > 60% ({len(relevant)})")
        self.tabs.tab(2, text=f"Капремонт по КС-2 > 60% ({len(expenses)})")
        self.copy_button.configure(state="normal")

    def _copy(self):
        index = self.tabs.index("current")
        tree, headings = self.tables[index]
        rows = [self.summary.get(), *FORMULAS, "", "\t".join(headings)]
        for row in tree.get_children():
            rows.append("\t".join(str(value).replace("\t", " ").replace("\n", " ") for value in tree.item(row, "values")))
        self.clipboard_clear()
        self.clipboard_append("\n".join(rows))
        self.update_idletasks()
