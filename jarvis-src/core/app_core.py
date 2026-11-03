"""JarvisCore — единая точка входа в логику Джарвиса.

Фасад над Router / LLMClient / System / TTS. Используется:
- CLI (main.py, пока напрямую через dispatch — сюда мигрирует позже)
- Web-UI (ui/server.py)
- любые будущие интерфейсы (десктопный клиент, боты и т.д.)

Все новые возможности добавляй сюда — тогда они автоматически
появятся во всех интерфейсах.
"""
import os
import subprocess
import threading
import time

from core.config import (
    load_apps, load_settings, ENV_PATH, SETTINGS_PATH, APPS_PATH,
)
from core.llm_client import LLMClient
from core.router import Router
from core.system_mac import MacSystem
from core.voice.tts import preload as tts_preload

# Ключи .env, доступные для чтения/записи через UI
EDITABLE_ENV_KEYS = (
    "ANYMODEL_API_KEY",
    "ANYMODEL_BASE_URL",
    "ANYMODEL_MODEL",
    "ANYMODEL_FALLBACK",
    "LLM_TIMEOUT",
)


class JarvisCore:
    """Держит состояние ассистента: компоненты, историю диалога, настройки."""

    def __init__(self, voice=True):
        from utils.env import load_env
        load_env()  # конфиги всегда берутся из файлов проекта (.env важнее шелла)
        self.settings = load_settings()
        if not os.getenv("ANYMODEL_API_KEY") and self.settings.get("anymodel_api_key"):
            os.environ["ANYMODEL_API_KEY"] = self.settings["anymodel_api_key"]
        self.voice = voice and bool(self.settings.get("tts_enabled"))
        self.history = []
        self.router = Router()
        self.system = MacSystem()
        self._llm_lock = threading.Lock()
        self.llm = LLMClient()
        # Флаги состояния для визуального ядра UI
        self.state = "idle"            # idle | thinking | speaking
        self._state_lock = threading.Lock()
        # Фоновая прослушка wake-word «Джарвис»
        self.listening_enabled = bool(self.settings.get("listening_enabled"))
        self._listener_thread = None
        self._listener_stop = threading.Event()

    # --- состояние для визуализации -------------------------------------------

    def set_state(self, state):
        with self._state_lock:
            self.state = state

    def get_state(self):
        with self._state_lock:
            return self.state

    # --- режим прослушки (wake-word «Джарвис») --------------------------------

    def _ack(self):
        """Короткий звуковой отклик после wake-word (macOS afplay)."""
        try:
            subprocess.Popen(
                ["afplay", "/System/Library/Sounds/Ping.aiff"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
        except OSError:
            pass

    def _voice_loop(self):
        """Фоновый цикл: ждём wake-word, затем команду, выполняем её."""
        from core.voice.stt import VoiceListener
        try:
            listener = VoiceListener()
        except Exception as exc:
            from utils.logger import get_logger
            get_logger("app_core").warning("VoiceListener недоступен: %s", exc)
            self.listening_enabled = False
            return

        from utils.logger import get_logger
        log = get_logger("app_core")

        while not self._listener_stop.is_set():
            try:
                tail = listener.listen_for_wake(stop_event=self._listener_stop)
            except Exception as exc:
                log.warning("listen_for_wake: %s", exc)
                time.sleep(1.0)
                continue
            if self._listener_stop.is_set() or tail is None:
                continue

            self._ack()
            try:
                command = tail or listener.listen_for_command(stop_event=self._listener_stop)
            except Exception as exc:
                log.warning("listen_for_command: %s", exc)
                command = None

            if self._listener_stop.is_set():
                continue
            if not command:
                continue

            log.info("голосовая команда: %s", command)
            if self.router.route(command).get("intent") == Router.INTENT_EXIT:
                log.info("голосовой выход — останавливаю прослушку")
                self._disable_listening()
                from core.voice.tts import speak
                if self.voice:
                    speak("До связи!")
                break
            self.dispatch(command)

    def _disable_listening(self):
        self.listening_enabled = False
        self._listener_stop.set()
        self.settings["listening_enabled"] = False
        _write_json(SETTINGS_PATH, self.settings)

    def start_listening(self):
        """Запускает фоновую прослушку wake-word (идемпотентно)."""
        if self._listener_thread is not None and self._listener_thread.is_alive():
            return
        self._listener_stop.clear()
        self._listener_thread = threading.Thread(
            target=self._voice_loop, name="jarvis-listener", daemon=True,
        )
        self._listener_thread.start()

    def stop_listening(self):
        """Останавливает фоновую прослушку и ждёт завершения потока."""
        self._listener_stop.set()
        if self._listener_thread is not None:
            self._listener_thread.join(timeout=3)
            self._listener_thread = None

    def apply_listening(self, enabled):
        """Включает/выключает режим прослушки согласно настройке."""
        enabled = bool(enabled)
        if enabled == self.listening_enabled:
            return
        self.listening_enabled = enabled
        if enabled:
            self.start_listening()
        else:
            self.stop_listening()

    # --- обработка команд ------------------------------------------------------

    def dispatch(self, text):
        """Fast-Path → локально, иначе Slow-Path → LLM. Возвращает текст ответа."""
        from main import dispatch  # импорт здесь, чтобы не было циклов
        self.set_state("thinking")
        try:
            answer = dispatch(
                text, self.llm, self.router, self.system,
                self.settings, history=self.history, voice=self.voice,
            )
        finally:
            self.set_state("speaking" if self.voice else "idle")
        if answer is None:
            answer = "До связи!"
        threading.Timer(2.0, lambda: self.set_state("idle")).start()
        return answer

    # --- настройки --------------------------------------------------------------

    def get_config(self):
        """Снимок конфигурации для UI (ключ маскируется в API сервера)."""
        env = _read_env()
        return {
            "env": {k: env.get(k, "") for k in EDITABLE_ENV_KEYS},
            "settings": dict(self.settings),
            "current_model": self.llm.models[self.llm._model_idx],
            "models": list(self.llm.models),
        }

    def save_config(self, env_values=None, settings_values=None):
        """Сохраняет настройки и горячо применяет их без перезапуска.

        env_values: dict ключей .env (только EDITABLE_ENV_KEYS).
        settings_values: dict ключей config/settings.json.
        """
        if settings_values:
            self.settings.update(settings_values)
            _write_json(SETTINGS_PATH, self.settings)
            self.voice = bool(self.settings.get("tts_enabled", self.voice))
            self.apply_listening(self.settings.get("listening_enabled", False))
            with self._llm_lock:
                self.llm = LLMClient()  # vision_models и др. читаются из settings
        return self.get_config()

    # --- алиасы приложений ---------------------------------------------------

    def get_apps(self):
        """Словарь алиасов: {'роблокс': 'Roblox', ...}."""
        return load_apps().get("aliases", {})

    def save_apps(self, aliases):
        """Перезаписывает config/apps.json и горячо обновляет роутер."""
        clean = {
            str(k).strip().lower(): str(v).strip()
            for k, v in (aliases or {}).items()
            if str(k).strip() and str(v).strip()
        }
        _write_json(APPS_PATH, {"aliases": clean})
        self.router.aliases = dict(clean)
        return clean

    def preload_voice(self):
        if self.voice:
            tts_preload()
        if self.listening_enabled:
            self.start_listening()


def _read_env(path=ENV_PATH):
    values = {}
    if not os.path.exists(path):
        return values
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            values[k.strip()] = v.strip().strip('"').strip("'")
    return values


def _write_env(updates, path=ENV_PATH):
    lines_out = []
    seen = set()
    if os.path.exists(path):
        with open(path, "r", encoding="utf-8") as f:
            raw_lines = f.readlines()
    else:
        raw_lines = []
    for line in raw_lines:
        stripped = line.strip()
        if stripped and not stripped.startswith("#") and "=" in stripped:
            key = stripped.split("=", 1)[0].strip()
            if key in updates:
                lines_out.append("%s=%s\n" % (key, updates[key]))
                seen.add(key)
                continue
        lines_out.append(line)
    for key, value in updates.items():
        if key not in seen:
            lines_out.append("%s=%s\n" % (key, value))
    with open(path, "w", encoding="utf-8") as f:
        f.writelines(lines_out)


def _write_json(path, data):
    import json
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
