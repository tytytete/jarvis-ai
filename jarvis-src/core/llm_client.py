import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

from core.config import load_settings
from utils.logger import get_logger

log = get_logger("llm")

_CYRILLIC = re.compile(r"[Ѐ-ӿа-яёА-ЯЁ]")
_EN_WORDS = re.compile(r"[A-Za-z']+")

RECOVERY_INTERVAL = 300  # 5 минут

# Модели, которые умеют «видеть» (image input). Список настраивается в
# config/settings.json → "vision_models"; можно менять из UI без перезапуска.
DEFAULT_VISION_MODELS = [
    "am/free",
    "ag/gemini-3.1-flash-lite-preview",
    "cx/gpt-6-luna",
]
DEFAULT_MODEL = "ds/deepseek-v4-flash"


def _screen_question(text):
    """Только явное обращение к текущему экрану, включая вопрос после команды."""
    return bool(re.fullmatch(
        r"(?:джарвис[, ]+)?(?:пожалуйста[, ]+)?"
        r"(?:что (?:ты )?(?:видишь |сейчас )?на (?:моём |моем )?экране|"
        r"посмотри на (?:мой )?экран(?:[ ,:—.?!-]+.+)?)"
        r"[?.!]*", text.strip(), re.I))


def _has_image(payload):
    return any(isinstance(part, dict) and part.get("type") == "input_image"
               for msg in payload.get("input", []) if isinstance(msg, dict)
               for part in (msg.get("content") if isinstance(msg.get("content"), list) else []))


def _looks_like_junk(text):
    if not text or not text.strip():
        return False
    if _CYRILLIC.search(text):
        return False
    return len(_EN_WORDS.findall(text)) >= 4


class LLMClient:
    """Slow-Path: модели через anymodel.org.

    - Переключение вправо при первой же ошибке или мусорном ответе.
    - Фоновый таймер: каждые 5 минут пингует самую сильную модель (индекс 0)
      и возвращается на неё, если она снова доступна.
    - Поддерживает Tool Calling.
    """

    def __init__(self, base_url=None, api_key=None, model=None, timeout=None):
        self.base_url = (
            base_url or os.getenv("ANYMODEL_BASE_URL", "https://anymodel.org/v1")
        ).rstrip("/")
        self.api_key = api_key or os.getenv("ANYMODEL_API_KEY", "")
        self.timeout = int(timeout or os.getenv("LLM_TIMEOUT", "45"))

        self.vision_timeout = max(self.timeout, 105)
        self.models = self._parse_models(
            model or os.getenv("ANYMODEL_MODEL", DEFAULT_MODEL),
            os.getenv("ANYMODEL_FALLBACK", "ds/deepseek-v4-pro,am/free"),
        )
        self.vision_models = self._load_vision_models()

        self._model_idx = 0
        self._lock = threading.Lock()
        self._recovery_scheduled = False
        self._last_error = None
        self._last_status = None

    @staticmethod
    def _parse_models(primary, fallbacks_str):
        """Любые имена моделей из конфига (без whitelist)."""
        models = []
        for m in [x.strip() for x in primary.split(",") if x.strip()]:
            if m not in models:
                models.append(m)
        if fallbacks_str:
            for m in [x.strip() for x in fallbacks_str.split(",") if x.strip()]:
                if m not in models:
                    models.append(m)
        return models or [DEFAULT_MODEL]

    @staticmethod
    def _load_vision_models():
        configured = load_settings().get("vision_models")
        if isinstance(configured, list):
            return [str(m).strip() for m in configured if str(m).strip()]
        return list(DEFAULT_VISION_MODELS)

    def is_vision_model(self, model=None):
        model = model or self._current_model()
        return model in self.vision_models

    @staticmethod
    def _read_stream(response, on_delta):
        # Финальный объект сохраняет вызовы инструментов и их аргументы.
        parts = []
        calls = []
        for line in response:
            if not line.startswith(b"data:"):
                continue
            raw = line[5:].strip()
            if raw == b"[DONE]":
                break
            if not raw:
                continue
            event = json.loads(raw)
            kind = event.get("type")
            if kind == "response.output_text.delta":
                part = event.get("delta", "")
                parts.append(part)
                if not calls:
                    on_delta(part)
            elif kind == "response.output_item.done":
                item = event.get("item") or {}
                if item.get("type") == "function_call":
                    calls.append(item)
            elif kind == "response.completed":
                result = event.get("response") or {}
                if result.get("output"):
                    return result
                break
            elif kind in ("error", "response.failed", "response.incomplete"):
                raise ValueError("Модель не завершила ответ")
        else:
            raise ValueError("Соединение прервано во время ответа")
        return {"output": calls, "text": "".join(parts)}

    def _post(self, payload, on_delta=None):
        """Один запрос к API. Никаких ретраев — переключение модели в ask()."""
        url = self.base_url + "/responses"
        if on_delta:
            payload = dict(payload, stream=True)
        image = _has_image(payload)
        timeout = self.vision_timeout if image else self.timeout
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        started = time.monotonic()
        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
            ),
        }
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                self._last_status = resp.status
                self._last_error = None
                if on_delta and "text/event-stream" in resp.headers.get("Content-Type", ""):
                    return self._read_stream(resp, on_delta)
                return json.loads(resp.read().decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if on_delta and e.code in (400, 422) and b"stream" in e.read(4096).lower():
                payload.pop("stream", None)
                return self._post(payload)
            self._last_status = e.code
            self._last_error = self._friendly_error(e.code)
        except TimeoutError:
            self._last_status = None
            self._last_error = f"Тайм-аут {'анализа снимка' if image else 'ответа модели'} ({timeout} с). Повтори запрос."
        except urllib.error.URLError as e:
            self._last_status = None
            self._last_error = f"сеть: {e.reason}"
        except (OSError, json.JSONDecodeError, ValueError) as e:
            self._last_status = None
            self._last_error = f"{type(e).__name__}: {e}"
        finally:
            log.info("API model=%s image=%s bytes=%d time=%.2fs status=%s",
                     payload["model"], image, len(data), time.monotonic()-started, self._last_status)
        return None

    def _switch_right(self, source):
        """Переключается на следующую модель вправо. Возвращает имя новой модели или None."""
        with self._lock:
            if self._model_idx < len(self.models) - 1:
                self._model_idx += 1
                new_model = self.models[self._model_idx]
                log.info("переключаюсь с %s на %s", source, new_model)
                return new_model
        return None

    def _current_model(self):
        with self._lock:
            return self.models[self._model_idx]

    def _switch_back(self):
        with self._lock:
            if self._model_idx > 0:
                self._model_idx = 0
                log.info("возвращаюсь на %s", self.models[0])

    # --- recovery timer ---------------------------------------------------------

    def _schedule_recovery(self):
        with self._lock:
            if self._recovery_scheduled:
                return
            self._recovery_scheduled = True
        threading.Thread(target=self._recovery_loop, daemon=True).start()
        log.info("запущен recovery-таймер (%ds)", RECOVERY_INTERVAL)

    def _recovery_loop(self):
        while True:
            time.sleep(RECOVERY_INTERVAL)
            with self._lock:
                if self._model_idx == 0:  # уже на primary
                    self._recovery_scheduled = False
                    return
            if self._try_recover():
                return

    def _try_recover(self):
        """Пингует модель [0] минимальным запросом (1 output-токен)."""
        primary = self.models[0]
        payload = {
            "model": primary,
            "input": "ok",
            "max_output_tokens": 1,
        }
        data = self._post(payload)
        if data is None:
            return False
        answer = self._parse(data)
        if answer and not _looks_like_junk(answer):
            self._switch_back()
            return True
        return False

    # --- основной метод --------------------------------------------------------

    def ask(self, question, system_prompt=None, history=None, tools=None,
            tool_executor=None, max_tool_rounds=5, on_delta=None):
        """Возвращает dict: {ok, answer, error, attempts, status}."""
        if not self.api_key:
            return self._result(False, "", "API-ключ не задан (ANYMODEL_API_KEY в .env).", 0, None)

        content = question
        # Только прямые просьбы посмотреть экран, без совпадений внутри других фраз.
        if (tool_executor and tools and self.is_vision_model() and
                any(t.get("name") == "look_at_screen" for t in tools) and
                _screen_question(question)):
            shot = tool_executor("look_at_screen", {"question": question}, vision=True)
            if isinstance(shot, dict) and shot.get("__image__"):
                content = [{"type": "input_text", "text": question},
                           {"type": "input_image", "image_url": shot["__image__"]}]
                # Сохраняем инструменты для составных поручений, но не снимаем экран повторно.
                if re.search(r"\b(?:открой|нажми|запусти|закрой|найди|сделай|выполни|введи)\b", question, re.I):
                    tools = [tool for tool in tools if tool.get("name") != "look_at_screen"]
                else:
                    tools = None
                system_prompt = (system_prompt or "") + " Текущий снимок уже приложен. Ответь по нему."
        messages = list(history or []) + [{"role": "user", "content": content}]

        total_attempts = 0

        for _round in range(max_tool_rounds + 1):
            current_model = self._current_model()
            payload = {"model": current_model, "input": messages}
            if system_prompt:
                payload["instructions"] = system_prompt
            if tools:
                payload["tools"] = tools

            data = self._post(payload, on_delta) if on_delta else self._post(payload)
            total_attempts += 1

            if data is None:
                log.warning("модель %s ошибка: %s", current_model, self._last_error)
                if self._switch_right(current_model):
                    self._schedule_recovery()
                    continue
                return self._result(False, self._fallback_message(), self._last_error,
                                    total_attempts, self._last_status)

            function_calls = [
                it for it in data.get("output", [])
                if isinstance(it, dict) and it.get("type") == "function_call"
            ]

            if not function_calls:
                answer = self._parse(data)
                if answer and not _looks_like_junk(answer):
                    return self._result(True, answer, None, total_attempts, self._last_status)

                if answer:
                    log.warning("модель %s мусор: %r", current_model, answer[:60])
                else:
                    log.warning("модель %s пустой ответ", current_model)
                if self._switch_right(current_model):
                    self._schedule_recovery()
                    continue
                return self._result(False, self._fallback_message(),
                                    "все модели исчерпаны", total_attempts, 200)

            # tool execution
            vision = self.is_vision_model(current_model)
            for fc in function_calls:
                name = fc.get("name")
                call_id = fc.get("call_id")
                try:
                    args = json.loads(fc.get("arguments") or "{}")
                except (json.JSONDecodeError, TypeError):
                    args = {}
                output = "инструмент недоступен"
                image_url = None
                if tool_executor:
                    try:
                        output = tool_executor(name, args, vision=vision)
                    except TypeError as exc:
                        # Старые исполнители без параметра vision
                        if "vision" not in str(exc):
                            raise
                        output = tool_executor(name, args)
                # Модель со зрением: инструмент вернул изображение — отдаём его
                # модели как image input, чтобы она «посмотрела» сама.
                if isinstance(output, dict) and output.get("__image__"):
                    image_url = output["__image__"]
                    output = output.get("text") or "Скриншот приложен."
                log.info("tool call [%s]: %s(%s)", current_model, name,
                         json.dumps(args, ensure_ascii=False)[:100])
                messages.append({
                    "type": "function_call", "call_id": call_id,
                    "name": name, "arguments": fc.get("arguments"),
                })
                messages.append({
                    "type": "function_call_output", "call_id": call_id,
                    "output": output,
                })
                if image_url:
                    messages.append({
                        "role": "user",
                        "content": [
                            {"type": "input_text",
                             "text": "Вот скриншот экрана (только что сделан)."},
                            {"type": "input_image", "image_url": image_url},
                        ],
                    })

        return self._result(False, self._fallback_message(), "превышено число rounds",
                            total_attempts, 200)

    def _parse(self, data):
        items = data.get("output", []) if isinstance(data, dict) else []
        for item in items:
            if isinstance(item, dict) and item.get("type") == "message":
                for chunk in item.get("content", []):
                    if isinstance(chunk, dict) and chunk.get("type") in ("output_text", "text"):
                        text = chunk.get("text", "")
                        if text.strip():
                            return text.strip()
        if isinstance(data, dict) and "choices" in data:
            try:
                return data["choices"][0]["message"]["content"].strip()
            except (KeyError, IndexError, TypeError, AttributeError):
                pass
        if isinstance(data, dict) and isinstance(data.get("text"), str):
            return data["text"].strip()
        return ""

    @staticmethod
    def _friendly_error(code):
        if code == 403:
            return "Сервис запретил доступ. Проверь права на модель (403)."
        if code == 401:
            return "Неверный API-ключ."
        if code == 429:
            return "Слишком много запросов (429)."
        if code in (500, 502, 503, 504):
            return "Сервер anymodel.org временно недоступен."
        return f"Ошибка HTTP {code}."

    def _fallback_message(self):
        if self._last_status is None and (self._last_error or "").startswith("Тайм-аут"):
            return self._last_error
        if self._last_status in (401, 403, 429):
            return self._friendly_error(self._last_status)
        return "Сервис временно не отвечает. Повтори позже."

    @staticmethod
    def _result(ok, answer, error, attempts, status):
        return {"ok": ok, "answer": answer, "error": error, "attempts": attempts, "status": status}
