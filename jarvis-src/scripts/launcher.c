// Лаунчер Jarvis.app (macOS).
//
// Бинарник (а не shell-скрипт) нужен из-за TCC: скриптовый бандл не получает
// доступ к ~/Documents|Desktop|Downloads, а подписанный бинарный — получает.
//
// Логика:
//   1. Корень проекта вычисляется из расположения самого бандла (realpath),
//      поэтому папку проекта можно переносить куда угодно. Важно: сам
//      Jarvis.app должен лежать в корне проекта (алиасы/symlink — ок,
//      realpath их раскрывает).
//   2. Если jarvis-src/.venv готов — exec python main.py --ui: процесс
//      приложения и есть сервер, поэтому выход из приложения (Cmd+Q в Dock)
//      останавливает Джарвиса.
//   3. Если .venv нет (первый запуск) — bootstrap в видимом окне Terminal
//      (pip install и прогресс), который в конце сам запускает сервер.
//
// Сборка: scripts/make_mac_app.sh (clang, universal arm64+x86_64).

#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <limits.h>
#include <mach-o/dyld.h>

static void alert_and_exit(const char *msg) {
    char cmd[2048];
    snprintf(cmd, sizeof cmd,
             "/usr/bin/osascript -e 'display dialog \"%s\" buttons {\"OK\"} "
             "default button 1 with icon stop with title \"Джарвис\"'", msg);
    system(cmd);
    exit(1);
}

int main(void) {
    char exe[PATH_MAX];
    uint32_t size = sizeof exe;
    if (_NSGetExecutablePath(exe, &size) != 0)
        alert_and_exit("Не удалось определить путь приложения.");

    char resolved[PATH_MAX];
    if (!realpath(exe, resolved))
        alert_and_exit("Не удалось разрешить путь приложения.");

    // resolved = <корень>/Jarvis.app/Contents/MacOS/Jarvis → отрезаем 4 компонента
    char *root = resolved;
    for (int i = 0; i < 4; i++) {
        char *slash = strrchr(root, '/');
        if (!slash || slash == root)
            alert_and_exit("Jarvis.app должен лежать в корне папки проекта.");
        *slash = '\0';
    }

    char src[PATH_MAX], py[PATH_MAX], script[PATH_MAX];
    snprintf(src, sizeof src, "%s/jarvis-src", root);
    snprintf(py, sizeof py, "%s/.venv/bin/python", src);
    snprintf(script, sizeof script, "%s/scripts/bootstrap.sh", src);

    if (access(py, X_OK) == 0) {
        // Обычный запуск: приложение = сервер
        chdir(src);
        execl(py, py, "main.py", "--ui", (char *)NULL);
        alert_and_exit("Не удалось запустить Python из .venv.");
    }

    if (access(script, X_OK) != 0)
        alert_and_exit("Не найден jarvis-src/scripts/bootstrap.sh.");

    // Первый запуск: установка зависимостей в видимом окне Terminal
    char as[PATH_MAX + 256];
    snprintf(as, sizeof as,
             "tell application \"Terminal\" to do script '%s'", script);
    execl("/usr/bin/osascript", "osascript", "-e", as, (char *)NULL);
    alert_and_exit("Не удалось открыть Terminal для установки.");
    return 1;
}
