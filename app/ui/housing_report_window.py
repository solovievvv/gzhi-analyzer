import tkinter as tk
from decimal import Decimal, ROUND_HALF_UP
from tkinter import filedialog, messagebox, simpledialog, ttk

from app.core.bank_housing_report import BANK_FORMULAS, address_key, build_bank_housing_report
from app.core.housing_report import above_threshold, percentage, read_plan
from app.ui import styles


def _number(value):
    if value is None:
        return "—"
    if value != value.quantize(Decimal("0.01")):
        return format(value, ",f").replace(",", " ").replace(".", ",")
    return f"{value.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP):,.2f}".replace(",", " ").replace(".", ",")


def _percent(part, base):
    value = percentage(part, base)
    return "Не рассчитывается" if value is None else _number(value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)) + " %"


class HousingReportWindow(tk.Toplevel):
    def __init__(self, parent, bank_result=None):
        super().__init__(parent)
        self.title("Отчёты по домам")
        self.geometry("1140x660")
        self.minsize(800, 540)
        self.configure(bg=styles.BG)
        self.collections = self.expenses = None
        self.manual_address = ""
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
        ttk.Button(header, text="План расходов…", style="Browse.TButton",
                   command=lambda: self._open(True)).pack(side="right")
        ttk.Button(header, text="Плановый сбор…", style="Browse.TButton",
                   command=self._open).pack(side="right", padx=6)
        self.assign = ttk.Button(header, text="Указать адрес…", command=self._assign, state="disabled")
        self.assign.pack(side="right")

        actions = ttk.Frame(content)
        actions.pack(fill="x", pady=(0, 10))
        self.source = tk.StringVar(value="Рассчитайте выписки в основном окне.")
        ttk.Label(actions, textvariable=self.source, style="Muted.TLabel").pack(side="left")
        self.copy_button = ttk.Button(actions, text="Копировать таблицу", style="Browse.TButton",
                                      command=self._copy, state="disabled")
        self.copy_button.pack(side="right")

        self.plans = tk.StringVar(value="Планы можно добавить в любой момент.")
        ttk.Label(content, textvariable=self.plans, style="Muted.TLabel", wraplength=670).pack(anchor="w", pady=(0, 6))
        self.totals = ttk.Frame(content)
        self.totals.pack(fill="x", pady=(0, 8))
        self.paid_title = tk.StringVar(value="Оплачено по адресам")
        self.repairs_title = tk.StringVar(value="Капремонт по адресам")
        self.paid = self._total_card(self.totals, self.paid_title, 0)
        self.repairs = self._total_card(self.totals, self.repairs_title, 1)
        self.tabs = ttk.Notebook(content, style="Housing.TNotebook")
        self.tabs.pack(fill="both", expand=True)
        self.formulas = [
            BANK_FORMULAS,
            ("Доля долга = долг ÷ плановый сбор × 100%. Доля остатка = сальдо ÷ оплачено × 100%.",
             "Включены дома с любой долей строго выше 60% до округления. Для расчёта нужна положительная база."),
            ("Доля капремонта = расходы на капремонт ÷ оплачено × 100%. Порог строго выше 60% до округления.",
             BANK_FORMULAS[1]),
            ("Доля операции = списание ÷ план расходов × 100%. Порог ≥ 30% проверяется по каждому платежу.",
             "Дважды нажмите строку, чтобы увидеть назначение и источник."),
            ("Спорные назначения, упоминания актов и расхождения с порогом. Двойной щелчок открывает подробности.",),
            ("Сопоставление по адресу. Проверьте населённый пункт, улицу, дом и корпус.",),
        ]
        detail = ("Дата", "Сумма, ₽", "Основание", "План расходов, ₽", "Доля операции", "Назначение", "Источник")
        self.tables = [
            self._table("Дома", ("Кредит, ₽", "Дебет, ₽", "Оплачено, ₽", "Плановый сбор, ₽", "Долг, ₽",
                        "Капремонт, ₽", "План расходов, ₽", "Метод", "Сальдо, ₽", "Дата сальдо", "Проценты, ₽",
                        "Возвраты, ₽", "Вклады / депозиты, ₽", "Файлов", "К проверке", "Без даты"), self.formulas[0]),
            self._table("Долг / остаток > 60%", ("Плановый сбор", "Оплачено", "Долг", "Доля долга", "Сальдо", "Доля остатка"), self.formulas[1]),
            self._table("Ремонт > 60%", ("Капремонт", "Оплачено", "Доля", "Метод"), self.formulas[2]),
            self._table("Расчёт", detail, self.formulas[3]),
            self._table("Проверка", detail, self.formulas[4]),
            self._table("Адреса", ("Источник", "Сумма, ₽", "Причина"), self.formulas[5]),
        ]
        for tree, _ in self.tables[3:5]:
            tree.bind("<Double-1>", self._detail)
        self.feedback = tk.StringVar()
        ttk.Label(content, textvariable=self.feedback, style="Muted.TLabel").pack(anchor="w", pady=(5, 0))
        self.tabs.bind("<<NotebookTabChanged>>", self._show_feedback)
        self.row_counts = [0] * len(self.tables)
        if bank_result is not None:
            self.set_bank_result(bank_result)

    def _total_card(self, parent, title, column):
        parent.columnconfigure(column, weight=1, uniform="housing_totals")
        card = tk.Frame(parent, bg=styles.CARD, highlightthickness=1, highlightbackground=styles.BORDER,
                        padx=14, pady=9)
        card.grid(row=0, column=column, sticky="ew", padx=(8 if column else 0, 0))
        tk.Label(card, textvariable=title, bg=styles.CARD, fg=styles.MUTED, font=("Segoe UI", 9)).pack(anchor="w")
        value = tk.StringVar(value="—")
        tk.Label(card, textvariable=value, bg=styles.CARD, fg=styles.TEXT,
                 font=("Segoe UI", 16, "bold")).pack(anchor="w")
        return value

    def _table(self, name, columns, formulas, identity=("Адрес дома",)):
        frame = ttk.Frame(self.tabs, padding=(0, 6, 0, 0))
        self.tabs.add(frame, text=name)
        formula_box = tk.Frame(frame, bg=styles.CARD, highlightthickness=1, highlightbackground=styles.BORDER,
                               padx=10, pady=6)
        formula_box.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, 6))
        tk.Label(formula_box, text="\n".join(formulas), wraplength=650, justify="left", bg=styles.CARD,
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

    def _open(self, expenses=False):
        path = filedialog.askopenfilename(parent=self, filetypes=[("План Excel", "*.xlsx")])
        if not path:
            return
        try:
            plan = read_plan(path, expenses)
            collections = self.collections if expenses else plan
            costs = plan if expenses else self.expenses
            self._refresh(collections, costs)
            self.tabs.select(0)
        except Exception as error:
            messagebox.showerror("Не удалось загрузить план", str(error), parent=self)

    def _assign(self):
        value = simpledialog.askstring("Адрес счёта", "Адрес для всех выписок этого счёта", parent=self)
        if value and value.strip():
            self.manual_address = value.strip()
            self._refresh(self.collections, self.expenses)

    def set_bank_result(self, result):
        self.bank_result = result
        self.manual_address = ""
        self._refresh(self.collections, self.expenses)

    def _refresh(self, collections, expenses):
        report = build_bank_housing_report(self.bank_result, collections=collections, expenses=expenses,
                                           manual_address=self.manual_address) if self.bank_result else None
        self.collections, self.expenses = collections, expenses
        self.bank_report = report
        self.row_counts = [0] * len(self.tables)
        for tree, _ in self.tables:
            tree.delete(*tree.get_children())
        houses = report.houses if report else ()
        keys = {address_key(h.address) for h in houses if h.address}
        labels = []
        for title, plan in (("Сбор", collections), ("Расходы", expenses)):
            if not plan:
                continue
            matched = keys.intersection(plan.values)
            labels.append(f"{title} · {plan.period} · совпало {len(matched)} из {len(houses)} домов · строк {len(plan.values)}")
            for key, name in plan.addresses.items():
                if key not in keys or plan.values[key] is None:
                    reason = "Нет суммы" if plan.values[key] is None else "Нет выписки с таким адресом"
                    self._add(5, (name, title, _number(plan.values[key]), reason))
            for house in houses:
                if address_key(house.address) not in plan.values:
                    self._add(5, (house.address or "Без адреса", title, "—", "Адрес не найден в плане"))
        self.plans.set("   |   ".join(labels) or "Планы можно добавить в любой момент.")
        if report:
            dates = f" · {report.first_date:%d.%m.%Y} – {report.last_date:%d.%m.%Y}" if report.first_date else ""
            self.source.set(f"Выписки · файлов {sum(h.files for h in houses)}{dates}")
        single_account = False
        can_assign = len(houses) == 1 and (not houses[0].address or self.manual_address)
        if can_assign:
            files = getattr(self.bank_result, "files", [self.bank_result])
            accounts = {s.statement_account for f in files for s in f.sheets if s.transactions or s.deposits}
            single_account = len(accounts) == 1 and None not in accounts
            can_assign = single_account or (len(files) == 1 and accounts == {None})
        self.assign.configure(state="normal" if can_assign else "disabled")
        by_account = single_account and not houses[0].address
        scope = "по счёту" if by_account else "по адресам"
        self.paid_title.set(f"Оплачено {scope}")
        self.repairs_title.set(f"Капремонт {scope}")
        included = [h for h in houses if h.operations and (h.address or by_account)]
        self.paid.set(_number(sum(h.paid for h in included)) + " ₽" if included else "—")
        self.repairs.set(_number(sum(h.repair_payments for h in included)) + " ₽" if included else "—")
        for h in houses:
            name = h.address or "Без адреса"
            method = "≥ 30% плана" if h.expense_plan and h.expense_plan > 0 else "По назначению"
            self._add(0, (name, _number(h.incoming), _number(h.outgoing), _number(h.paid), _number(h.collection),
                          _number(h.debt), _number(h.repair_payments), _number(h.expense_plan), method,
                          _number(h.balance), h.balance_date.strftime("%d.%m.%Y") if h.balance_date else "—",
                          _number(h.interest), _number(h.refunds), _number(h.deposits), h.files, h.files_for_review, h.undated_rows))
            if not h.address:
                continue
            if above_threshold(h.debt, h.collection) or above_threshold(h.balance, h.paid):
                self._add(1, (name, _number(h.collection), _number(h.paid), _number(h.debt),
                              _percent(h.debt, h.collection), _number(h.balance), _percent(h.balance, h.paid)))
            if above_threshold(h.repair_payments, h.paid):
                self._add(2, (name, _number(h.repair_payments), _number(h.paid), _percent(h.repair_payments, h.paid), method))
        for d in report.details if report else ():
            values = (d.address or "Без адреса", d.date.strftime("%d.%m.%Y") if d.date else "—",
                      _number(d.amount), d.reason, _number(d.expense_plan), _percent(d.amount, d.expense_plan),
                      d.description, d.source)
            self._add(3, values)
            if d.review:
                self._add(4, values)
        self._show_feedback()

    def _add(self, index, values):
        tree, _ = self.tables[index]
        tags = ("alt",) if self.row_counts[index] % 2 else ()
        tree.insert("", "end", values=values, tags=tags)
        self.row_counts[index] += 1

    def _detail(self, event):
        tree = event.widget
        row = tree.identify_row(event.y)
        if row:
            values = tree.item(row, "values")
            messagebox.showinfo("Операция", "\n".join(values), parent=self)

    def _show_feedback(self, _event=None):
        count = self.row_counts[self.tabs.index("current")]
        status = f"Строк в таблице — {count}"
        if self.row_counts[5] and self.tabs.index("current") != 5:
            status += f"  ·  Несовпадения и пропуски на вкладке «Адреса» — {self.row_counts[5]}"
        self.feedback.set(status)
        self.copy_button.configure(state="normal" if count else "disabled")

    def _copy(self):
        index = self.tabs.index("current")
        tree, headings = self.tables[index]
        rows = [self.source.get(), self.plans.get(), *self.formulas[index], "", "\t".join(headings)]
        for row in tree.get_children():
            rows.append("\t".join(str(value).replace("\t", " ").replace("\n", " ").replace("\r", " ") for value in tree.item(row, "values")))
        self.clipboard_clear()
        self.clipboard_append("\n".join(rows))
        self.update_idletasks()
        self.feedback.set("Таблица и формулы скопированы")
