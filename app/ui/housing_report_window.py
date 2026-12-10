import tkinter as tk
from collections import Counter
from datetime import datetime
from decimal import Decimal, ROUND_HALF_UP
from tkinter import filedialog, messagebox, ttk

from app.core.bank_housing_report import BANK_FORMULAS, address_key, build_bank_housing_report
from app.core.housing_report import FORMULAS, percentage, read_housing_report
from app.ui import styles


def _number(value):
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}".replace(",", " ").replace(".", ",")


def _percent(part, base):
    value = percentage(part, base)
    return "Не рассчитывается" if value is None else _number(value) + " %"


class HousingReportWindow(tk.Toplevel):
    def __init__(self, parent, bank_result=None):
        super().__init__(parent)
        self.title("Отчёты по домам")
        self.geometry("1140x660")
        self.minsize(720, 510)
        self.configure(bg=styles.BG)
        self.report = None
        self.bank_result = None
        self.bank_report = None
        self.protocol("WM_DELETE_WINDOW", self.withdraw)

        style = ttk.Style(self)
        style.configure("Housing.TNotebook", background=styles.BG, borderwidth=0)
        style.configure("Housing.TNotebook.Tab", background=styles.BG, foreground=styles.MUTED,
                        padding=(12, 8), font=("Segoe UI", 9, "bold"))
        style.map("Housing.TNotebook.Tab", background=[("selected", styles.CARD)],
                  foreground=[("selected", styles.ACCENT)])

        content = ttk.Frame(self, padding=(20, 16))
        content.pack(fill="both", expand=True)
        header = ttk.Frame(content)
        header.pack(fill="x", pady=(0, 10))
        ttk.Label(header, text="Отчёты по домам", style="Header.TLabel").pack(side="left")
        ttk.Button(header, text="Добавить начисления и КС-2…", style="Browse.TButton",
                   command=self._open).pack(side="right")

        actions = ttk.Frame(content)
        actions.pack(fill="x", pady=(0, 10))
        self.source = tk.StringVar(value="Рассчитайте выписки в основном окне.")
        ttk.Label(actions, textvariable=self.source, style="Muted.TLabel").pack(side="left")
        self.copy_button = ttk.Button(actions, text="Копировать таблицу", style="Browse.TButton",
                                      command=self._copy, state="disabled")
        self.copy_button.pack(side="right")

        self.totals = ttk.Frame(content)
        self.accrued = self._total_card(self.totals, "Начислено по XLSX", 0)
        self.paid = self._total_card(self.totals, "Оплачено по XLSX", 1)
        self.bank_totals = ttk.Frame(content)
        self.contributions = self._total_card(self.bank_totals, "Распознанные взносы по адресам", 0)
        self.repair_payments = self._total_card(self.bank_totals, "Распознанная оплата капремонта по адресам", 1)

        self.tabs = ttk.Notebook(content, style="Housing.TNotebook")
        self.tabs.pack(fill="both", expand=True)
        self.tables = [
            self._table("Из выписок", ("Поступления, ₽", "Списания, ₽", "Взносы*, ₽", "Оплата капремонта*, ₽",
                                       "На счёте, ₽", "Дата сальдо", "Файлов", "К проверке", "Строк без даты"),
                        BANK_FORMULAS, identity=("Адрес дома / папка",)),
            self._table("С начислениями (XLSX)", ("Начислено, ₽", "Оплачено, ₽", "Долг, ₽", "Доля долга",
                                      "На счёте, ₽", "Доля остатка", "КС-2, ₽", "Доля по КС-2",
                                      "Взносы из выписок, ₽", "Сальдо из выписок, ₽"),
                        ("Основные показатели — из XLSX. Банковские взносы показаны рядом по совпавшим адресам до даты отчёта.",
                         "Банковское сальдо показано при совпадении даты. Банк и XLSX могут охватывать разные периоды.")),
            self._table("Долг или остаток > 60%", ("Начислено, ₽", "Оплачено, ₽", "Долг, ₽", "Доля долга",
                                                  "На счёте, ₽", "Доля остатка", "Что выше 60%"),
                        (*FORMULAS[:2], FORMULAS[-1])),
            self._table("Капремонт по КС-2 > 60%", ("КС-2, ₽", "Оплачено, ₽", "Доля по КС-2"),
                        FORMULAS[2:]),
        ]
        self.feedback = tk.StringVar()
        ttk.Label(content, textvariable=self.feedback, style="Muted.TLabel").pack(anchor="w", pady=(5, 0))
        for i in range(1, len(self.tables)):
            self.tabs.tab(i, state="disabled")
        self.tabs.bind("<<NotebookTabChanged>>", self._show_feedback)
        if bank_result is not None:
            self.set_bank_result(bank_result)

    def _total_card(self, parent, title, column):
        parent.columnconfigure(column, weight=1, uniform="housing_totals")
        card = tk.Frame(parent, bg=styles.CARD, highlightthickness=1, highlightbackground=styles.BORDER,
                        padx=14, pady=9)
        card.grid(row=0, column=column, sticky="ew", padx=(8 if column else 0, 0))
        tk.Label(card, text=title, bg=styles.CARD, fg=styles.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        value = tk.StringVar(value="—")
        tk.Label(card, textvariable=value, bg=styles.CARD, fg=styles.TEXT,
                 font=("Segoe UI", 16, "bold")).pack(anchor="w")
        return value

    def _table(self, name, columns, formulas, identity=("Муниципалитет", "Адрес дома")):
        frame = ttk.Frame(self.tabs, padding=(0, 6, 0, 0))
        self.tabs.add(frame, text=name)
        formula_box = tk.Frame(frame, bg=styles.CARD, highlightthickness=1, highlightbackground=styles.BORDER,
                               padx=10, pady=6)
        formula_box.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        tk.Label(formula_box, text="\n".join(formulas), wraplength=635, justify="left", bg=styles.CARD,
                 fg=styles.TEXT, font=("Segoe UI", 9)).pack(anchor="w")
        names = (*identity, *columns)
        tree = ttk.Treeview(frame, columns=tuple(range(len(names))), show="headings", selectmode="browse",
                            style="Results.Treeview")
        tree.tag_configure("alt", background=styles.ROW_ALT)
        for i, title in enumerate(names):
            tree.heading(str(i), text=title)
            width = 280 if i == len(identity) - 1 else 172 if i < len(identity) else max(132, len(title) * 8)
            tree.column(str(i), width=width, stretch=i == len(identity) - 1, anchor="w" if i < len(identity) else "e")
        vertical = ttk.Scrollbar(frame, orient="vertical", command=tree.yview)
        horizontal = ttk.Scrollbar(frame, orient="horizontal", command=tree.xview)
        tree.configure(yscrollcommand=vertical.set, xscrollcommand=horizontal.set)
        tree.grid(row=1, column=0, sticky="nsew")
        vertical.grid(row=1, column=1, sticky="ns")
        horizontal.grid(row=2, column=0, sticky="ew")
        frame.rowconfigure(1, weight=1)
        frame.columnconfigure(0, weight=1)
        return tree, names

    def _open(self):
        path = filedialog.askopenfilename(parent=self, filetypes=[("Отчёт Excel", "*.xlsx")])
        if path:
            try:
                self._populate(read_housing_report(path))
                self.tabs.select(1)
            except Exception as error:
                messagebox.showerror("Не удалось загрузить отчёт", str(error), parent=self)

    def set_bank_result(self, result):
        self.bank_result = result
        self.bank_report = build_bank_housing_report(result)
        addressed = [house for house in self.bank_report.houses if house.address and house.operations]
        self.contributions.set(_number(sum((h.contributions for h in addressed), Decimal(0))) + " ₽" if addressed else "—")
        self.repair_payments.set(_number(sum((h.repair_payments for h in addressed), Decimal(0))) + " ₽" if addressed else "—")
        tree, _ = self.tables[0]
        tree.delete(*tree.get_children())
        for i, house in enumerate(self.bank_report.houses):
            tree.insert("", "end", values=(house.address or "Без адреса", _number(house.incoming),
                                             _number(house.outgoing), _number(house.contributions),
                                             _number(house.repair_payments),
                                             _number(house.balance) if house.balance is not None else "—",
                                             house.balance_date.strftime("%d.%m.%Y") if house.balance_date else "—",
                                             house.files, house.files_for_review, house.undated_rows),
                        tags=("alt",) if i % 2 else ())
        if self.report:
            self._populate(self.report)
        self._show_feedback()

    def _populate(self, report):
        self.report = report
        cutoff = datetime.strptime(report.as_of, "%d.%m.%Y").date()
        bank_matches = build_bank_housing_report(self.bank_result, cutoff).unique_addresses() if self.bank_result else {}
        address_counts = Counter(address_key(h.address) for h in report.houses)
        all_rows, balances, works = (tree for tree, _ in self.tables[1:])
        for tree, _ in self.tables[1:]:
            tree.delete(*tree.get_children())

        for i, house in enumerate(report.houses):
            identity = (house.municipality, house.address)
            balance = (_number(house.accrued), _number(house.paid),
                       _number(house.debt), _percent(house.debt, house.accrued),
                       _number(house.balance), _percent(house.balance, house.paid))
            key = address_key(house.address)
            bank = bank_matches.get(key) if address_counts[key] == 1 else None
            paid = _number(bank.contributions) if bank and bank.operations else "—"
            bank_balance = _number(bank.balance) if bank and bank.balance_date == cutoff else "—"
            all_rows.insert("", "end", values=(*identity, *balance, _number(house.accepted_works),
                                                _percent(house.accepted_works, house.paid), paid, bank_balance),
                            tags=("alt",) if i % 2 else ())
        relevant = [house for house in report.houses if house.high_debt or house.high_balance]
        relevant.sort(key=lambda h: max(
            percentage(h.debt, h.accrued) if h.high_debt else Decimal(0),
            percentage(h.balance, h.paid) if h.high_balance else Decimal(0),
        ), reverse=True)
        for i, house in enumerate(relevant):
            kind = "Долг и остаток" if house.high_debt and house.high_balance else "Долг" if house.high_debt else "Остаток"
            balances.insert("", "end", values=(house.municipality, house.address, _number(house.accrued),
                                                _number(house.paid), _number(house.debt), _percent(house.debt, house.accrued),
                                                _number(house.balance), _percent(house.balance, house.paid), kind),
                            tags=("alt",) if i % 2 else ())

        expenses = sorted((house for house in report.houses if house.high_accepted_works),
                          key=lambda h: percentage(h.accepted_works, h.paid), reverse=True)
        for i, house in enumerate(expenses):
            works.insert("", "end", values=(house.municipality, house.address, _number(house.accepted_works),
                                             _number(house.paid), _percent(house.accepted_works, house.paid)),
                         tags=("alt",) if i % 2 else ())

        self.accrued.set(_number(report.total_accrued) + " ₽")
        self.paid.set(_number(report.total_paid) + " ₽")
        self.tabs.tab(1, state="normal")
        self.tabs.tab(2, state="normal", text=f"Долг или остаток > 60% ({len(relevant)})")
        self.tabs.tab(3, state="normal", text=f"Капремонт по КС-2 > 60% ({len(expenses)})")
        self._show_feedback()

    def _show_feedback(self, _event=None):
        index = self.tabs.index("current")
        tree, _ = self.tables[index]
        if index == 0:
            self.totals.pack_forget()
            bank = self.bank_report
            if bank:
                self.bank_totals.pack(fill="x", pady=(0, 12), before=self.tabs)
                dates = (f" · операции {bank.first_date:%d.%m.%Y} – {bank.last_date:%d.%m.%Y}"
                         if bank.first_date and bank.last_date else "")
                self.source.set(f"Из выписок: {sum(h.files for h in bank.houses)} файлов{dates}")
            else:
                self.source.set("Рассчитайте выписки в основном окне.")
            self.feedback.set("")
        elif self.report:
            self.bank_totals.pack_forget()
            self.totals.pack(fill="x", pady=(0, 12), before=self.tabs)
            self.source.set(f"Из XLSX на {self.report.as_of} · домов: {len(self.report.houses)}")
            self.feedback.set("Нет домов, удовлетворяющих условию." if not tree.get_children() else "")
        self.copy_button.configure(state="normal" if tree.get_children() else "disabled")

    def _copy(self):
        index = self.tabs.index("current")
        tree, headings = self.tables[index]
        summary = self.source.get()
        if index:
            summary += f" · начислено {self.accrued.get()} · оплачено {self.paid.get()}"
        rows = [summary, *(FORMULAS if index else BANK_FORMULAS), "", "\t".join(headings)]
        for row in tree.get_children():
            rows.append("\t".join(str(value).replace("\t", " ").replace("\n", " ") for value in tree.item(row, "values")))
        self.clipboard_clear()
        self.clipboard_append("\n".join(rows))
        self.update_idletasks()
        self.feedback.set("Таблица и формулы скопированы")
