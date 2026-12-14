#!/usr/bin/env bash
# Собирает Jarvis.app (macOS) в корне проекта.
#
# Бандл содержит компилированный лаунчер (scripts/launcher.c), который:
#  - находит корень проекта по собственному расположению (realpath);
#  - при готовом .venv запускает сервер напрямую (приложение остаётся родителем сервера);
#  - при первом запуске открывает bootstrap в Terminal (установка зависимостей).
#
# Повторно запускай после переноса папки проекта или обновления launcher.c.
set -e
cd "$(dirname "$0")/../.."          # корень проекта
PROJECT_DIR="$(pwd)"
APP="Jarvis.app"


mkdir -p "$APP/Contents/MacOS"

cat > "$APP/Contents/Info.plist" <<'EOF'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleName</key>
    <string>Джарвис</string>
    <key>CFBundleDisplayName</key>
    <string>Джарвис</string>
    <key>CFBundleIdentifier</key>
    <string>local.jarvis.ai</string>
    <key>NSMicrophoneUsageDescription</key>
    <string>Джарвис использует микрофон для голосовых команд.</string>
    <key>CFBundleVersion</key>
    <string>1.0</string>
    <key>CFBundleExecutable</key>
    <string>Jarvis</string>
    <key>CFBundlePackageType</key>
    <string>APPL</string>
</dict>
</plist>
EOF

# Универсальный бинарник (arm64 + x86_64); если кросс-компиляция недоступна — только хост
if clang -arch arm64 -arch x86_64 -framework CoreGraphics -O2 -o "$APP/Contents/MacOS/Jarvis" jarvis-src/scripts/launcher.c 2>/dev/null; then
    echo "Собран universal-бинарник (arm64 + x86_64)"
else
    clang -framework CoreGraphics -O2 -o "$APP/Contents/MacOS/Jarvis" jarvis-src/scripts/launcher.c
    echo "Собран бинарник под архитектуру этой машины"
fi

# Ad-hoc подпись: без неё TCC не даёт доступ к ~/Documents/Desktop/Downloads
codesign --force -s - --identifier local.jarvis.ai "$APP"

if [ "${1:-}" = "--local" ]; then exit 0; fi

# LaunchServices должен узнать о бандле
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Versions/A/Frameworks/LaunchServices.framework/Versions/A/Support/lsregister
"$LSREGISTER" -f "$APP" 2>/dev/null || true

# Алиас в /Applications (не копия: лаунчер ищет проект рядом с собой через realpath)
if [ -d /Applications ] && [ -w /Applications ]; then
    rm -rf /Applications/Jarvis.app
    /usr/bin/osascript -e \
        "tell application \"Finder\" to make new alias file at POSIX file \"/Applications\" to POSIX file \"$PROJECT_DIR/$APP\"" \
        >/dev/null 2>&1 || true
    # Finder кладёт алиас как "Jarvis"/"Jarvis alias" — переименуем в Jarvis.app
    for f in "/Applications/$APP alias" "/Applications/Jarvis alias" "/Applications/Jarvis"; do
        [ -e "$f" ] && mv "$f" "/Applications/$APP" && break
    done
fi

echo "Готово: $PROJECT_DIR/$APP"
echo "Открывай из папки проекта, /Applications (алиас) или перетащи в Dock."
