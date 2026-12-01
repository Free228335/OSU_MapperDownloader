"""
Графическое приложение для скачивания карт из osu! (Most Played и рекорды).

Запуск: osu_most_played_gui.py  (или run_gui.bat)
Логика скачивания — в download_most_played.py (CLI), тут только интерфейс.
"""

from __future__ import annotations

import json
import os
import queue
import re
import subprocess
import sys
import threading
import traceback

import tkinter as tk
from tkinter import filedialog, messagebox, scrolledtext, ttk

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CLI_PATH = os.path.join(SCRIPT_DIR, "download_most_played.py")
PYTHON = sys.executable
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

KIND_LABELS = {
    "Больше всех сыграно (Most Played)": "most-played",
    "Рекорды: лучшие результаты (best)": "best",
    "Рекорды: первые места (#1)": "firsts",
    "Всё сразу: Most Played + лучшие + первые места": "all",
}
MODE_LABELS = {
    "Основной режим профиля": None,
    "osu! (standard)": "osu",
    "osu!taiko": "taiko",
    "osu!catch": "fruits",
    "osu!mania": "mania",
}

GUIDE = """OSU_MapperDownloader — автор Free228335 (https://github.com/Free228335)

Как получить Client ID и Client Secret

1. Войди на osu.ppy.sh под своим аккаунтом (логин/пароль — как в игре).
2. Открой настройки: https://osu.ppy.sh/home/account/edit
   (аватар справа вверху -> Settings).
3. Прокрути вниз до раздела OAuth -> New OAuth Application.
      Application name: любое, например "Most Played Downloader"
      Redirect URL:     http://localhost
4. Нажми Create и скопируй Client ID и Client Secret.
5. Вставь их в «Шаг 1» и нажми «Сохранить».

Ключи хранятся локально в osu_config.json рядом со скриптом.
Client Secret — это пароль приложения: никому его не отправляй.

Что качает

• Больше всех сыграно — весь список Most Played (может быть 1000+ карт).
• Рекорды: лучшие результаты — лучшие скоры (по 100 за страницу).
• Рекорды: первые места — карты, где ты #1.
• Всё сразу — три списка вместе, без повторов.

Сколько карт в профиле

Впиши ник и нажми «Проверить» (или Enter в поле ника) — приложение посчитает
карты в профиле и покажет: Most Played, рекорды и №1, а также общее число
без повторов. На большом профиле подсчёт занимает до минуты — цифры растут
в процессе.

После этого «Начать» скачивает уже готовый список и не тратит время на
повторный сбор.

Папка Songs

Скрипт сам находит установленный osu! (D:\\osu!\\Songs и т.п.) и пропускает
карты, которые уже стоят. Если osu! лежит нестандартно — укажи папку Songs
вручную, она запомнится.

Куда качается

По умолчанию папка beatmap_downloads рядом со скриптом. Потом просто выдели
все .osz и перетащи в окно osu! (или открой двойным щелчком).

Если что-то не скачалось

В конце появится download_errors.txt: нумерованный список со ссылками на osu!
и зеркала. Нажми «Повторить ошибки» — скрипт попробует их снова.

Лимиты зеркал

Зеркала ограничивают число скачиваний (обычно на час, сброс в начале часа).
Если все заняты, приложение само подождёт (до 65 минут) и докачает отложенные
карты — в журнале будет строка «Зеркала в лимите. Жду N с…». Остановить
ожидание можно кнопкой «Стоп».
"""


def _enable_dpi() -> None:
    if os.name != "nt":
        return
    try:
        import ctypes

        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass


class App(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("OSU_MapperDownloader")
        self.geometry("1120x820")
        self.minsize(980, 720)

        self.proc: subprocess.Popen | None = None
        self.events: queue.Queue = queue.Queue()
        self.core = None
        self.total_planned = 0
        self._entries_cache: dict[str, list] = {}
        self._cache_key = None
        self._counts: dict[str, tuple[str, int]] = {}

        self._make_style()
        self._build_ui()
        self.after(60, self._poll_events)

        if not self._load_core():
            self._error(
                "Не удалось загрузить download_most_played.py.\n"
                "Проверь, что рядом лежит download_most_played.py и установлены\n"
                "пакеты: pip install osu.py requests"
            )
            return

        self._load_settings()
        self._detect_songs()
        self._refresh_retry_state()

    # ------------------------------------------------------------------ стиль

    def _make_style(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        base = ("Segoe UI", 10)
        style.configure(".", font=base, padding=2)
        style.configure("Header.TLabel", font=("Segoe UI Semibold", 15))
        style.configure("Sub.TLabel", font=("Segoe UI", 9), foreground="#666666")
        style.configure("Step.TLabelframe.Label", font=("Segoe UI Semibold", 10))
        style.configure("Go.TButton", font=("Segoe UI Semibold", 10), padding=(12, 6))
        style.configure("Ok.TLabel", foreground="#137333")
        style.configure("Warn.TLabel", foreground="#b06000")

    # ------------------------------------------------------------------- view

    def _build_ui(self) -> None:
        header = ttk.Frame(self, padding=(14, 10, 14, 4))
        header.pack(fill="x")
        ttk.Label(header, text="Скачивание карт из osu!", style="Header.TLabel").pack(anchor="w")
        ttk.Label(
            header,
            text="Most Played и рекорды → .osz файлы → перетащить в osu!   ·   автор: Free228335",
            style="Sub.TLabel",
        ).pack(anchor="w")

        body = ttk.Frame(self, padding=(14, 4, 14, 4))
        body.pack(fill="both", expand=True)

        left = ttk.Frame(body)
        left.pack(side="left", fill="y")
        right = ttk.LabelFrame(body, text="Журнал", padding=8)
        right.pack(side="left", fill="both", expand=True, padx=(12, 0))

        self._build_step1(left)
        self._build_step2(left)
        self._build_step3(left)
        self._build_step4(left)

        self.log_text = scrolledtext.ScrolledText(right, wrap="word", height=28, font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True)
        self.log_text.configure(state="disabled")

        log_buttons = ttk.Frame(right)
        log_buttons.pack(fill="x", pady=(6, 0))
        ttk.Button(log_buttons, text="Открыть папку с картами", command=self._open_out_dir).pack(side="left")
        ttk.Button(log_buttons, text="Очистить журнал", command=self._clear_log).pack(side="left", padx=6)
        ttk.Button(log_buttons, text="Инструкция", command=self._show_guide).pack(side="right")

    def _build_step1(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Шаг 1. Ключи osu! API", style="Step.TLabelframe", padding=8)
        box.pack(fill="x", pady=(0, 8))

        ttk.Label(
            box,
            text="Войди на osu.ppy.sh -> Settings -> OAuth -> New OAuth Application,\n"
                 "скопируй Client ID и Client Secret (Redirect URL: http://localhost).",
            style="Sub.TLabel",
        ).grid(row=0, column=0, columnspan=4, sticky="w", pady=(0, 6))

        ttk.Label(box, text="Client ID").grid(row=1, column=0, sticky="w")
        self.var_client_id = tk.StringVar()
        ttk.Entry(box, textvariable=self.var_client_id, width=14).grid(row=1, column=1, sticky="w", padx=(4, 12))

        ttk.Label(box, text="Client Secret").grid(row=1, column=2, sticky="w")
        self.var_secret = tk.StringVar()
        self.secret_entry = ttk.Entry(box, textvariable=self.var_secret, width=34, show="•")
        self.secret_entry.grid(row=1, column=3, sticky="we", padx=(4, 0))
        box.columnconfigure(3, weight=1)

        buttons = ttk.Frame(box)
        buttons.grid(row=2, column=0, columnspan=4, sticky="we", pady=(8, 2))
        ttk.Button(buttons, text="Открыть страницу OAuth", command=self._open_oauth).pack(side="left")
        ttk.Button(buttons, text="Сохранить ключи", command=self._save_keys).pack(side="left", padx=6)
        self.var_show_secret = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            buttons, text="показать secret", variable=self.var_show_secret,
            command=self._toggle_secret,
        ).pack(side="left")

        self.keys_status = ttk.Label(box, text="ключи не сохранены", style="Warn.TLabel")
        self.keys_status.grid(row=3, column=0, columnspan=4, sticky="w", pady=(6, 0))

    def _build_step2(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Шаг 2. Что скачать", style="Step.TLabelframe", padding=8)
        box.pack(fill="x", pady=(0, 8))

        ttk.Label(box, text="Ник или ID").grid(row=0, column=0, sticky="w")
        self.var_user = tk.StringVar()
        self.user_entry = ttk.Entry(box, textvariable=self.var_user, width=24)
        self.user_entry.grid(row=0, column=1, sticky="w", padx=4)
        self.user_entry.bind("<Return>", lambda _e: self._check_user())
        ttk.Button(box, text="Проверить", command=self._check_user).grid(row=0, column=2, sticky="w", padx=4)
        self.user_status = ttk.Label(box, text="", style="Sub.TLabel")
        self.user_status.grid(row=0, column=3, sticky="w")
        box.columnconfigure(3, weight=1)

        self.counts_label = ttk.Label(
            box, text="нажми «Проверить» — покажу, сколько карт в профиле", style="Sub.TLabel"
        )
        self.counts_label.grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))

        ttk.Label(box, text="Тип").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.var_kind = tk.StringVar(value=list(KIND_LABELS)[0])
        self.kind_combo = ttk.Combobox(
            box, textvariable=self.var_kind, values=list(KIND_LABELS), state="readonly", width=44
        )
        self.kind_combo.grid(row=2, column=1, columnspan=3, sticky="w", padx=4, pady=(8, 0))

        ttk.Label(box, text="Сколько карт").grid(row=3, column=0, sticky="w", pady=(8, 0))
        self.var_limit = tk.StringVar(value="0")
        ttk.Spinbox(box, from_=0, to=100000, textvariable=self.var_limit, width=8).grid(
            row=3, column=1, sticky="w", padx=4, pady=(8, 0)
        )
        ttk.Label(box, text="(0 = все)", style="Sub.TLabel").grid(row=3, column=2, columnspan=2, sticky="w", pady=(8, 0))

        ttk.Label(box, text="Режим для рекордов").grid(row=4, column=0, sticky="w", pady=(8, 0))
        self.var_mode = tk.StringVar(value=list(MODE_LABELS)[0])
        self.mode_combo = ttk.Combobox(
            box, textvariable=self.var_mode, values=list(MODE_LABELS), state="readonly", width=26
        )
        self.mode_combo.grid(row=4, column=1, columnspan=3, sticky="w", padx=4, pady=(8, 0))
        self.mode_combo.bind("<<ComboboxSelected>>", lambda _e: self._invalidate_counts())

    def _build_step3(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Шаг 3. Папки", style="Step.TLabelframe", padding=8)
        box.pack(fill="x", pady=(0, 8))

        ttk.Label(box, text="osu! Songs").grid(row=0, column=0, sticky="w")
        self.var_songs = tk.StringVar()
        ttk.Entry(box, textvariable=self.var_songs, width=40).grid(row=0, column=1, sticky="we", padx=4)
        ttk.Button(box, text="Обзор", width=7, command=self._browse_songs).grid(row=0, column=2)
        ttk.Button(box, text="Найти", width=7, command=self._detect_songs).grid(row=0, column=3, padx=(4, 0))
        box.columnconfigure(1, weight=1)

        self.songs_status = ttk.Label(box, text="уже установленные карты не проверяются", style="Sub.TLabel")
        self.songs_status.grid(row=1, column=0, columnspan=4, sticky="w", pady=(4, 0))

        ttk.Label(box, text="Куда качать").grid(row=2, column=0, sticky="w", pady=(8, 0))
        self.var_out = tk.StringVar()
        ttk.Entry(box, textvariable=self.var_out, width=40).grid(row=2, column=1, sticky="we", padx=4, pady=(8, 0))
        ttk.Button(box, text="Обзор", width=7, command=self._browse_out).grid(row=2, column=2, pady=(8, 0))

    def _build_step4(self, parent: ttk.Frame) -> None:
        box = ttk.LabelFrame(parent, text="Шаг 4. Скачивание", style="Step.TLabelframe", padding=8)
        box.pack(fill="x")

        row = ttk.Frame(box)
        row.pack(fill="x")
        self.start_button = ttk.Button(row, text="Начать", style="Go.TButton", command=self._start)
        self.start_button.pack(side="left")
        self.stop_button = ttk.Button(row, text="Стоп", command=self._stop, state="disabled")
        self.stop_button.pack(side="left", padx=6)
        self.retry_button = ttk.Button(row, text="Повторить ошибки", command=self._retry)
        self.retry_button.pack(side="left")

        self.progress = ttk.Progressbar(box, mode="determinate", maximum=100)
        self.progress.pack(fill="x", pady=(10, 4))

        self.status = ttk.Label(box, text="Готов к работе", style="Sub.TLabel")
        self.status.pack(anchor="w")

    # -------------------------------------------------------------------- core

    def _load_core(self) -> bool:
        try:
            import download_most_played as core  # noqa: WPS433

            self.core = core
            return True
        except SystemExit:
            return False
        except Exception:
            traceback.print_exc()
            return False

    def _load_settings(self) -> None:
        cfg = self.core.read_config()
        if cfg.get("client_id"):
            self.var_client_id.set(str(cfg["client_id"]))
        if cfg.get("client_secret"):
            self.var_secret.set(str(cfg["client_secret"]))
        if cfg.get("songs_dir"):
            self.var_songs.set(str(cfg["songs_dir"]))
        if cfg.get("out_dir") and os.path.isdir(cfg["out_dir"]):
            self.var_out.set(str(cfg["out_dir"]))
        else:
            self.var_out.set(os.path.join(SCRIPT_DIR, "beatmap_downloads"))
        if cfg.get("client_id") and cfg.get("client_secret"):
            self.keys_status.configure(text="ключи сохранены ✓", style="Ok.TLabel")

    # ------------------------------------------------------------------ actions

    def _toggle_secret(self) -> None:
        self.secret_entry.configure(show="" if self.var_show_secret.get() else "•")

    def _open_oauth(self) -> None:
        import webbrowser

        webbrowser.open("https://osu.ppy.sh/home/account/edit")

    def _show_guide(self) -> None:
        win = tk.Toplevel(self)
        win.title("Инструкция")
        win.geometry("620x520")
        text = scrolledtext.ScrolledText(win, wrap="word", font=("Segoe UI", 10))
        text.pack(fill="both", expand=True, padx=10, pady=10)
        text.insert("1.0", GUIDE)
        text.configure(state="disabled")

    def _save_keys(self) -> bool:
        try:
            client_id = int(self.var_client_id.get().strip())
        except ValueError:
            self._error("Client ID должен быть числом.")
            return False
        secret = self.var_secret.get().strip()
        if not secret:
            self._error("Вставь Client Secret.")
            return False
        self._save_settings()
        self.keys_status.configure(text="ключи сохранены ✓", style="Ok.TLabel")
        return True

    def _save_settings(self) -> None:
        values = {}
        raw_id = self.var_client_id.get().strip()
        if raw_id:
            try:
                values["client_id"] = int(raw_id)
            except ValueError:
                pass
        if self.var_secret.get().strip():
            values["client_secret"] = self.var_secret.get().strip()
        songs = self.var_songs.get().strip()
        if songs and os.path.isdir(songs):
            values["songs_dir"] = os.path.abspath(songs)
        out = self.var_out.get().strip()
        if out:
            values["out_dir"] = out
        if values:
            try:
                self.core.save_config(values)
            except OSError as exc:
                self._log_line(f"Не удалось сохранить настройки: {exc}\n")

    def _browse_songs(self) -> None:
        path = filedialog.askdirectory(title="Папка osu! Songs")
        if path:
            self.var_songs.set(path)
            self._count_songs(path)

    def _browse_out(self) -> None:
        path = filedialog.askdirectory(title="Куда скачивать .osz")
        if path:
            self.var_out.set(path)

    def _detect_songs(self) -> None:
        if not self.core:
            return
        found = self.core.find_osu_songs()
        if found:
            self.var_songs.set(found)
            self._count_songs(found)
        else:
            self.songs_status.configure(
                text="не нашёл папку Songs — укажи вручную", style="Warn.TLabel"
            )

    def _count_songs(self, path: str) -> None:
        self.songs_status.configure(text=f"считаю установленные карты в {path} ...", style="Sub.TLabel")

        def work() -> None:
            try:
                ids = self.core.scan_songs(path)
                self.events.put(("songs", (path, len(ids))))
            except Exception:
                self.events.put(("songs", (path, -1)))

        threading.Thread(target=work, daemon=True).start()

    def _invalidate_counts(self) -> None:
        self._entries_cache = {}
        self._cache_key = None
        self._counts = {}
        self.counts_label.configure(
            text="нажми «Проверить» — покажу, сколько карт в профиле", style="Sub.TLabel"
        )

    def _check_user(self) -> None:
        if not self._ensure_keys():
            return
        nick = self.var_user.get().strip()
        if not nick:
            self._error("Впиши ник или ID пользователя osu!.")
            return
        self.user_status.configure(text="проверяю...", style="Sub.TLabel")
        self.counts_label.configure(text="считаю карты профиля… это может занять до минуты", style="Sub.TLabel")
        mode_key = self.var_mode.get()
        client_id = int(self.var_client_id.get().strip())
        secret = self.var_secret.get().strip()

        def work() -> None:
            try:
                client = self.core.build_client(self.core.Credentials(client_id, secret))
                user = self.core.resolve_user(client, nick)
                self.events.put(("user_ok", user))
                mode = MODE_LABELS.get(mode_key)
                collected: dict[str, list] = {}
                for kind, label in (
                    ("most-played", "Most Played"),
                    ("best", "Рекорды"),
                    ("firsts", "№1"),
                ):
                    self.events.put(("count_start", label))
                    collected[kind] = self.core.collect(
                        client, user, kind, mode, quiet=True,
                        on_progress=lambda n, k=label: self.events.put(("count_progress", (k, n))),
                    )
                    self.events.put(("count_part", (kind, label, len(collected[kind]))))
                self.events.put(("counts_done", (collected, nick.lower(), mode_key)))
            except Exception as exc:  # noqa: BLE001
                self.events.put(("user_fail", exc))

        threading.Thread(target=work, daemon=True).start()

    def _cached_entries(self, kind: str):
        """Готовый список карт из «Проверить», если он ещё актуален."""
        if not self._entries_cache:
            return None
        key = (self.var_user.get().strip().lower(), self.var_mode.get())
        if key != self._cache_key:
            return None
        if kind == "all":
            merged, seen = [], set()
            for items in self._entries_cache.values():
                for entry in items:
                    if entry.id not in seen:
                        seen.add(entry.id)
                        merged.append(entry)
            return merged
        return self._entries_cache.get(kind)

    def _ensure_keys(self) -> bool:
        try:
            int(self.var_client_id.get().strip())
        except ValueError:
            self._error("Сначала укажи Client ID (Шаг 1).")
            return False
        if not self.var_secret.get().strip():
            self._error("Сначала укажи Client Secret (Шаг 1).")
            return False
        return True

    # ------------------------------------------------------------------- start

    def _start(self) -> None:
        if self.proc:
            return
        if not self._ensure_keys():
            return
        nick = self.var_user.get().strip()
        if not nick:
            self._error("Впиши ник или ID пользователя osu! (Шаг 2).")
            return
        try:
            limit = int(self.var_limit.get().strip() or "0")
            if limit < 0:
                raise ValueError
        except ValueError:
            self._error("«Сколько карт» — целое число 0 или больше.")
            return

        self._save_settings()
        out_dir = self.var_out.get().strip() or os.path.join(SCRIPT_DIR, "beatmap_downloads")

        kind = KIND_LABELS[self.var_kind.get()]
        cached = self._cached_entries(kind)

        if cached is not None:
            # список уже собран кнопкой «Проверить» — не дёргаем API заново
            try:
                os.makedirs(out_dir, exist_ok=True)
                list_path = os.path.join(out_dir, ".osu_entries.json")
                with open(list_path, "w", encoding="utf-8") as fh:
                    json.dump(
                        [{"id": e.id, "artist": e.artist, "title": e.title} for e in cached],
                        fh,
                        ensure_ascii=False,
                    )
            except OSError as exc:
                self._error(f"Не удалось сохранить список карт: {exc}")
                return
            argv = [
                PYTHON, "-u", CLI_PATH,
                "--from-file", list_path,
                "--limit", str(limit),
                "--out", out_dir,
            ]
        else:
            argv = [
                PYTHON, "-u", CLI_PATH,
                "--user", nick,
                "--type", kind,
                "--limit", str(limit),
                "--out", out_dir,
            ]

        mode = MODE_LABELS[self.var_mode.get()]
        if mode:
            argv += ["--mode", mode]
        songs = self.var_songs.get().strip()
        if songs and os.path.isdir(songs):
            argv += ["--songs", songs]
        else:
            argv += ["--no-songs"]

        self._run_process(argv, retry=False)

    def _retry(self) -> None:
        if self.proc:
            return
        if not os.path.isfile(self._report_path()):
            messagebox.showinfo(
                "Нечего докачивать",
                "Файла download_errors.txt нет — значит, все карты уже скачаны.",
            )
            return
        out_dir = self.var_out.get().strip() or os.path.join(SCRIPT_DIR, "beatmap_downloads")
        argv = [PYTHON, "-u", CLI_PATH, "--retry-failed", "--out", out_dir]
        songs = self.var_songs.get().strip()
        if songs and os.path.isdir(songs):
            argv += ["--songs", songs]
        self._run_process(argv, retry=True)

    def _run_process(self, argv: list[str], retry: bool) -> None:
        self._clear_log()
        self._log_line(" ".join(f'"{a}"' if " " in a else a for a in argv) + "\n\n")
        self.progress.configure(value=0)
        self.status.configure(text="Повторяю ошибки…" if retry else "Запускаю…")

        try:
            self.proc = subprocess.Popen(
                argv,
                cwd=SCRIPT_DIR,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            self.proc = None
            self._error(f"Не удалось запустить Python: {exc}")
            return

        self.start_button.configure(state="disabled")
        self.retry_button.configure(state="disabled")
        self.stop_button.configure(state="normal")

        threading.Thread(target=self._read_output, daemon=True).start()

    def _read_output(self) -> None:
        proc = self.proc
        assert proc is not None and proc.stdout is not None
        for line in proc.stdout:
            self.events.put(("line", line))
        code = proc.wait()
        self.events.put(("done", code))

    def _stop(self) -> None:
        if not self.proc:
            return
        self._log_line("\nОстановлено пользователем.\n")
        self._kill_proc()

    def _kill_proc(self) -> None:
        proc = self.proc
        if not proc:
            return
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                capture_output=True,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError:
            try:
                proc.terminate()
            except OSError:
                pass

    def _report_path(self) -> str:
        out = self.var_out.get().strip() or os.path.join(SCRIPT_DIR, "beatmap_downloads")
        return os.path.join(out, "download_errors.txt")

    def _refresh_retry_state(self) -> None:
        if self.proc:
            return
        self.retry_button.configure(
            state="normal" if os.path.isfile(self._report_path()) else "disabled"
        )

    # --------------------------------------------------------------- events

    def _poll_events(self) -> None:
        try:
            while True:
                kind, payload = self.events.get_nowait()
                if kind == "line":
                    self._on_line(str(payload))
                elif kind == "done":
                    self._on_done(int(payload))
                elif kind == "user_ok":
                    self.user_status.configure(
                        text=f"✓ {payload.username} (id {payload.id})", style="Ok.TLabel"
                    )
                elif kind == "user_fail":
                    self.user_status.configure(text="ошибка проверки", style="Warn.TLabel")
                    messagebox.showerror(
                        "Проверка не прошла",
                        "Не удалось получить пользователя.\n\n"
                        f"{payload}\n\n"
                        "Частые причины: неверные ключи (401), опечатка в нике (404),\n"
                        "или у приложения нет доступа (пересоздай ключи).",
                    )
                elif kind == "count_start":
                    self.counts_label.configure(text=f"считаю {payload}…", style="Sub.TLabel")
                elif kind == "count_progress":
                    label, count = payload
                    self.counts_label.configure(
                        text=f"считаю {label}… найдено {self._fmt(count)}", style="Sub.TLabel"
                    )
                elif kind == "count_part":
                    kind_name, label, count = payload
                    self._counts[kind_name] = (label, count)
                    self.counts_label.configure(
                        text="В профиле: " + self._counts_text(), style="Sub.TLabel"
                    )
                elif kind == "counts_done":
                    collected, cache_key_user, cache_key_mode = payload
                    self._entries_cache = collected
                    self._cache_key = (cache_key_user, cache_key_mode)
                    total = len({e.id for items in collected.values() for e in items})
                    self.counts_label.configure(
                        text="В профиле: " + self._counts_text() +
                             f" · всего без повторов: {self._fmt(total)}",
                        style="Ok.TLabel",
                    )
                elif kind == "songs":
                    path, count = payload
                    if count >= 0:
                        self.songs_status.configure(
                            text=f"В Songs найдено карт: {count} — они будут пропущены",
                            style="Ok.TLabel",
                        )
                    else:
                        self.songs_status.configure(text="не удалось прочитать папку Songs", style="Warn.TLabel")
        except queue.Empty:
            pass
        self.after(80, self._poll_events)

    def _on_line(self, line: str) -> None:
        line = line.replace("\r", "\n").rstrip("\n")
        if not line.strip():
            return
        self._log_line(line + "\n")

        match = re.search(r"\[(\d+)/(\d+)\]", line)
        if match:
            index, total = int(match.group(1)), int(match.group(2))
            self.progress.configure(maximum=max(total, 1), value=index)
            self.status.configure(text=f"Скачиваю {index} из {total}")
            return
        stripped = line.strip()
        if stripped.startswith("Готово:"):
            self.status.configure(text=stripped)
        elif "найдено записей:" in stripped or "Итого найдено" in stripped:
            self.status.configure(text=stripped)
        elif stripped.startswith("Собираю список"):
            self.status.configure(text=stripped)

    def _on_done(self, code: int) -> None:
        self.proc = None
        self.start_button.configure(state="normal")
        self.stop_button.configure(state="disabled")
        report = self._report_path()
        failed = os.path.isfile(report)
        self._refresh_retry_state()

        try:
            os.remove(os.path.join(os.path.dirname(report), ".osu_entries.json"))
        except OSError:
            pass

        if failed:
            self.status.configure(text="Готово, но есть ошибки — их список в download_errors.txt")
            messagebox.showwarning(
                "Есть ошибки",
                "Часть карт не скачалась.\n\n"
                f"Список со ссылками: {report}\n\n"
                "Нажми «Повторить ошибки» или открой файл.",
            )
        elif code == 0:
            self.status.configure(text="Готово")
            messagebox.showinfo("Готово", "Все карты скачаны.")
        else:
            self.status.configure(text=f"Процесс завершился с кодом {code}")

    # ------------------------------------------------------------------ utils

    @staticmethod
    def _fmt(number: int) -> str:
        return f"{int(number):,}".replace(",", " ")

    def _counts_text(self) -> str:
        order = (("most-played", "Most Played"), ("best", "Рекорды"), ("firsts", "№1"))
        return " · ".join(
            f"{label} {self._fmt(self._counts[key][1])}" for key, label in order if key in self._counts
        )

    def _log_line(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text)
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _open_out_dir(self) -> None:
        path = self.var_out.get().strip() or os.path.join(SCRIPT_DIR, "beatmap_downloads")
        try:
            os.makedirs(path, exist_ok=True)
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError as exc:
            self._error(f"Не удалось открыть папку: {exc}")

    def _error(self, text: str) -> None:
        messagebox.showerror("Ошибка", text)

    def on_close(self) -> None:
        if self.proc and messagebox.askyesno("Скачивание идёт", "Остановить скачивание и выйти?"):
            self._stop()
        self.destroy()


def main() -> None:
    _enable_dpi()
    app = App()
    app.protocol("WM_DELETE_WINDOW", app.on_close)
    app.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:  # noqa: BLE001
        err = os.path.join(SCRIPT_DIR, "gui_error.log")
        with open(err, "a", encoding="utf-8") as fh:
            fh.write(traceback.format_exc() + "\n")
        try:
            import tkinter.messagebox as mb

            mb.showerror("Ошибка", f"Приложение упало. Подробности в {err}")
        except Exception:
            pass
        raise
