import tkinter as tk
import tkinter.ttk as ttk
from tkinter import messagebox
import threading

from app import __version__
from app.ui import styles
from app.ui.housing_report_window import HousingReportWindow
from app.ui.widgets.file_picker import FilePicker
from app.ui.widgets.stat_cards import StatCards
from app.ui.widgets.results_table import ResultsTable, ICON_SUCCESS, COPY_REVERT_MS
from app.core.reader import process_file, process_folder


class AppWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"Анализ дебета и кредита · v{__version__}")
        self.geometry("920x620")
        self.minsize(720, 500)
        self.configure(bg=styles.BG)
        styles.apply(self)
        self._housing_report_window = None
        self._bank_result = None
        self._build()

    def _build(self):
        pad = tk.Frame(self, bg=styles.BG, padx=20, pady=16)
        pad.pack(fill="both", expand=True)

        # Заголовок
        tk.Label(pad, text=f"Анализ дебета и кредита · v{__version__}",
                 font=("Segoe UI", 13, "bold"),
                 bg=styles.BG, fg=styles.TEXT).pack(anchor="w")
        tk.Label(pad,
                 text="Выберите файл выписки или папку — приложение найдёт столбцы и подсчитает итоги.",
                 bg=styles.BG, fg=styles.MUTED,
                 font=("Segoe UI", 9)).pack(anchor="w", pady=(2, 12))

        # Выбор файла / папки
        self.file_picker = FilePicker(pad)
        self.file_picker.pack(fill="x", pady=(0, 12))

        # Панель действий: Рассчитать + статус + Копировать всё
        btn_row = tk.Frame(pad, bg=styles.BG)
        btn_row.pack(fill="x", pady=(0, 16))

        self.analyze_btn = ttk.Button(btn_row, text="Рассчитать",
                                      style="Accent.TButton",
                                      command=self._start)
        self.analyze_btn.pack(side="left")

        self._status_var = tk.StringVar()
        # Кнопка «Копировать всё» — справа
        self._copy_all_var = tk.StringVar(value="Копировать всё")
        self.copy_all_btn = ttk.Button(btn_row,
                                       textvariable=self._copy_all_var,
                                       style="Browse.TButton",
                                       command=self._copy_all,
                                       state="disabled")
        self.copy_all_btn.pack(side="right")
        ttk.Button(btn_row, text="Отчёты по домам", style="Browse.TButton",
                   command=self._show_housing_report).pack(side="right", padx=(0, 8))
        tk.Label(pad, textvariable=self._status_var, anchor="w", justify="left",
                 bg=styles.BG, fg=styles.MUTED, font=("Segoe UI", 9)).pack(fill="x", pady=(0, 6))

        # Карточки
        self.stat_cards = StatCards(pad)
        self.stat_cards.pack(fill="x", pady=(0, 12))

        # Таблица
        self.table = ResultsTable(pad)
        self.table.pack(fill="both", expand=True)

    # ── Рассчитать ────────────────────────────────────────────────────────────

    def _show_housing_report(self):
        window = self._housing_report_window
        if window is None or not window.winfo_exists():
            self._housing_report_window = HousingReportWindow(self, self._bank_result)
        else:
            window.deiconify()
            window.lift()

    def _set_housing_result(self, result):
        self._bank_result = result
        window = self._housing_report_window
        if window is not None and window.winfo_exists():
            window.set_bank_result(result)

    def _start(self):
        path = self.file_picker.path
        if not path:
            messagebox.showwarning("Не выбрано",
                                   "Укажите путь к файлу или папке.")
            return
        self.analyze_btn.configure(state="disabled")
        self.copy_all_btn.configure(state="disabled")
        self._status_var.set("Обработка…")
        self.table.clear()
        self.stat_cards.reset()

        mode = self.file_picker.mode
        threading.Thread(target=self._run, args=(path, mode), daemon=True).start()

    def _run(self, path: str, mode: str):
        try:
            if mode == FilePicker.MODE_FILE:
                result = process_file(path)
                self.after(0, self._show_file, result)
            else:
                result = process_folder(path, self._folder_progress)
                self.after(0, self._show_folder, result)
        except Exception as e:
            self.after(0, self._error, str(e))

    def _folder_progress(self, current, total):
        self.after(0, self._status_var.set, f"Обработка выписок · {current} из {total}")

    def _show_file(self, result):
        self._set_housing_result(result)
        self.table.populate_file(result)
        if result.status == "ok":
            self.stat_cards.update(result.total_debit, result.total_credit, result.total_difference)
        n = len(result.sheets)
        status = result.status_label
        if result.status == "ok":
            status = result.reconcile_label
            if result.has_errors:
                status += " · неполный результат"
        self._status_var.set(f"{status} · листов: {n}")
        self.analyze_btn.configure(state="normal")
        self.copy_all_btn.configure(state="normal")

    def _show_folder(self, result):
        self._set_housing_result(result)
        self.table.populate_folder(result)
        self.stat_cards.update(result.total_debit,
                               result.total_credit,
                               result.total_difference)
        files = result.files
        calculated = sum(file.status == "ok" for file in files)
        needs_review = sum(file.status != "ok" or file.has_errors or file.reconciled is not True
                           or file.possible_duplicate_count > 0 for file in files)
        status = f"Файлов: {len(files)} · посчитано: {calculated} · к проверке: {needs_review}"
        if result.total_deduplicated:
            raw_debit = f"{result.raw_total_debit:,.2f}".replace(",", " ").replace(".", ",")
            raw_credit = f"{result.raw_total_credit:,.2f}".replace(",", " ").replace(".", ",")
            status += (f" · исключено повторов: {result.total_deduplicated}"
                       f"\nДо удаления повторов · дебет {raw_debit} · кредит {raw_credit}")
        self._status_var.set(status)
        self.analyze_btn.configure(state="normal")
        self.copy_all_btn.configure(state="normal")

    def _error(self, message: str):
        self._status_var.set("Ошибка при обработке")
        self.analyze_btn.configure(state="normal")
        messagebox.showerror("Ошибка", message)

    # ── Копировать всё ────────────────────────────────────────────────────────

    def _copy_all(self):
        """Копирует всю таблицу как TSV в буфер обмена."""
        tsv = self.table.get_all_as_tsv()
        if not tsv.strip():
            return

        self.clipboard_clear()
        self.clipboard_append(tsv)
        self.update()

        # Кратковременная обратная связь
        self._copy_all_var.set(f"{ICON_SUCCESS} Скопировано")
        self.after(COPY_REVERT_MS,
                   lambda: self._copy_all_var.set("Копировать всё"))
