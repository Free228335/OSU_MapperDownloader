"""
Скачивает .osz с картами из профиля osu!:
  - "Больше всех сыграно" (Most Played)
  - "Рекорды": лучшие результаты и/или первые места (#1)

КАК ПОЛУЧИТЬ ДОСТУП (Client ID и Client Secret):
  1. Войдите в свой аккаунт на https://osu.ppy.sh (это и есть "вход" — логин/пароль osu!).
  2. Откройте настройки: https://osu.ppy.sh/home/account/edit
     (справа вверху: аватар -> Settings).
  3. Прокрутите вниз до раздела "OAuth" и нажмите "New OAuth Application".
     - Application name: любое, например "Most Played Downloader"
     - Redirect URL: http://localhost  (для этого скрипта не используется, но поле обязательное)
  4. Скопируйте "Client ID" и "Client Secret" созданного приложения.
  5. Запустите скрипт — при первом запуске он спросит эти значения
     и сохранит их в файл osu_config.json рядом со скриптом.

Другой способ: задать переменные окружения OSU_CLIENT_ID и OSU_CLIENT_SECRET
или вписать значения в CLIENT_ID / CLIENT_SECRET ниже.

Запуск:
  python download_most_played.py                     (всё спросит по шагам)
  python download_most_played.py --user peppy        (спросит только тип и количество)
  python download_most_played.py --user 2 --type all --limit 0
  python download_most_played.py --type best --limit 20
  python download_most_played.py --out "D:/osu/maps" --mirror catboy.best
  python download_most_played.py --songs "D:\\osu!\\Songs"   (проверять установленные карты)
  python download_most_played.py --retry-failed     (докачать только то, что в download_errors.txt)
  python download_most_played.py --count --user 2   (сколько карт в профиле, без скачивания)
  python download_most_played.py --from-file list.json  (скачать готовый список карт)

Скрипт сам находит папку osu! Songs (по osu!*.cfg / дискам) и пропускает карты,
которые уже установлены. Путь можно задать через --songs — он запомнится в osu_config.json.

Типы (--type):
  most-played  — больше всех сыграно (может быть очень много карт)
  best         — рекорды: лучшие результаты (best scores, по 100 за страницу)
  firsts       — рекорды: первые места #1
  all          — всё сразу, без повторов

Не скачанные карты пишутся в download_errors.txt: нумерованный список
со ссылками на osu! и зеркала и причиной ошибки.

Нужны пакеты: pip install osu.py requests
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from dataclasses import dataclass
from typing import Callable, Optional

import requests

try:
    from osu import Client, UserBeatmapType, UserScoreType
except ImportError:  # pragma: no cover - depends on the environment
    print(
        "Не установлены нужные пакеты.\n"
        "Установите их командой:\n"
        "    pip install osu.py requests\n"
        "или запускайте скрипт через run_download.bat (он использует готовое окружение).",
        file=sys.stderr,
    )
    sys.exit(1)

# Можно вписать сюда, если не хочется вводить при каждом запуске:
CLIENT_ID: int = 0
CLIENT_SECRET: str = ""

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(SCRIPT_DIR, "osu_config.json")
REPORT_NAME = "download_errors.txt"

USER_AGENT = (
    "osu! most-played maps downloader (osu.py) - "
    "https://github.com/sheppsu/osu.py"
)

# Зеркала для .osz. Порядок = порядок попыток.
MIRRORS: list[tuple[str, str]] = [
    ("osu.direct", "https://osu.direct/api/d/{id}"),
    ("beatconnect", "https://beatconnect.io/b/{id}"),
    ("catboy.best", "https://catboy.best/d/{id}"),
    ("nerinyan", "https://api.nerinyan.moe/d/{id}"),
    ("hinai", "https://mirror.hinamizawa.ai/d/{id}"),
]

MOST_PLAYED_PAGE = 100   # записей за один запрос к API
SCORES_PAGE = 100        # osu! максимум для рекордов
SCORES_MAX = 1000        # предохранитель от бесконечной пагинации
RETRIES_PER_MIRROR = 3
TIMEOUT = (15, 120)      # (подключение, чтение)

MODES = ("osu", "taiko", "fruits", "mania")


def _setup_console() -> None:
    """Чтобы русский текст нормально печатался в консоли Windows."""
    if os.name == "nt":
        try:
            import ctypes

            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
            ctypes.windll.kernel32.SetConsoleCP(65001)
        except Exception:
            pass
    for stream in (sys.stdout, sys.stderr):
        try:
            if stream is not None:
                stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:
            pass


# --------------------------------------------------------------------------
# Ключи OAuth
# --------------------------------------------------------------------------

@dataclass
class Credentials:
    client_id: int
    client_secret: str


@dataclass(frozen=True)
class MapEntry:
    """Одна карта (картсет), готовая к скачиванию."""
    id: int
    artist: str
    title: str

    @property
    def label(self) -> str:
        return f"{self.artist} - {self.title} ({self.id})"


def read_config() -> dict:
    """Все настройки из osu_config.json (ключи, папка Songs)."""
    if not os.path.isfile(CONFIG_PATH):
        return {}
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8-sig") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(values: dict) -> None:
    """Дописывает значения в osu_config.json, не теряя остальные."""
    data = read_config()
    data.update(values)
    with open(CONFIG_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    try:
        os.chmod(CONFIG_PATH, 0o600)
    except OSError:
        pass


def _explain_oauth() -> str:
    return (
        "Как получить Client ID и Client Secret:\n"
        "  1. Войдите на https://osu.ppy.sh (логин/пароль osu!).\n"
        "  2. Откройте https://osu.ppy.sh/home/account/edit\n"
        "     (аватар справа вверху -> Settings).\n"
        "  3. Прокрутите вниз до раздела OAuth -> New OAuth Application.\n"
        "     Application name: любое, Redirect URL: http://localhost\n"
        "  4. Скопируйте Client ID и Client Secret из созданного приложения.\n"
    )


def get_credentials(force_prompt: bool = False) -> Credentials:
    env_id = os.environ.get("OSU_CLIENT_ID")
    env_secret = os.environ.get("OSU_CLIENT_SECRET")
    if not force_prompt and env_id and env_secret:
        try:
            return Credentials(int(env_id), env_secret)
        except ValueError:
            print("OSU_CLIENT_ID должен быть числом. Игнорирую переменные окружения.")

    stored = read_config()
    if not force_prompt and stored.get("client_id") and stored.get("client_secret"):
        return Credentials(int(stored["client_id"]), str(stored["client_secret"]))

    if CLIENT_ID and CLIENT_SECRET:
        return Credentials(CLIENT_ID, CLIENT_SECRET)

    print("Нужны ключи приложения osu! (Client ID и Client Secret).\n")
    print(_explain_oauth())

    while True:
        raw_id = input("Client ID (только цифры): ").strip()
        try:
            client_id = int(raw_id)
            if client_id <= 0:
                raise ValueError
            break
        except ValueError:
            print("Введите число, например 12345.")

    while True:
        client_secret = input("Client Secret: ").strip()
        if client_secret:
            break
        print("Client Secret не может быть пустым.")

    try:
        save_config({"client_id": client_id, "client_secret": client_secret})
        print(f"Ключи сохранены в {CONFIG_PATH}")
    except OSError as exc:
        print(f"Не удалось сохранить osu_config.json ({exc}); ключи будут только на этот запуск.")
    return Credentials(client_id, client_secret)


def build_client(creds: Credentials) -> Client:
    kwargs = dict(
        request_wait_time=1.0,   # пауза между запросами к API
        limit_per_minute=60,     # лимит osu! API v2
        lazily_authenticate=True,
    )
    if hasattr(Client, "from_credentials"):
        return Client.from_credentials(creds.client_id, creds.client_secret, None, **kwargs)
    return Client.from_client_credentials(creds.client_id, creds.client_secret, None, **kwargs)  # type: ignore[attr-defined]


# --------------------------------------------------------------------------
# Уже установленные карты (папка osu! Songs)
# --------------------------------------------------------------------------

def _read_beatmap_dir_from_cfg(install_dir: str) -> Optional[str]:
    """Берёт BeatmapDirectory из osu!*.cfg в папке установки osu!."""
    try:
        names = os.listdir(install_dir)
    except OSError:
        return None
    for name in names:
        lower = name.lower()
        if not (lower.startswith("osu!") and lower.endswith(".cfg")):
            continue
        try:
            with open(os.path.join(install_dir, name), "r", encoding="utf-8", errors="replace") as fh:
                text = fh.read()
        except OSError:
            continue
        match = re.search(r"^\s*BeatmapDirectory\s*=\s*(.+?)\s*$", text, re.M | re.I)
        if not match:
            continue
        value = match.group(1).strip().strip('"')
        if not value:
            continue
        path = value if os.path.isabs(value) else os.path.join(install_dir, value)
        if os.path.isdir(path):
            return os.path.normpath(path)
    return None


def _osu_install_dirs() -> list[str]:
    installs: list[str] = []

    # 1) реестр: HKEY_CLASSES_ROOT\osu\shell\open\command -> "D:\osu!\osu!.exe" "%1"
    try:
        import winreg

        for key in (r"osu\shell\open\command", r"osu!\shell\open\command"):
            try:
                with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, key) as handle:
                    value = winreg.QueryValueEx(handle, "")[0]
            except OSError:
                continue
            match = re.search(r'"([^"]+\.exe)"', str(value)) or re.search(r"(\S+\.exe)", str(value))
            if match:
                installs.append(os.path.dirname(match.group(1)))
    except Exception:
        pass

    # 2) «osu!» в корне диска (как D:\osu!)
    for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        installs.append(f"{drive}:\\osu!")

    # 3) AppData
    local = os.environ.get("LOCALAPPDATA")
    if local:
        installs.append(os.path.join(local, "osu!"))

    unique: list[str] = []
    seen: set[str] = set()
    for path in installs:
        key = path.lower()
        if key not in seen:
            seen.add(key)
            unique.append(path)
    return unique


def find_osu_songs() -> Optional[str]:
    """Ищет папку с установленными картами (osu! Songs)."""
    for install in _osu_install_dirs():
        if not os.path.isfile(os.path.join(install, "osu!.exe")):
            continue
        path = _read_beatmap_dir_from_cfg(install)
        if path:
            return path

    candidates: list[str] = []
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(os.path.join(local, "osu!", "Songs"))
    roaming = os.environ.get("APPDATA")
    if roaming:
        candidates.append(os.path.join(roaming, "osu", "Songs"))
    for drive in "CDEFGHIJKLMNOPQRSTUVWXYZ":
        candidates.append(f"{drive}:\\osu!\\Songs")
    for path in candidates:
        if os.path.isdir(path):
            return os.path.normpath(path)
    return None


def scan_songs(path: str) -> set[int]:
    """ID картсетов, которые уже лежат в Songs (папки вида «123456 Artist - Title»)."""
    ids: set[int] = set()
    try:
        with os.scandir(path) as items:
            for item in items:
                match = re.match(r"^(\d{1,9})\b", item.name)
                if not match:
                    continue
                try:
                    is_dir = item.is_dir()
                except OSError:
                    is_dir = False
                if is_dir or item.name.lower().endswith(".osz"):
                    ids.add(int(match.group(1)))
    except OSError:
        pass
    return ids


def resolve_songs(args: argparse.Namespace) -> Optional[str]:
    """Определяет папку Songs: --songs, сохранённая в конфиге или найденная автоматически."""
    if getattr(args, "no_songs", False):
        return None

    if args.songs:
        path = os.path.abspath(os.path.expanduser(args.songs.strip().strip('"')))
        if not os.path.isdir(path):
            print(f"\nПапка {path!r} не найдена — проверка установленных карт выключена.")
            return None
        try:
            save_config({"songs_dir": path})
        except OSError:
            pass
        return path

    stored = read_config().get("songs_dir")
    if stored and os.path.isdir(stored):
        return stored

    found = find_osu_songs()
    if found:
        return found

    print(
        "\nПапку с установленными картами (osu! Songs) найти не удалось.\n"
        'Укажи её один раз так: --songs "D:\\osu!\\Songs" — скрипт запомнит путь.\n'
    )
    return None


# --------------------------------------------------------------------------
# Пользователь
# --------------------------------------------------------------------------

def resolve_user(client: Client, raw: str):
    raw = raw.strip()
    if raw.isdigit():
        return client.get_user(int(raw))
    return client.get_user(raw, key="username")


def ask_user_name() -> str:
    while True:
        value = input("Ник или ID пользователя osu! (например, peppy): ").strip()
        if value:
            return value
        print("Введите ник или ID.")


# --------------------------------------------------------------------------
# Сбор списка карт
# --------------------------------------------------------------------------

KINDS: list[tuple[str, str]] = [
    ("most-played", "Больше всех сыграно (Most Played)"),
    ("best", "Рекорды: лучшие результаты (best)"),
    ("firsts", "Рекорды: первые места (#1)"),
    ("all", "Всё сразу: Most Played + лучшие + первые места"),
]


class Progress:
    """Печатает, сколько уже найдено, пока идёт сбор списка."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.count = 0
        self.tty = sys.stdout.isatty()
        self.last_printed = -1

    def update(self, count: int) -> None:
        self.count = count
        if self.tty:
            print(f"\r  {self.label}: {count}", end="", flush=True)
        elif count - self.last_printed >= 250:
            self.last_printed = count
            print(f"  {self.label}: {count}", flush=True)

    def done(self) -> None:
        if self.tty:
            print(f"\r  {self.label}: {self.count}" + " " * 12)
        elif self.count != self.last_printed:
            print(f"  {self.label}: {self.count}", flush=True)


def _entry_from_beatmapset(beatmapset) -> Optional[MapEntry]:
    if beatmapset is None or getattr(beatmapset, "id", None) is None:
        return None
    return MapEntry(
        id=int(beatmapset.id),
        artist=str(getattr(beatmapset, "artist", "") or ""),
        title=str(getattr(beatmapset, "title", "") or ""),
    )


def collect_most_played(
    client: Client,
    user_id: int,
    quiet: bool = False,
    on_progress: Optional[Callable[[int], None]] = None,
) -> list[MapEntry]:
    result: list[MapEntry] = []
    seen: set[int] = set()
    offset = 0
    progress = None if quiet else Progress("Most Played, найдено записей")
    while True:
        batch = client.get_user_beatmaps(
            user_id, UserBeatmapType.MOST_PLAYED, MOST_PLAYED_PAGE, offset
        )
        if not batch:
            break
        for item in batch:
            entry = _entry_from_beatmapset(getattr(item, "beatmapset", None))
            if entry is not None and entry.id not in seen:
                seen.add(entry.id)
                result.append(entry)
        offset += len(batch)
        if progress:
            progress.update(offset)
        if on_progress:
            on_progress(len(result))
        if len(batch) < MOST_PLAYED_PAGE:
            break
    if progress:
        progress.done()
    return result


def collect_scores(
    client: Client,
    user_id: int,
    score_type: UserScoreType,
    label: str,
    mode: Optional[str],
    quiet: bool = False,
    on_progress: Optional[Callable[[int], None]] = None,
) -> list[MapEntry]:
    result: list[MapEntry] = []
    seen: set[int] = set()
    offset = 0
    progress = None if quiet else Progress(label)
    while offset < SCORES_MAX:
        kwargs = dict(limit=SCORES_PAGE, offset=offset)
        if mode:
            kwargs["mode"] = mode
        batch = client.get_user_scores(user_id, score_type, **kwargs)
        if not batch:
            break
        for score in batch:
            entry = _entry_from_beatmapset(getattr(score, "beatmapset", None))
            if entry is not None and entry.id not in seen:
                seen.add(entry.id)
                result.append(entry)
        offset += len(batch)
        if progress:
            progress.update(offset)
        if on_progress:
            on_progress(len(result))
        if len(batch) < SCORES_PAGE:
            break
    if progress:
        progress.done()
    return result


def collect(
    client: Client,
    user,
    kind: str,
    mode: Optional[str],
    quiet: bool = False,
    on_progress: Optional[Callable[[int], None]] = None,
) -> list[MapEntry]:
    """Собирает уникальные картсеты для выбранного типа, сохраняя порядок."""
    if kind == "most-played":
        return collect_most_played(client, user.id, quiet, on_progress)
    if kind == "best":
        return collect_scores(
            client, user.id, UserScoreType.BEST, "Лучшие результаты", mode, quiet, on_progress
        )
    if kind == "firsts":
        return collect_scores(
            client, user.id, UserScoreType.FIRSTS, "Первые места", mode, quiet, on_progress
        )
    # all
    merged: list[MapEntry] = []
    seen: set[int] = set()
    for part in (
        collect_most_played(client, user.id, quiet, on_progress),
        collect_scores(client, user.id, UserScoreType.BEST, "Лучшие результаты", mode, quiet, on_progress),
        collect_scores(client, user.id, UserScoreType.FIRSTS, "Первые места", mode, quiet, on_progress),
    ):
        for entry in part:
            if entry.id not in seen:
                seen.add(entry.id)
                merged.append(entry)
    return merged


def ask_kind() -> str:
    print("\nЧто скачать?")
    for index, (_, label) in enumerate(KINDS, start=1):
        print(f"  {index} - {label}")
    while True:
        raw = input("Выбор [1]: ").strip()
        if not raw:
            return KINDS[0][0]
        if raw.isdigit() and 1 <= int(raw) <= len(KINDS):
            return KINDS[int(raw) - 1][0]
        print(f"Введите число от 1 до {len(KINDS)}.")


def ask_limit(total: int) -> int:
    while True:
        raw = input(f"Сколько карт скачать? (Enter = все {total}): ").strip()
        if not raw:
            return total
        try:
            value = int(raw)
            if value < 0:
                raise ValueError
            return value
        except ValueError:
            print("Введите целое число (0 или больше).")


# --------------------------------------------------------------------------
# Скачивание
# --------------------------------------------------------------------------

_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(text: str, limit: int = 80) -> str:
    text = _INVALID_FILENAME.sub("_", text).strip().rstrip(".")
    return text[:limit].strip()


def target_path(out_dir: str, entry: MapEntry) -> str:
    base = f"{entry.id} - {safe_name(entry.artist)} - {safe_name(entry.title)}"
    return os.path.join(out_dir, base + ".osz")


def already_downloaded(out_dir: str, beatmapset_id: int) -> Optional[str]:
    prefix = f"{beatmapset_id} - "
    try:
        for name in os.listdir(out_dir):
            if name.startswith(prefix) and name.lower().endswith(".osz"):
                path = os.path.join(out_dir, name)
                if os.path.getsize(path) > 1024:  # хоть что-то скачано
                    return path
    except OSError:
        pass
    return None


_mirror_cooldown: dict[str, float] = {}
_download_delay = 1.0        # текущая пауза между скачиваниями (растёт при 429)
_mirror_rotation = 0         # с какого зеркала начинать следующую карту
MAX_DEFER_WAIT = 3900.0      # дольше этого светового окна зеркало ждать не будем (секунды)


def _any_cooling(mirrors: list[tuple[str, str]]) -> bool:
    now = time.monotonic()
    return any(_mirror_cooldown.get(name, 0.0) > now for name, _ in mirrors)


def _nearest_cooldown(mirrors: list[tuple[str, str]]) -> Optional[float]:
    now = time.monotonic()
    waits = [
        _mirror_cooldown[name] - now
        for name, _ in mirrors
        if _mirror_cooldown.get(name, 0.0) > now
    ]
    return min(waits) if waits else None


def download_from_mirror(name: str, url: str, dest: str, depth: int = 0) -> tuple[str, str]:
    """Скачивает один .osz. Возвращает ("ok"|"skip"|"next", причина)."""
    attempt = 0
    while attempt < RETRIES_PER_MIRROR:
        attempt += 1
        try:
            resp = requests.get(
                url, headers={"User-Agent": USER_AGENT}, stream=True, timeout=TIMEOUT
            )
        except requests.RequestException as exc:
            if attempt == RETRIES_PER_MIRROR:
                return "next", f"сетевая ошибка: {exc.__class__.__name__}"
            time.sleep(2 * attempt)
            continue

        with resp:
            status = resp.status_code
            if status == 200:
                content_type = resp.headers.get("content-type", "").lower()
                if "json" in content_type and depth == 0:
                    # каскадное зеркало: отдаёт JSON со ссылкой на настоящий файл
                    try:
                        link = resp.json().get("download_url")
                    except (ValueError, AttributeError):
                        link = None
                    if isinstance(link, str) and link.startswith("http"):
                        return download_from_mirror(name, link, dest, depth + 1)
                    return "next", "зеркало вернуло JSON без ссылки на файл"
                tmp = dest + ".part"
                try:
                    chunks = resp.iter_content(65536)
                    first = next((c for c in chunks if c), b"")
                    if not first.startswith(b"PK"):
                        return "next", "зеркало вернуло не .osz (ошибку или страницу)"
                    with open(tmp, "wb") as fh:
                        fh.write(first)
                        for chunk in chunks:
                            if chunk:
                                fh.write(chunk)
                    if os.path.getsize(tmp) < 1024:
                        os.remove(tmp)
                        return "next", "файл пустой"
                    os.replace(tmp, dest)
                    _mirror_cooldown.pop(name, None)
                    return "ok", ""
                except (OSError, requests.RequestException) as exc:
                    try:
                        if os.path.exists(tmp):
                            os.remove(tmp)
                    except OSError:
                        pass
                    return "next", f"ошибка скачивания: {exc.__class__.__name__}"
            if status == 404:
                return "next", "нет на зеркале (404)"
            if status == 451:
                return "next", "DMCA (451)"
            if status == 403:
                body = ""
                try:
                    body = resp.json().get("error", "")
                except Exception:
                    pass
                reason = f"403 {body}".strip()
                return "next", reason
            if status == 429:
                global _download_delay
                wait = resp.headers.get("Retry-After")
                try:
                    delay = float(wait) if wait else 30.0
                except ValueError:
                    delay = 30.0
                delay = max(delay, 1.0)
                _download_delay = min(10.0, _download_delay * 1.5)
                _mirror_cooldown[name] = time.monotonic() + min(delay, 3600.0)
                if delay <= 60 and attempt < RETRIES_PER_MIRROR:
                    print(f"    лимит запросов, жду {delay:.0f} с...")
                    time.sleep(delay)
                    continue
                return "next", f"лимит запросов, просит подождать {delay:.0f} с"
            if 500 <= status < 600:
                if attempt < RETRIES_PER_MIRROR:
                    time.sleep(2 * attempt)
                    continue
                return "next", f"ошибка сервера ({status})"
            return "next", f"HTTP {status}"
    return "next", "не удалось"


def download_beatmapset(entry: MapEntry, out_dir: str, mirrors: list[tuple[str, str]]) -> tuple[str, str]:
    global _mirror_rotation
    dest = target_path(out_dir, entry)
    errors: list[str] = []
    now = time.monotonic()
    # сдвигаем порядок зеркал, чтобы нагрузка ложилась на них по кругу
    start = _mirror_rotation % max(len(mirrors), 1)
    _mirror_rotation += 1
    ordered = mirrors[start:] + mirrors[:start]
    for mirror_name, url_template in ordered:
        if _mirror_cooldown.get(mirror_name, 0.0) > now:
            continue  # зеркало недавно ответило «слишком много запросов»
        url = url_template.format(id=entry.id)
        result, reason = download_from_mirror(mirror_name, url, dest)
        if result == "ok":
            global _download_delay
            _download_delay = max(1.0, _download_delay * 0.95)
            print(f"    скачано с {mirror_name}")
            return "ok", mirror_name
        if result == "skip":
            return "skip", reason
        errors.append(f"{mirror_name}: {reason}")
    if not errors:
        errors.append("все зеркала сейчас ограничивают запросы")
    return "fail", "; ".join(errors)


# --------------------------------------------------------------------------
# main
# --------------------------------------------------------------------------

def write_error_report(
    out_dir: str,
    failed: list[tuple[MapEntry, str]],
    total: int,
    mirrors: list[tuple[str, str]],
) -> str:
    """Пишет нумерованный список нескачанных карт со ссылками. Возвращает путь."""
    path = os.path.join(out_dir, REPORT_NAME)
    lines = [
        f"Не удалось скачать: {len(failed)} из {total}",
        f"Когда: {time.strftime('%d.%m.%Y %H:%M')}",
        "",
    ]
    for number, (entry, reason) in enumerate(failed, start=1):
        lines.append(f"{number}) {entry.label}")
        lines.append(f"   Страница на osu!: https://osu.ppy.sh/beatmapsets/{entry.id}")
        for mirror_name, template in mirrors:
            lines.append(f"   {mirror_name}: {template.format(id=entry.id)}")
        lines.append(f"   Почему: {reason}")
        lines.append("")
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("\n".join(lines))
    except OSError:
        return ""
    return path


def print_failed(
    failed: list[tuple[MapEntry, str]], report_path: str, limit: int = 25
) -> None:
    title = f"\nНе скачалось карт: {len(failed)}."
    if report_path:
        title += f" Список со ссылками: {report_path}"
    print(title)
    for number, (entry, _) in enumerate(failed[:limit], start=1):
        print(f"  {number}) {entry.label} — https://osu.ppy.sh/beatmapsets/{entry.id}")
    if len(failed) > limit:
        print(f"  ... и ещё {len(failed) - limit} — полный список в файле.")


_REPORT_LINE = re.compile(r"^\s*\d+\)\s*(.+?)\s*\((\d+)\)\s*$", re.M)


def read_report(out_dir: str) -> list[MapEntry]:
    """Читает download_errors.txt и достаёт из него карты для повторной попытки."""
    path = os.path.join(out_dir, REPORT_NAME)
    if not os.path.isfile(path):
        return []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read()
    except OSError:
        return []

    entries: list[MapEntry] = []
    seen: set[int] = set()
    for match in _REPORT_LINE.finditer(text):
        label = match.group(1).strip()
        set_id = int(match.group(2))
        if set_id in seen:
            continue
        seen.add(set_id)
        artist, _, title = label.partition(" - ")
        entries.append(MapEntry(set_id, artist.strip(), title.strip()))

    if not entries:
        # запасной вариант: отчёт без имён, только ссылки
        for match in re.finditer(r"osu\.ppy\.sh/beatmapsets/(\d+)", text):
            set_id = int(match.group(1))
            if set_id not in seen:
                seen.add(set_id)
                entries.append(MapEntry(set_id, "", f"beatmapset {set_id}"))
    return entries


def resolve_mirrors(args: argparse.Namespace) -> Optional[list[tuple[str, str]]]:
    if not args.mirror:
        return MIRRORS
    wanted = args.mirror.strip().lower()
    mirrors = [(name, url) for name, url in MIRRORS if name.lower() == wanted]
    if not mirrors:
        print(f"Неизвестное зеркало {args.mirror!r}. Доступные: "
              + ", ".join(name for name, _ in MIRRORS))
        return None
    return mirrors


def download_entries(
    entries: list[MapEntry],
    out_dir: str,
    mirrors: list[tuple[str, str]],
    songs_ids: frozenset[int] = frozenset(),
    max_wait: float = MAX_DEFER_WAIT,
) -> tuple[dict[str, int], list[tuple[MapEntry, str]]]:
    total = len(entries)
    stats = {"ok": 0, "skip": 0, "fail": 0}
    failed: list[tuple[MapEntry, str]] = []
    deferred: list[MapEntry] = []
    deferred_reason: dict[int, str] = {}
    total_wait_cap = max(max_wait * 4, 3600.0)

    def after_attempt(entry: MapEntry, result: str, reason: str) -> None:
        """ok/skip — сразу в статистику; ошибка из-за лимита — в отложенные."""
        if result == "ok":
            stats["ok"] += 1
            return
        if result == "skip":
            stats["skip"] += 1
            print(f"    пропущено: {reason}")
            return
        if _any_cooling(mirrors):
            deferred.append(entry)
            deferred_reason[entry.id] = reason
            print("    зеркала в лимите — вернусь к этой карте позже")
        else:
            stats["fail"] += 1
            print(f"    не удалось: {reason}")
            failed.append((entry, reason))

    for index, entry in enumerate(entries, start=1):
        if entry.id in songs_ids:
            print(f"[{index}/{total}] уже установлена в osu!: {entry.label}")
            stats["skip"] += 1
            continue

        existing = already_downloaded(out_dir, entry.id)
        if existing:
            print(f"[{index}/{total}] уже есть: {os.path.basename(existing)}")
            stats["skip"] += 1
            continue

        print(f"[{index}/{total}] {entry.label}")

        started = time.monotonic()
        result, reason = download_beatmapset(entry, out_dir, mirrors)
        after_attempt(entry, result, reason)
        time.sleep(max(_download_delay - (time.monotonic() - started), 0.2))

    # зеркала с часовым лимитом: ждём, пока отпустит, и докачиваем отложенное
    waited = 0.0
    for round_no in range(1, 11):
        if not deferred:
            break
        nearest = _nearest_cooldown(mirrors)
        if nearest is None:
            break
        if nearest > max_wait or waited + nearest > total_wait_cap:
            print(
                f"\nЗеркала просят подождать ещё {nearest / 60:.0f} мин — столько ждать не буду. "
                f"{len(deferred)} карт(ы) останутся в отчёте, докачай их позже: retry_failed.bat"
            )
            break
        print(
            f"\nЗеркала в лимите. Жду {nearest:.0f} с ({nearest / 60:.1f} мин) "
            f"и докачиваю отложенные {len(deferred)} карт(ы)…"
        )
        time.sleep(nearest + 1)
        waited += nearest + 1

        batch, deferred = deferred, []
        for entry in batch:
            print(f"[повтор {round_no}] {entry.label}")
            started = time.monotonic()
            result, reason = download_beatmapset(entry, out_dir, mirrors)
            after_attempt(entry, result, reason)
            time.sleep(max(_download_delay - (time.monotonic() - started), 0.2))

    for entry in deferred:
        stats["fail"] += 1
        reason = deferred_reason.get(entry.id, "")
        note = f"лимит зеркал: {reason}" if reason else "лимит зеркал"
        failed.append((entry, f"{note} — повтори позже (retry-failed)"))
    if deferred:
        print(
            f"\n{len(deferred)} карт(ы) остались из-за лимита зеркал — это не «битые» карты.\n"
            "Подожди 10–30 минут и запусти retry_failed.bat: они докачаются."
        )
    return stats, failed


def retry_failed(args: argparse.Namespace, out_dir: str, songs_ids: frozenset[int]) -> int:
    """Докачивает только то, что попало в download_errors.txt. Ключи и API не нужны."""
    report_path = os.path.join(out_dir, REPORT_NAME)
    if not os.path.isfile(report_path):
        print(f"\nФайла {report_path} нет — докачивать нечего.")
        print("Сначала запусти обычное скачивание (без --retry-failed).")
        return 0

    all_entries = read_report(out_dir)
    if not all_entries:
        print(f"\nВ {REPORT_NAME} не нашёл ни одной карты — файл пустой или в другом формате.")
        return 0

    if args.limit is not None and args.limit < 0:
        print("--limit не может быть отрицательным")
        return 2
    entries = all_entries[: args.limit] if args.limit else all_entries
    skipped_rest = all_entries[len(entries):]

    mirrors = resolve_mirrors(args)
    if mirrors is None:
        return 2

    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        print(f"\nНе удалось создать папку {out_dir!r}: {exc}")
        return 1

    print(f"\nПовторяю {len(entries)} карт(ы) из {REPORT_NAME} в {out_dir}\n")
    try:
        stats, failed = download_entries(
            entries, out_dir, mirrors, songs_ids, max_wait=max(args.max_wait, 0.0) * 60
        )
    except KeyboardInterrupt:
        print("\nПрервано пользователем. Уже скачанное осталось на месте.")
        return 130

    print(
        f"\nГотово: скачано {stats['ok']}, пропущено {stats['skip']}, "
        f"ошибок {stats['fail']} из {len(entries)}."
    )
    # не обработанные в этом запуске карты тоже остаются в отчёте
    remaining = failed + [(entry, "не обработана в этом запуске") for entry in skipped_rest]
    if remaining:
        path = write_error_report(out_dir, remaining, len(all_entries), mirrors)
        print_failed(remaining, path)
    else:
        try:
            os.remove(report_path)
        except OSError:
            pass
        print(f"\nВсе карты из {REPORT_NAME} скачаны — файл удалён.")
    print(f"Готовые .osz лежат в: {out_dir}")
    return 0


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Скачивание .osz из профиля osu!: Most Played и/или рекорды",
    )
    parser.add_argument("--user", "-u", help="ник или ID пользователя osu!")
    parser.add_argument(
        "--type", "-t", dest="kind",
        choices=[kind for kind, _ in KINDS],
        help="что качать: " + ", ".join(kind for kind, _ in KINDS),
    )
    parser.add_argument(
        "--limit", "-l", type=int,
        help="сколько карт скачать (0 = все, по умолчанию спросит)",
    )
    parser.add_argument("--out", "-o", help="папка для .osz (по умолчанию ./beatmap_downloads)")
    parser.add_argument(
        "--mirror", "-m",
        help="использовать только это зеркало: " + ", ".join(name for name, _ in MIRRORS),
    )
    parser.add_argument(
        "--mode", choices=MODES,
        help="режим игры для рекордов (по умолчанию основной режим профиля)",
    )
    parser.add_argument(
        "--songs",
        help='папка с установленными картами osu! Songs, например "D:\\osu!\\Songs" (запоминается)',
    )
    parser.add_argument(
        "--no-songs", action="store_true",
        help="не проверять, установлена ли карта в osu!",
    )
    parser.add_argument(
        "--reset-keys", action="store_true",
        help="заново запросить Client ID / Client Secret",
    )
    parser.add_argument(
        "--retry-failed", action="store_true",
        help="докачать только карты из download_errors.txt (ключи и API не нужны)",
    )
    parser.add_argument(
        "--count", action="store_true",
        help="только показать, сколько карт в профиле, и выйти",
    )
    parser.add_argument(
        "--from-file",
        help="JSON-файл со списком карт [{id, artist, title}] — скачать без запросов к API",
    )
    parser.add_argument(
        "--max-wait", type=float, default=65.0,
        help="сколько минут максимум ждать сброса лимита зеркала (по умолчанию 65, 0 = не ждать)",
    )
    return parser.parse_args(argv)


def _http_status(exc: Exception) -> Optional[int]:
    response = getattr(exc, "response", None)
    if response is not None and getattr(response, "status_code", None):
        return int(response.status_code)
    match = re.search(r"\b(401|403|404|429)\b", str(exc))
    return int(match.group(1)) if match else None


def print_auth_error() -> None:
    print(
        "\nОшибка авторизации (401 invalid_client).\n"
        "Проверьте Client ID и Client Secret: они должны быть из приложения\n"
        "https://osu.ppy.sh/home/account/edit -> OAuth.\n"
        "Если ключи верные — возможно, приложение удалено или ключ пересоздан.\n"
        "Чтобы ввести ключи заново: python download_most_played.py --reset-keys\n"
    )


def load_entries(path: str) -> list[MapEntry]:
    """Читает список карт из JSON-файла (например, подготовленного GUI)."""
    try:
        with open(path, "r", encoding="utf-8-sig") as fh:
            data = json.load(fh)
    except (OSError, ValueError) as exc:
        print(f"\nНе удалось прочитать список карт {path!r}: {exc}")
        return []
    if not isinstance(data, list):
        print(f"\nВ файле {path!r} ожидался список карт.")
        return []

    entries: list[MapEntry] = []
    seen: set[int] = set()
    for item in data:
        try:
            set_id = int(item["id"])
        except (KeyError, TypeError, ValueError):
            continue
        if set_id in seen:
            continue
        seen.add(set_id)
        entries.append(
            MapEntry(set_id, str(item.get("artist", "") or ""), str(item.get("title", "") or ""))
        )
    return entries


def run_download(
    entries: list[MapEntry],
    args: argparse.Namespace,
    out_dir: str,
    songs_ids: frozenset[int],
) -> int:
    """Скачивает готовый список карт, печатает итог и пишет отчёт об ошибках."""
    if not entries:
        print("\nСписок пуст — скачивать нечего.")
        return 0

    if args.limit is None:
        limit = ask_limit(len(entries))
    else:
        if args.limit < 0:
            print("--limit не может быть отрицательным")
            return 2
        limit = args.limit or len(entries)

    limit = min(limit, len(entries))
    entries = entries[:limit]

    if songs_ids:
        installed = sum(1 for entry in entries if entry.id in songs_ids)
        if installed:
            print(f"Уже установлено в osu!: {installed} — их качать не буду.")

    try:
        os.makedirs(out_dir, exist_ok=True)
    except OSError as exc:
        print(f"\nНе удалось создать папку {out_dir!r}: {exc}")
        return 1

    print(f"Скачиваю {len(entries)} карт(ы) в {out_dir}\n")

    mirrors = resolve_mirrors(args)
    if mirrors is None:
        return 2

    try:
        stats, failed = download_entries(
            entries, out_dir, mirrors, songs_ids, max_wait=max(args.max_wait, 0.0) * 60
        )
    except KeyboardInterrupt:
        print("\nПрервано пользователем. Уже скачанное осталось на месте.")
        return 130

    total = len(entries)
    print(
        f"\nГотово: скачано {stats['ok']}, пропущено {stats['skip']}, "
        f"ошибок {stats['fail']} из {total}."
    )
    if failed:
        report_path = write_error_report(out_dir, failed, total, mirrors)
        print_failed(failed, report_path)
    print(f"Готовые .osz лежат в: {out_dir}")
    return 0


def main(argv: list[str]) -> int:
    _setup_console()
    args = parse_args(argv)

    out_dir = args.out or os.path.join(SCRIPT_DIR, "beatmap_downloads")

    songs_dir = resolve_songs(args)
    songs_ids: frozenset[int] = frozenset()
    if songs_dir:
        songs_ids = frozenset(scan_songs(songs_dir))
        print(f"Папка osu! Songs: {songs_dir} (уже установлено карт: {len(songs_ids)})")

    if args.retry_failed:
        return retry_failed(args, out_dir, songs_ids)

    if args.from_file:
        entries = load_entries(args.from_file)
        if not entries:
            return 1
        print(f"Карт в списке: {len(entries)}")
        return run_download(entries, args, out_dir, songs_ids)

    try:
        creds = get_credentials(force_prompt=args.reset_keys)
        client = build_client(creds)
    except KeyboardInterrupt:
        print("\nОтменено.")
        return 130

    print("\nПроверяю ключи и ищу пользователя...")

    try:
        raw_user = args.user or ask_user_name()
        user = resolve_user(client, raw_user)
    except requests.HTTPError as exc:
        status = _http_status(exc)
        if status == 401:
            print_auth_error()
        elif status == 404:
            print(f"\nПользователь {raw_user!r} не найден.")
        else:
            print(f"\nОшибка osu! API: {exc}")
        return 1
    except Exception as exc:  # noqa: BLE001
        print(f"\nНе удалось получить данные пользователя: {exc}")
        return 1

    print(f"Пользователь: {user.username} (id {user.id})")

    if args.count:
        print(f"\nСколько карт в профиле {user.username}:")
        lists: dict[str, list[MapEntry]] = {}
        for kind_name, label in (
            ("most-played", "Больше всех сыграно"),
            ("best", "Лучшие результаты"),
            ("firsts", "Первые места"),
        ):
            lists[kind_name] = collect(client, user, kind_name, args.mode)
            print(f"  {label}: {len(lists[kind_name])}")
        union = len({entry.id for items in lists.values() for entry in items})
        print(f"  Всего без повторов: {union}")
        return 0

    kind = args.kind
    if kind is None:
        kind = ask_kind()

    print("\nСобираю список карт (это может занять время)...")
    try:
        entries = collect(client, user, kind, args.mode)
    except requests.HTTPError as exc:
        if _http_status(exc) == 401:
            print_auth_error()
        else:
            print(f"\nОшибка osu! API при сборе списка: {exc}")
        return 1
    except KeyboardInterrupt:
        print("\nОтменено.")
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"\nОшибка при сборе списка: {exc}")
        return 1

    print(f"\nИтого найдено картсетов (без повторов): {len(entries)}")
    return run_download(entries, args, out_dir, songs_ids)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
