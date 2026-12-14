"""Text-to-Speech.

Движки (выбираются через settings.json → tts_engine):
  - piper — локальные русские голоса;
  - edge  — Microsoft Edge TTS (быстрый нейросетевой голос, ~0.5 с, нужен интернет);
  - say   — системный macOS `say` (мгновенно, офлайн);
  - xtts  — XTTS v2 с клонированием из voice.mp3 (медленно на CPU, ~5-10 с).

По умолчанию `auto` = edge → фолбэк на say. Озвучка идёт в фоновом потоке.
"""
import wave
from functools import lru_cache
import os
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import time

from utils.logger import get_logger

log = get_logger("tts")

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_VOICE = os.path.join(ROOT_DIR, "voice.mp3")
DEFAULT_EDGE_VOICE = "ru-RU-DmitryNeural"

_CACHE_DIR = os.path.join(ROOT_DIR, ".cache")
os.environ.setdefault("TTS_HOME", os.path.join(_CACHE_DIR, "tts"))
os.environ.setdefault("MPLCONFIGDIR", os.path.join(_CACHE_DIR, "mpl"))
os.environ.setdefault("COQUI_TOS_AGREED", "1")

_engine = None
_engine_failed = False
_engine_lock = threading.Lock()

# «Предохранитель» для edge-tts: если сервис недоступен (403 и т.п.) — не
# тратим время на повторные попытки перед каждой фразой, сразу говорим через say.
EDGE_COOLDOWN = 600  # 10 минут
_edge_down_until = 0.0
_edge_lock = threading.Lock()


def _edge_available():
    with _edge_lock:
        return time.time() >= _edge_down_until


def _edge_mark_down(reason=""):
    global _edge_down_until
    with _edge_lock:
        _edge_down_until = time.time() + EDGE_COOLDOWN
    log.warning("edge-tts недоступен%s — %d мин озвучиваем через say",
                (": " + str(reason)) if reason else "", EDGE_COOLDOWN // 60)


def _load_settings():
    from core.config import load_settings
    return load_settings()


# --- macOS say ---------------------------------------------------------------

def _say(text, rate=0):
    if shutil.which("say") is None:
        return False
    try:
        cmd = ["say"]
        try:
            rate = int(rate or 0)
        except (TypeError, ValueError):
            rate = 0
        if rate > 0:
            cmd += ["-r", str(rate)]
        cmd.append(text)
        return subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    except OSError:
        return False


# --- Microsoft Edge TTS ------------------------------------------------------

def _edge_synthesize(text, voice, out_path, rate="+0%"):
    import asyncio
    import edge_tts

    async def go():
        await edge_tts.Communicate(text, voice, rate=rate).save(out_path)

    asyncio.run(go())


def _split_sentences(text, max_len=160):
    """Режет ответ на фразы (по предложениям), чтобы озвучка начиналась раньше.

    Обычные предложения НЕ склеиваются (иначе первый звук ждёт синтеза всего
    ответа); склеиваем только совсем короткие обрывки (<24 символов).
    """
    text = (text or "").strip()
    if not text:
        return []
    parts = [p.strip() for p in re.split(r"(?<=[.!?…:;])\s+", text) if p.strip()]
    chunks = []
    for part in parts:
        if chunks and len(chunks[-1]) < 24 and len(chunks[-1]) + 1 + len(part) <= max_len:
            chunks[-1] += " " + part
        else:
            chunks.append(part)
    # слишком длинные фразы режем по запятым/пробелам
    out = []
    for chunk in chunks:
        while len(chunk) > max_len:
            cut = chunk.rfind(",", 0, max_len)
            if cut < 40:
                cut = chunk.rfind(" ", 0, max_len)
            if cut < 40:
                cut = max_len
            out.append(chunk[:cut + 1].strip())
            chunk = chunk[cut + 1:].strip()
        if chunk:
            out.append(chunk)
    return out or [text]


# --- XTTS v2 (медленный, для клонированного голоса) -------------------------

class _XttsEngine:
    def __init__(self):
        self._tts = None
        self._device = None
        self._synth_lock = threading.Lock()

    def _ensure(self):
        if self._tts is not None:
            return True
        try:
            import torch  # noqa: F401
            from TTS.api import TTS
        except Exception as exc:
            log.warning("XTTS: нет torch/coqui-tts — %s", exc)
            return False
        try:
            device = "cpu"
            self._tts = TTS("tts_models/multilingual/multi-dataset/xtts_v2").to(device)
            self._device = device
            log.info("XTTS: модель загружена (device=%s)", device)
            return True
        except Exception as exc:
            log.warning("XTTS: не удалось загрузить модель — %s", exc)
            self._tts = None
            return False

    def synthesize(self, text, out_path, reference_voice, language, speed=1.0):
        if not self._ensure():
            return False
        try:
            with self._synth_lock:
                kwargs = {"text": text, "language": language, "file_path": out_path}
                if reference_voice and os.path.exists(reference_voice):
                    kwargs["speaker_wav"] = reference_voice
                try:
                    speed = float(speed or 1.0)
                except (TypeError, ValueError):
                    speed = 1.0
                if speed != 1.0:
                    kwargs["speed"] = speed
                self._tts.tts_to_file(**kwargs)
            return os.path.exists(out_path) and os.path.getsize(out_path) > 0
        except Exception as exc:
            log.warning("XTTS: ошибка синтеза — %s", exc)
            return False


def _get_engine():
    global _engine, _engine_failed
    with _engine_lock:
        if _engine is None and not _engine_failed:
            candidate = _XttsEngine()
            if candidate._ensure():
                _engine = candidate
            else:
                _engine_failed = True
    return _engine


# --- воспроизведение --------------------------------------------------------

def _play(path):
    if shutil.which("afplay") is None:
        return False
    try:
        result = subprocess.run(
            ["afplay", path],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=600,
        )
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def _synth_to_temp(text, settings):
    """Синтезирует текст во временный файл. Возвращает путь или None."""
    fd, out_path = tempfile.mkstemp(suffix=".mp3")
    os.close(fd)
    try:
        voice = settings.get("tts_edge_voice") or DEFAULT_EDGE_VOICE
        rate = settings.get("tts_edge_rate") or "+0%"
        _edge_synthesize(text, voice, out_path, rate=rate)
        return out_path if os.path.getsize(out_path) > 0 else None
    except Exception as exc:
        log.warning("edge-tts недоступен: %s", exc)
        try:
            os.remove(out_path)
        except OSError:
            pass
        return None


def _edge_speak(text, settings):
    """Конвейер: синтез следующего куска идёт параллельно проигрыванию текущего.

    Возвращает (played_any, rest_text): rest_text нужно озвучить через say,
    если edge упал на середине/в начале.
    """
    chunks = _split_sentences(text)
    if not chunks:
        return False, ""

    files = queue.Queue(maxsize=2)
    state = {"failed_at": None}

    def producer():
        try:
            for idx, chunk in enumerate(chunks):
                path = _synth_to_temp(chunk, settings)
                if path is None:
                    state["failed_at"] = idx
                    return
                files.put((idx, path))
        except Exception:
            log.exception("Ошибка синтеза речи")
            state["failed_at"] = idx
        finally:
            files.put(None)

    threading.Thread(target=producer, daemon=True).start()

    playback_failed = None
    played_any = False
    while True:
        item = files.get()
        if item is None:
            break
        index, path = item
        try:
            if playback_failed is None:
                if _play(path):
                    played_any = True
                else:
                    playback_failed = index
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    failed_at = playback_failed if playback_failed is not None else state["failed_at"]
    if failed_at is not None:
        return played_any, " ".join(chunks[failed_at:])
    return played_any, ""


@lru_cache(maxsize=2)
def _piper_voice(name):
    from piper_tts import PiperVoice
    return PiperVoice.load(os.path.join(_CACHE_DIR, "piper", f"ru_RU-{name}-medium.onnx"))


def _piper_wav(text, path, settings):
    try:
        from piper_tts import SynthesisConfig
        name = settings.get("tts_piper_voice", "dmitri")
        if name not in ("denis", "dmitri"):
            name = "dmitri"
        speed = min(1.5, max(0.8, float(settings.get("tts_piper_speed", 1.12))))
        with _engine_lock, wave.open(path, "wb") as output:
            _piper_voice(name).synthesize_wav(text, output, SynthesisConfig(length_scale=1 / speed))
        return os.path.getsize(path) > 44
    except Exception:
        log.exception("Piper недоступен")
        return False


def _local_speak(text, synthesize):
    """Пока звучит одна фраза, готовим следующую."""
    chunks = _split_sentences(text, max_len=120)
    if not chunks:
        return False, ""

    files = queue.Queue(maxsize=2)
    state = {"failed_at": None}

    def producer():
        try:
            for idx, chunk in enumerate(chunks):
                fd, path = tempfile.mkstemp(suffix=".wav")
                os.close(fd)
                if not synthesize(chunk, path):
                    try:
                        os.remove(path)
                    except OSError:
                        pass
                    state["failed_at"] = idx
                    return
                files.put((idx, path))
        except Exception:
            log.exception("Ошибка синтеза речи")
            state["failed_at"] = idx
        finally:
            files.put(None)

    threading.Thread(target=producer, daemon=True).start()

    playback_failed = None
    played_any = False
    while True:
        item = files.get()
        if item is None:
            break
        index, path = item
        try:
            if playback_failed is None:
                if _play(path):
                    played_any = True
                else:
                    playback_failed = index
        finally:
            try:
                os.remove(path)
            except OSError:
                pass

    failed_at = playback_failed if playback_failed is not None else state["failed_at"]
    if failed_at is not None:
        return played_any, " ".join(chunks[failed_at:])
    return played_any, ""


def _speak_worker(text):
    settings = _load_settings()
    engine = (settings.get("tts_engine") or "say").lower()
    say_rate = settings.get("tts_say_rate") or 0

    if engine == "piper":
        _, rest = _local_speak(text, lambda chunk, path: _piper_wav(chunk, path, settings))
        if rest:
            _say(rest, say_rate)
        return

    # 1) edge — нейросетевой голос (opt-in), иначе фолбэк на say.
    #    Если недавно был сбой — сразу say, без ожидания таймаутов edge.
    if engine in ("edge", "auto") and _edge_available():
        played, rest = _edge_speak(text, settings)
        if played and not rest:
            return
        if not played:
            _edge_mark_down("нет ответа")
        if rest:
            _say(rest, say_rate)
            return
        if not played:
            _say(text, say_rate)
        return

    # 2) xtts — клонированный голос (opt-in), конвейер по предложениям
    if engine == "xtts":
        eng = _get_engine()
        if eng is not None:
            played, rest = _local_speak(text, lambda chunk, path: eng.synthesize(
                chunk, path, settings.get("tts_reference_voice") or DEFAULT_VOICE,
                settings.get("tts_language") or "ru", speed=settings.get("tts_xtts_speed") or 1.0))
            if played and not rest:
                return
            if rest:
                _say(rest, say_rate)
                return
            if played:
                return
        log.warning("XTTS недоступен — фолбэк на say")
        _say(text, say_rate)
        return

    # 3) say / auto — системный голос (мгновенно, офлайн)
    _say(text, say_rate)


# Каждое воспроизведение отменяет уже открытые сеансы распознавания.
_audio_lock = threading.Lock()
_playback_lock = threading.Lock()
_pending = 0
_interrupted = threading.Event()


def is_speaking():
    with _audio_lock:
        return _pending > 0


def capture_session():
    with _audio_lock:
        return None if _pending else _interrupted


def _finish_playback():
    global _pending, _interrupted
    with _audio_lock:
        _pending -= 1
        if not _pending:
            _interrupted = threading.Event()


def _play_response(text):
    try:
        with _playback_lock:
            _speak_worker(text)
            with _audio_lock:
                last = _pending == 1
            if last:
                time.sleep(0.5)  # защита от эха только после последней фразы
    finally:
        _finish_playback()


def speak(text, block=False):
    """Озвучивает текст выбранным движком (не блокирует главный поток)."""
    if not text:
        return False
    global _pending
    thread = threading.Thread(target=_play_response, args=(text,), daemon=True)
    with _audio_lock:
        _pending += 1
        _interrupted.set()
    try:
        thread.start()
    except Exception:
        _finish_playback()
        raise
    if block:
        thread.join()
    return True


def preload():
    """Предзагрузка для медленного XTTS + прогрев первого синтеза."""
    settings = _load_settings()
    if settings.get("tts_engine") == "piper":
        def warm_piper():
            with tempfile.NamedTemporaryFile(suffix=".wav") as tmp:
                _piper_wav("Привет.", tmp.name, settings)
        threading.Thread(target=warm_piper, daemon=True).start()
        return True
    if (settings.get("tts_engine") or "say").lower() == "xtts":
        def warm():
            eng = _get_engine()
            if eng is None:
                return
            fd, path = tempfile.mkstemp(suffix=".wav")
            os.close(fd)
            try:
                eng.synthesize("Привет.", path,
                               settings.get("tts_reference_voice") or DEFAULT_VOICE,
                               settings.get("tts_language") or "ru")
            finally:
                try:
                    os.remove(path)
                except OSError:
                    pass
            log.info("XTTS: прогрев завершён")
        threading.Thread(target=warm, daemon=True).start()
        return True
    return False
