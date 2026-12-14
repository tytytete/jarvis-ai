#!/usr/bin/env bash
# Первый запуск Джарвиса: проверка/установка всех зависимостей, затем запуск UI.
# Запускается автоматически из Jarvis.app, если jarvis-src/.venv ещё не создан.
set -u
SRC="$(cd "$(dirname "$0")/.." && pwd)"
cd "$SRC" || exit 1

echo "=== Джарвис: первый запуск, установка зависимостей ==="
echo

# --- 0. Конфиг: создать config/.env из примера, если нет ----------------------
if [ ! -f ../config/.env ] && [ -f ../config/.env.example ]; then
    cp ../config/.env.example ../config/.env
    echo "Создан config/.env из примера — API-ключ впиши в приложении (Настройки)."
fi

# --- 1. Python 3.10+ -----------------------------------------------------------
find_python() {
    for c in python3.13 python3.12 python3.11 python3.10 python3 \
             /opt/homebrew/bin/python3.13 /opt/homebrew/bin/python3.12 \
             /opt/homebrew/bin/python3.11 /opt/homebrew/bin/python3.10 \
             /usr/local/bin/python3.13 /usr/local/bin/python3.12 \
             /usr/local/bin/python3.11 /usr/local/bin/python3.10; do
        command -v "$c" >/dev/null 2>&1 || continue
        if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            command -v "$c"
            return 0
        fi
    done
    return 1
}

PYTHON="$(find_python)" || {
    echo "ОШИБКА: нужен Python 3.10+. Установи с https://www.python.org/downloads/"
    echo "или через Homebrew: brew install python@3.11"
    read -r -p "Нажми Enter, чтобы закрыть..."
    exit 1
}
echo "Python: $PYTHON ($("$PYTHON" --version 2>&1))"

# --- 2. venv -------------------------------------------------------------------
if [ ! -x .venv/bin/python ]; then
    echo "Создаю виртуальное окружение .venv ..."
    "$PYTHON" -m venv .venv || {
        echo "ОШИБКА: не удалось создать venv."
        read -r -p "Нажми Enter, чтобы закрыть..."
        exit 1
    }
fi

# --- 3. Python-зависимости -------------------------------------------------------
echo "Устанавливаю зависимости (requirements.txt) ..."
./.venv/bin/pip install --quiet --upgrade pip
./.venv/bin/pip install --quiet -r requirements.txt || {
    echo "ОШИБКА: pip install завершился с ошибкой (нужен интернет)."
    read -r -p "Нажми Enter, чтобы закрыть..."
    exit 1
}

# Локальная озвучка необязательна, при сбое остаётся системный голос.
./.venv/bin/python -m pip install --quiet 'piper-tts>=1.9,<2' &&
    ./.venv/bin/python -m piper_tts.download_voices --download-dir .cache/piper ru_RU-dmitri-medium ru_RU-denis-medium ||
    echo "Piper недоступен, останется системная озвучка."

# --- 4. Модель Vosk для голосового ввода (опционально, не критично) --------------
VOSK_DIR=".cache/vosk-model-small-ru-0.22"
if [ ! -d "$VOSK_DIR" ]; then
    echo "Скачиваю модель распознавания речи Vosk (~45 МБ) ..."
    mkdir -p .cache
    if curl -L --fail -o /tmp/vsm.zip \
            https://alphacephei.com/vosk/models/vosk-model-small-ru-0.22.zip; then
        unzip -o -q /tmp/vsm.zip -d .cache && rm -f /tmp/vsm.zip
    else
        echo "Не удалось скачать модель Vosk — голосовой ввод пока недоступен."
        echo "(не критично: текстовый ввод в UI работает)"
    fi
fi

echo
echo "=== Установка завершена, запускаю Джарвис ==="
if [ -x ../Jarvis.app/Contents/MacOS/Jarvis ]; then
    exec /usr/bin/open ../Jarvis.app
fi
exec ./.venv/bin/python main.py --ui
