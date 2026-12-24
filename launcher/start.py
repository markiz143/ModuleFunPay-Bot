from __future__ import annotations

import base64
import ctypes
import hashlib
import json
import os
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESTART_CODE = 75
READY_SECONDS = 300
CRASH_SECONDS = 600
PAUSES = (5, 15, 60, 300)
VERSION = re.compile(r"\d{1,5}(\.\d{1,5}){1,3}")
DATABASE = re.compile(r"bot_\d{1,9}")
WINDOWS = os.name == "nt"
HIDDEN = 0x08000000 if WINDOWS else 0
BAD_TOKEN = 2


def show(screen: str, text: str = "", **values: str) -> None:
    try:
        print(json.dumps({"screen": screen, "text": text, **values}), flush=True)
    except OSError:
        pass


class Answers:
    def __init__(self) -> None:
        self.reader: subprocess.Popen | None = None

    def listen(self) -> None:
        threading.Thread(target=self._work, daemon=True).start()

    def _work(self) -> None:
        for line in sys.stdin.buffer:
            self._pass(line)
        self._pass(None)
        press_ctrl_c()

    def _pass(self, line: bytes | None) -> None:
        reader = self.reader
        if reader is None or reader.stdin is None:
            return
        try:
            if line is None:
                reader.stdin.close()
            else:
                reader.stdin.write(line)
                reader.stdin.flush()
        except (OSError, ValueError):
            pass


answers = Answers()


def press_ctrl_c() -> None:
    if WINDOWS:
        ctypes.WinDLL("kernel32").GenerateConsoleCtrlEvent(0, 0)
    else:
        os.kill(os.getpid(), signal.SIGINT)


def listen_to_window(root: Path) -> None:
    def work() -> None:
        while not (root / "data/stop").exists():
            time.sleep(1)
        press_ctrl_c()

    threading.Thread(target=work, daemon=True).start()


def key_of(version: str) -> tuple[int, ...]:
    parts = [int(part) for part in version.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))


def read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}


def write_json(path: Path, value: dict) -> None:
    temporary = path.with_suffix(".tmp")
    with open(temporary, "w", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=1)
        stream.flush()
        os.fsync(stream.fileno())
    os.replace(temporary, path)


class Database:
    def __init__(self, root: Path, password: str) -> None:
        self.password, self.port = password, 0
        base = self._plain(root)
        self.data, self.log = base / "data/database", base / "data/logs/database.log"
        self.bin = base / "program/postgres/bin" if WINDOWS else self._installed()
        self.env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PG")}
        self.env["PGPASSWORD"] = password

    def _installed(self) -> Path:
        found = {folder.parent.name: folder for folder in Path("/usr/lib/postgresql").glob("*/bin") if (folder / "initdb").exists()}
        made_by = self.data / "PG_VERSION"
        version = made_by.read_text().strip() if made_by.exists() else max(found, key=int, default="")
        if version not in found:
            raise RuntimeError(f"Нет базы данных PostgreSQL {version}. Поставь её: apt install postgresql-{version or '16'}")
        return found[version]

    @staticmethod
    def _plain(root: Path) -> Path:
        if not WINDOWS or str(root).isascii():
            return root
        import _winapi

        name = hashlib.sha256(str(root).lower().encode()).hexdigest()[:12]
        for place in ("ProgramData", "PUBLIC"):
            link = Path(os.environ[place]) / f"ModuleFunPay-{name}"
            try:
                if not os.path.lexists(link):
                    _winapi.CreateJunction(str(root), str(link))
                if os.path.samefile(link, root):
                    return link
            except OSError:
                pass
        raise RuntimeError("Бот не работает в папке с русскими буквами. Перенеси его, например, в C:\\ModuleFunPay.")

    def _run(self, tool: str, *args: object, wait: int = 120, quiet: bool = False) -> subprocess.CompletedProcess:
        # Сервер наследует каналы pg_ctl: чтение никогда не закончится.
        out = subprocess.DEVNULL if quiet else subprocess.PIPE
        return subprocess.run([str(self.bin / (tool + ".exe" * WINDOWS)), *map(str, args)], env=self.env, stdin=subprocess.DEVNULL,
                              stdout=out, stderr=out, timeout=wait, creationflags=HIDDEN)

    def _create(self) -> None:
        temporary, password = self.data.with_name("database.new"), self.data.with_name("database.pw")
        shutil.rmtree(temporary, ignore_errors=True)
        password.write_text(self.password, encoding="ascii")
        try:
            result = self._run("initdb", "-D", temporary, "-U", "postgres", "-A", "scram-sha-256", "--pwfile", password,
                               "-E", "UTF8", "--no-locale")
        finally:
            password.unlink(missing_ok=True)
        if result.returncode:
            self.log.write_bytes(result.stdout + result.stderr)
            raise RuntimeError("Не удалось создать базу данных.")
        with open(temporary / "postgresql.conf", "a", encoding="utf-8") as stream:
            stream.write("\nlisten_addresses = '127.0.0.1'\nmax_connections = 60\nshared_buffers = 64MB\n")
            if not WINDOWS:
                stream.write("unix_socket_directories = ''\n")
        os.replace(temporary, self.data)

    def start(self) -> None:
        if not (self.data / "PG_VERSION").exists():
            self._create()
        if self._run("pg_ctl", "-D", self.data, "status").returncode == 0:
            self.port = int((self.data / "postmaster.pid").read_text(encoding="utf-8", errors="replace").splitlines()[3])
            return
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.port = probe.getsockname()[1]
        result = self._run("pg_ctl", "-D", self.data, "-l", self.log, "-w", "-t", "300", "-o", f"-p {self.port}", "start",
                           wait=320, quiet=True)
        if result.returncode:
            raise RuntimeError("База данных не запустилась.")

    def stop(self) -> None:
        self._run("pg_ctl", "-D", self.data, "-m", "fast", "-w", "-t", "60", "stop", quiet=True)

    def sql(self, text: str) -> str:
        result = self._run("psql", "-h", "127.0.0.1", "-p", self.port, "-U", "postgres", "-v", "ON_ERROR_STOP=1", "-tAc", text,
                           wait=1800)
        if result.returncode:
            raise RuntimeError("База данных не ответила: " + result.stderr.decode("utf-8", "replace").strip()[:300])
        return result.stdout.decode("utf-8", "replace").strip()

    def names(self) -> set[str]:
        return set(filter(DATABASE.fullmatch, self.sql("select datname from pg_database").split()))

    def drop(self, name: str) -> None:
        if not DATABASE.fullmatch(name):
            raise ValueError(name)
        self.sql(f"drop database if exists {name} with (force)")

    def copy(self, source: str) -> str:
        target = f"bot_{max(int(name[4:]) for name in self.names() | {source}) + 1}"
        self.sql(f"select pg_terminate_backend(pid) from pg_stat_activity where datname = '{source}'")
        self.sql(f"create database {target} template {source}")
        return target

    def url(self, name: str) -> str:
        return f"postgresql://postgres:{self.password}@127.0.0.1:{self.port}/{name}"


class Bot:
    # Бот закрывается вместе с этим окном: двух копий сразу быть не должно.

    def __init__(self, launcher: "Launcher") -> None:
        self.nonce = secrets.token_hex(8)
        self.ready_file = launcher.data / "ready"
        self.ready_file.unlink(missing_ok=True)
        with open(launcher.data / "logs" / "console.log", "wb") as log:
            self.process = subprocess.Popen([sys.executable, "-s", "-m", "bot.main"], cwd=launcher.folder(), stdout=log,
                                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                            env=launcher.environment(self.nonce))
        launcher.guard(self.process)
        self.started = time.monotonic()

    @property
    def ready(self) -> bool:
        try:
            return self.ready_file.read_text(encoding="ascii") == self.nonce
        except (OSError, UnicodeDecodeError):
            return False

    def wait(self, limit: float | None = None) -> bool:
        while self.process.poll() is None:
            if self.ready:
                return True
            if limit is not None and time.monotonic() - self.started > limit:
                return False
            time.sleep(0.5)
        return self.ready

    def code(self) -> int:
        while self.process.poll() is None:
            time.sleep(0.5)
        return self.process.returncode

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.kill()
        self.process.wait(30)


def write_log(root: Path, text: str) -> None:
    file = root / "data/logs/launcher.log"
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "a", encoding="utf-8") as stream:
            stream.write(f"{time.strftime('%d.%m.%Y %H:%M:%S')} {text}\n")
    except OSError:
        pass


class WrongToken(RuntimeError):
    pass


class Launcher:
    def __init__(self, root: Path = ROOT, mode: str = "") -> None:
        self.root, self.data, self.mode = root, root / "data", mode
        (self.data / "logs").mkdir(parents=True, exist_ok=True)
        self.settings_file, self.state_file = self.data / "settings.json", self.data / "launcher.json"
        self.settings = read_json(self.settings_file)
        if "database_password" not in self.settings:
            if (self.data / "database").exists():
                raise RuntimeError("Пропал файл data\\settings.json, без него бот не откроет свои данные. Верни его на место.")
            self.settings |= {"database_password": secrets.token_hex(24),
                              "encryption_key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()}
            write_json(self.settings_file, self.settings)
        self.state = {"version": "", "database": "", "trial": None, "previous": "", "backup": "", "accepted": 0, "failed": {}}
        self.state |= read_json(self.state_file)
        self.database = Database(root, self.settings["database_password"])
        self.job = None

    def save(self) -> None:
        write_json(self.state_file, self.state)

    def folder(self, version: str = "") -> Path:
        return self.root / "versions" / (version or self.state["version"])

    def about(self, version: str = "") -> dict:
        return read_json(self.folder(version) / "version.json")

    def usable(self, version) -> bool:
        return (isinstance(version, str) and bool(VERSION.fullmatch(version)) and (self.folder(version) / "bot/main.py").exists()
                and (self.root / "libs" / self.libs(version)).is_dir())

    def libs(self, version: str = "") -> str:
        return self.about(version).get("libs", {}).get(sys.platform, "?")

    def environment(self, nonce: str = "") -> dict[str, str]:
        env = {name: value for name, value in os.environ.items() if not name.upper().startswith("PYTHON")}
        about = self.about()
        env.update({
            "PYTHONPATH": os.pathsep.join((str(self.folder()), str(self.root / "libs" / self.libs()))),
            "PYTHONUTF8": "1", "PYTHONNOUSERSITE": "1",
            "MF_HOME": str(self.root), "MF_RUN": nonce, "MF_SITE": about["site"],
            "TELEGRAM_BOT_TOKEN": self.settings.get("token", ""), "ADMIN_IDS": str(self.settings.get("owner", "")),
            "TELEGRAM_PROXY_URL": self.settings.get("proxy", ""), "ENCRYPTION_KEY": self.settings["encryption_key"],
            "DATABASE_URL": self.database.url(self.state["database"]), "REDIS_URL": "memory://",
            "PLUGINS_DIR": str(self.data / "plugins"), "SECRET_STORE_PATH": str(self.data / "secret-store"),
            "LOG_DIR": str(self.data / "logs"),
        })
        return env

    def choose_version(self) -> None:
        if not self.usable(self.state["version"]):
            found = [folder.name for folder in (self.root / "versions").glob("*") if self.usable(folder.name)]
            if not found:
                raise RuntimeError("Не хватает файлов бота. Распакуй архив целиком и запусти ещё раз.")
            self.state["version"] = max(found, key=key_of)
            self.save()

    def choose_database(self) -> None:
        if not self.state["database"]:
            if "bot_1" not in self.database.names():
                self.database.sql("create database bot_1")
            self.state["database"] = "bot_1"
        self.save()

    def begin(self) -> None:
        path = self.data / "update.json"
        wanted = read_json(path).get("version", "")
        path.unlink(missing_ok=True)
        if self.state["trial"] or not self.usable(wanted) or key_of(wanted) <= key_of(self.state["version"]):
            return
        try:
            copy = self.database.copy(self.state["database"])
        except (RuntimeError, subprocess.TimeoutExpired) as error:
            self.log(f"{wanted}: the database was not copied: {error}")
            self.state["failed"][wanted] = time.time()
            self.save()
            return
        self.state |= {"trial": {"version": self.state["version"], "database": self.state["database"]},
                       "version": wanted, "database": copy}
        self.save()

    def accept(self) -> None:
        trial, old_backup = self.state["trial"], self.state["backup"]
        self.state |= {"trial": None, "previous": trial["version"], "backup": trial["database"], "accepted": time.time()}
        self.save()
        self.log(f"updated {trial['version']} -> {self.state['version']}")
        if old_backup:
            self.database.drop(old_backup)
        self.clean()
        self.renew_self()

    def go_back(self) -> None:
        trial, bad, copy = self.state["trial"], self.state["version"], self.state["database"]
        self.state |= {"trial": None, "version": trial["version"], "database": trial["database"]}
        self.state["failed"][bad] = time.time()
        self.save()
        self.log(f"{bad} did not start, back to {trial['version']}")
        self.keep_log(bad)
        self.database.drop(copy)

    def leave(self) -> None:
        bad = self.state["version"]
        self.state |= {"version": self.state["previous"], "previous": ""}
        self.state["failed"][bad] = time.time()
        self.save()
        self.log(f"{bad} keeps falling, back to {self.state['version']}")
        self.keep_log(bad)

    def clean(self) -> None:
        keep = {self.state["version"], self.state["previous"]}
        libs = {self.libs(version) for version in keep if version}
        for parent, names in (("versions", keep), ("libs", libs)):
            for folder in (self.root / parent).iterdir():
                if folder.name not in names:
                    shutil.rmtree(folder, ignore_errors=True)

    def renew_self(self) -> None:
        source, target = self.folder() / "launcher/start.py", self.root / "program/start.py"
        try:
            text = source.read_bytes()
            if text != target.read_bytes():
                compile(text, "start.py", "exec")
                temporary = target.with_suffix(".tmp")
                temporary.write_bytes(text)
                os.replace(temporary, target)
        except (OSError, SyntaxError, ValueError) as error:
            self.log(f"the launcher was not renewed: {error}")
        if not WINDOWS:
            return
        source, target, old = self.folder() / "launcher/window.exe", self.root / "Запуск.exe", self.root / "program/old.exe"
        mark = self.root / "program/window.id"
        try:
            made_from = (self.folder() / "launcher/window.id").read_bytes()
            if made_from != mark.read_bytes() and target.exists():
                old.unlink(missing_ok=True)
                temporary = self.root / "program/new.exe"
                shutil.copyfile(source, temporary)
                os.replace(target, old)
                os.replace(temporary, target)
                mark.write_bytes(made_from)
        except OSError as error:
            self.log(f"the window was not renewed: {error}")

    def log(self, text: str) -> None:
        write_log(self.root, text)

    def keep_log(self, version: str) -> None:
        try:
            shutil.copyfile(self.data / "logs" / "console.log", self.data / "logs" / f"failed-{version}.log")
        except OSError:
            pass

    def guard(self, process: subprocess.Popen) -> None:
        if not WINDOWS:
            return
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = ctypes.c_void_p
        if self.job is None:
            self.job = kernel.CreateJobObjectW(None, None)
            limits = (ctypes.c_byte * 144)()
            ctypes.c_uint32.from_buffer(limits, 16).value = 0x2000
            if not kernel.SetInformationJobObject(ctypes.c_void_p(self.job), 9, limits, 144):
                self.log(f"no job object: {ctypes.get_last_error()}")
        handle = ctypes.c_void_p(int(process._handle))  # type: ignore[attr-defined]
        if not kernel.AssignProcessToJobObject(ctypes.c_void_p(self.job), handle):
            self.log(f"the bot is outside the job: {ctypes.get_last_error()}")

    def ask_owner(self) -> None:
        command = [sys.executable, "-s", str(self.folder() / "launcher/first_run.py"), str(self.settings_file)]
        if self.mode == "--setup":
            if subprocess.call([*command, "--terminal"], env=self.environment()):
                raise KeyboardInterrupt
            return
        if self.mode == "--background":
            code = subprocess.call([*command, "--background"], env=self.environment(), stdin=subprocess.DEVNULL)
            if code == BAD_TOKEN:
                raise WrongToken("Бот не подключён или Telegram больше не принимает его токен. Запусти установку ещё раз.")
            if code:
                raise RuntimeError(f"first_run.py: {code}")
            self.settings = read_json(self.settings_file)
            return
        with subprocess.Popen(command, env=self.environment(), stdin=subprocess.PIPE) as reader:
            answers.reader = reader
            code = reader.wait()
            answers.reader = None
        if code:
            raise KeyboardInterrupt
        self.settings = read_json(self.settings_file)

    def run(self) -> None:
        stops = falls = 0
        while True:
            show("wait", "Это займёт до минуты")
            self.begin()
            bot = Bot(self)
            try:
                ready = bot.wait(READY_SECONDS if self.state["trial"] else None)
                if self.state["trial"]:
                    if not ready:
                        bot.stop()
                        self.go_back()
                        continue
                    self.accept()
                if ready:
                    name = self.settings.get("name", "")
                    show("work", name=name, link=f"https://t.me/{name}")
                code = bot.code()
            except KeyboardInterrupt:
                if not WINDOWS and bot.process.poll() is None:
                    bot.process.send_signal(signal.SIGINT)
                try:
                    bot.process.wait(45)
                except subprocess.TimeoutExpired:
                    pass
                finally:
                    bot.stop()
                raise
            if code == RESTART_CODE:
                stops = falls = 0
                continue
            self.log(f"the bot stopped with code {code}, ready: {ready}")
            soon = time.monotonic() - bot.started < CRASH_SECONDS
            stops = stops + 1 if soon else 1
            falls = falls + 1 if soon and ready else 0
            if falls >= 3 and self.usable(self.state["previous"]) and time.time() - self.state["accepted"] < 24 * 3600:
                self.leave()
                stops = falls = 0
                continue
            pause = PAUSES[min(stops, len(PAUSES)) - 1]
            show("wait", f"Бот остановился. Запущу его снова через {pause} сек.\nПодробности: data\\logs\\console.log")
            time.sleep(pause)
            self.ask_owner()


def lock(stream) -> None:
    if WINDOWS:
        import msvcrt

        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)  # type: ignore[attr-defined]


def only_one(root: Path, mode: str = "", wait: int = 70):
    # Две копии с одним токеном работать не должны.
    stop = root / "data/stop"
    stream = open(root / "data" / "lock", "a+b")
    for _ in range(wait):
        stream.seek(0)
        try:
            lock(stream)
            stop.unlink(missing_ok=True)
            return stream
        except OSError:
            if mode != "--background":
                stop.touch()
            time.sleep(1)
    stop.unlink(missing_ok=True)
    raise RuntimeError("Бот уже запущен в другом окне.")


def main(mode: str = "") -> int:
    if WINDOWS:
        ctypes.WinDLL("kernel32").SetConsoleCtrlHandler(None, 0)
    for number in (signal.SIGTERM, signal.SIGINT):
        signal.signal(number, signal.default_int_handler)
    if not mode:
        answers.listen()
    launcher = None
    try:
        (ROOT / "data").mkdir(exist_ok=True)
        held = only_one(ROOT, mode)  # noqa: F841  until the program ends
        if mode == "--background":
            listen_to_window(ROOT)
        launcher = Launcher(ROOT, mode)
        launcher.choose_version()
        launcher.ask_owner()
        if mode == "--setup":
            return 0
        show("wait", "Это займёт до минуты")
        launcher.database.start()
        launcher.choose_database()
        launcher.run()
    except KeyboardInterrupt:
        return 1 if mode == "--setup" else 0
    except (RuntimeError, OSError, ValueError, KeyError, subprocess.SubprocessError) as error:
        reason = str(error) if isinstance(error, RuntimeError) else "Подробности в папке data\\logs"
        show("error", reason)
        write_log(ROOT, f"{type(error).__name__}: {error}")
        return BAD_TOKEN if isinstance(error, WrongToken) else 1
    finally:
        if launcher is not None and launcher.database.port:
            launcher.database.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main(*sys.argv[1:2]))
