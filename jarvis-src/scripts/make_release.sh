#!/usr/bin/env bash
# Собирает релизный архив Джарвиса: ВСЁ для запуска, БЕЗ секретов.
#
#   scripts/make_release.sh            → dist/jarvis-<версия>-macos.zip
#
# В архив НЕ попадают: config/.env, github_token.txt, api токен.txt,
# voice.mp3 (личный голос), .venv, .cache, логи, кэши.
# Приложение Jarvis.app собирается заново (universal-бинарник).
set -e
cd "$(dirname "$0")/../.."          # корень проекта
PROJECT_DIR="$(pwd)"
VERSION="$(tr -d '[:space:]' < jarvis-src/VERSION)"
DIST="$PROJECT_DIR/dist"
ZIP="$DIST/jarvis-$VERSION-macos.zip"

echo "=== Сборка релиза $VERSION ==="

# 1) свежий Jarvis.app
bash jarvis-src/scripts/make_mac_app.sh >/dev/null

# 2) стейджинг
STAGE="$(mktemp -d)"
TARGET="$STAGE/jarvis-$VERSION"
mkdir -p "$TARGET"

rsync -a \
    --exclude='.git' \
    --exclude='.venv' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='.cache' \
    --exclude='*.log' \
    --exclude='.DS_Store' \
    --exclude='dist' \
    --exclude='config/memory.sqlite3*' \
    --exclude='config/timers.sqlite3*' \
    --exclude='config/.env' \
    --exclude='github_token.txt' \
    --exclude='api токен.txt' \
    --exclude='voice.mp3' \
    --exclude='*.wav' \
    --exclude='*.mp3' \
    --exclude='Jarvis.app alias' \
    "$PROJECT_DIR/" "$TARGET/"

# 3) README наверх архива
cp jarvis-src/scripts/release_README.md "$TARGET/README.md"

# 4) контрольная проверка: секретов в архиве быть не должно
if [ -f "$TARGET/config/.env" ]; then
    echo "ОШИБКА: config/.env попал в архив!" >&2
    rm -rf "$STAGE"
    exit 1
fi
for f in "github_token.txt" "api токен.txt" "voice.mp3"; do
    if [ -e "$TARGET/$f" ]; then
        echo "ОШИБКА: $f попал в архив!" >&2
        rm -rf "$STAGE"
        exit 1
    fi
done

# 5) zip (ditto сохраняет права/macOS-метаданные лучше zip)
mkdir -p "$DIST"
rm -f "$ZIP"
ditto -c -k --sequesterRsrc --keepParent "$TARGET" "$ZIP"
rm -rf "$STAGE"

echo "Готово: $ZIP"
echo "Размер:  $(du -h "$ZIP" | awk '{print $1}')"
echo "Проверка содержимого (топ-уровень):"
unzip -l "$ZIP" | awk '{print $4}' | grep -E "^jarvis-${VERSION}/[^/]+/?$" | sort -u | head -20