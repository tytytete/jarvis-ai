"""Локальный Web-UI Джарвиса.

Запуск:  ./jarvis --ui  (или .venv/bin/python -m ui.server)
Открывает браузер на http://127.0.0.1:8288

Архитектура: сервер — тонкая обёртка над core.app_core.JarvisCore.
Любые новые возможности добавляются в JarvisCore и автоматически
доступны здесь через /api/*.
"""
import json
import os
import threading
import sqlite3
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from utils.env import load_env

load_env()

from core.app_core import JarvisCore, EDITABLE_ENV_KEYS  # noqa: E402

HOST = "127.0.0.1"
PORT = 8288
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")

core = JarvisCore(voice=True)


def _mask(key):
    if not key:
        return ""
    if len(key) <= 8:
        return "•" * len(key)
    return key[:4] + "…" + key[-4:]


class Handler(BaseHTTPRequestHandler):
    server_version = "JarvisUI/1.0"

    def log_message(self, fmt, *args):  # тихий сервер
        pass

    # --- helpers ---------------------------------------------------------------

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if not length:
            return {}
        raw = self.rfile.read(length)
        try:
            return json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return {}

    # --- GET --------------------------------------------------------------------

    def do_GET(self):
        if self.path == "/" or self.path.startswith("/index.html"):
            self._serve_static("index.html", "text/html; charset=utf-8")
        elif self.path.startswith("/api/state"):
            self._json({
                "state": core.get_state(),
                "model": core.llm.models[core.llm._model_idx],
                "voice": core.voice,
                "listening": core.listening_enabled,
                "timers": core.router.timers.items(),
            })
        elif self.path.startswith("/api/config"):
            cfg = core.get_config()
            env = dict(cfg["env"])
            env["ANYMODEL_API_KEY"] = _mask(env.get("ANYMODEL_API_KEY", ""))
            self._json({"env": env, "settings": cfg["settings"],
                        "current_model": cfg["current_model"], "models": cfg["models"]})
        elif self.path.startswith("/api/apps"):
            self._json({"aliases": core.get_apps()})
        elif self.path.startswith("/api/events"):
            from urllib.parse import urlparse, parse_qs
            q = parse_qs(urlparse(self.path).query)
            since = (q.get("since") or ["0"])[0]
            try:
                since = int(since)
            except ValueError:
                since = 0
            self._json(core.get_events(since))
        else:
            self._json({"error": "not found"}, 404)

    def _serve_static(self, name, content_type):
        path = os.path.join(STATIC_DIR, name)
        if not os.path.exists(path):
            self._json({"error": "not found"}, 404)
            return
        with open(path, "rb") as f:
            body = f.read()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _memory(self, data):
        if self.headers.get("Origin") not in (f"http://{HOST}:{PORT}", f"http://localhost:{PORT}"):
            self._json({"error": "Открой настройки в окне Джарвиса."}, 403)
            return
        memory = core.router.memory
        try:
            action = data.get("action")
            offset = max(0, min(int(data.get("offset", 0)), 10000000))
            message = ""
            revision = memory.revision
            if action == "save":
                key = int(data["id"]) if data.get("id") else None
                message = memory.save(str(data["body"]), replace=key)
            elif action == "delete":
                message = memory.delete(int(data["id"]))
            elif action == "clear" and data.get("confirm") is True:
                memory.clear()
                message = "Память очищена."
                offset = 0
            elif action in ("enabled", "auto") and isinstance(data.get("value"), bool):
                memory.option(action, data["value"])
            elif action != "list":
                raise ValueError
            if memory.revision != revision:
                core.history.clear()
            page = memory.page(offset)
            if offset and not page["notes"]:
                offset = 0
                page = memory.page()
            self._json(dict(page, offset=offset, message=message))
        except (ValueError, KeyError, TypeError, AttributeError, OverflowError):
            self._json({"error": "Проверь параметры записи."}, 400)
        except sqlite3.Error:
            self._json({"error": "Не удалось открыть память."}, 503)

    # --- POST --------------------------------------------------------------------

    def do_POST(self):
        data = self._read_body()
        if self.path == "/api/memory":
            self._memory(data)
        elif self.path == "/api/screen-access":
            from core.screen_access import ensure_access, reset_access, ScreenError
            reset = isinstance(data, dict) and data.get("reset") is True
            if reset and self.headers.get("Origin") != f"http://{HOST}:{PORT}":
                self._json({"message": "Открой настройки в окне Jarvis."}, 403)
                return
            try:
                if reset:
                    reset_access()
                else:
                    ensure_access(manual=True)
                self._json({"allowed": True, "message": "Доступ к экрану разрешён."})
            except ScreenError as exc:
                self._json({"allowed": False, "message": str(exc)})
        elif self.path == "/api/command":
            text = (data.get("text") or "").strip()
            if not text:
                self._json({"error": "пустой текст"}, 400)
                return
            # команда обрабатывается в отдельном потоке, чтобы UI не вис
            result = {}

            def work():
                result["answer"] = core.dispatch(text)

            t = threading.Thread(target=work, daemon=True)
            t.start()
            t.join(timeout=120)
            if t.is_alive():
                self._json({"answer": "Джарвис всё ещё думает… (таймаут ожидания)", "state": core.get_state()})
                return
            self._json({"answer": result.get("answer", "Нет ответа."),
                        "state": core.get_state()})
        elif self.path == "/api/config":
            env_updates = data.get("env") or {}
            settings_updates = data.get("settings") or {}
            # защита: если ключ пришёл замаскированным — не трогаем
            if "…" in env_updates.get("ANYMODEL_API_KEY", "") or env_updates.get(
                    "ANYMODEL_API_KEY", "") == "•" * len(env_updates.get("ANYMODEL_API_KEY", "")):
                env_updates.pop("ANYMODEL_API_KEY", None)
            env_updates = {k: v for k, v in env_updates.items() if k in EDITABLE_ENV_KEYS}
            cfg = core.save_config(env_updates, settings_updates)
            self._json({"saved": True, "current_model": cfg["current_model"],
                        "models": cfg["models"]})
        elif self.path == "/api/apps":
            saved = core.save_apps(data.get("aliases") or {})
            self._json({"saved": True, "count": len(saved)})
        elif self.path == "/api/shutdown":
            self._json({"ok": True})
            core.stop_listening()
            threading.Thread(target=self.server.shutdown, daemon=True).start()
        else:
            self._json({"error": "not found"}, 404)


def open_ui_window(url):
    """Открывает UI как отдельное окно приложения (без панелей браузера).

    macOS: Chrome/Edge запускаются через `/usr/bin/open` (LaunchServices), а НЕ
    напрямую бинарником. Прямой запуск ломается из-за TCC: наш ad-hoc-подписанный
    бандл не имеет права писать в профиль Chrome
    (`SingletonLock: Operation not permitted`), и окно не открывается.
    Через `open` браузер стартует под своей личностью — как при клике по иконке.
    """
    import shutil
    import subprocess
    import sys

    if sys.platform == "darwin":
        for app in ("Google Chrome", "Microsoft Edge", "Chromium"):
            if os.path.exists("/Applications/%s.app" % app):
                try:
                    rc = subprocess.run(
                        ["/usr/bin/open", "-na", app, "--args", "--app=%s" % url],
                        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                    ).returncode
                    if rc == 0:
                        return
                except OSError:
                    continue
        webbrowser.open(url)
        return

    if sys.platform.startswith("win"):
        pf = os.environ.get("ProgramFiles", r"C:\Program Files")
        pfx = os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")
        candidates = [
            os.path.join(pf, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(pfx, r"Google\Chrome\Application\chrome.exe"),
            os.path.join(pfx, r"Microsoft\Edge\Application\msedge.exe"),
        ]
    else:
        candidates = [shutil.which(n) for n in ("google-chrome", "chromium", "microsoft-edge")]

    for exe in candidates:
        if exe and os.path.exists(exe):
            try:
                subprocess.Popen([exe, f"--app={url}"],
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                return
            except OSError:
                continue
    webbrowser.open(url)


def run(open_browser=True):
    server = ThreadingHTTPServer((HOST, PORT), Handler)
    core.router.timers.start(core.on_alarm)
    threading.Thread(target=core.preload_voice, daemon=True).start()
    url = f"http://{HOST}:{PORT}"
    print(f"Джарвис UI: {url}  (Ctrl+C — выход)")
    if open_browser:
        threading.Timer(0.5, lambda: open_ui_window(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nСервер остановлен.")
    finally:
        core.router.timers.close()
        server.server_close()


if __name__ == "__main__":
    run()
