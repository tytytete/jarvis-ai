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
//   2. Jarvis остаётся родителем сервера и запрашивает доступ к экрану.
//   3. Первый запуск устанавливает зависимости через Terminal.
//
// Сборка: scripts/make_mac_app.sh (clang, universal arm64+x86_64).

#include <CoreGraphics/CoreGraphics.h>
#include <sys/socket.h>
#include <sys/wait.h>
#include <signal.h>
#include <errno.h>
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

static volatile sig_atomic_t server_pid;

static void stop_server(int sig) {
    if (server_pid > 0) kill(server_pid, sig);
}

// Один байт на запрос. Сервер не передаёт лаунчеру команды или пути.
static int run_server(const char *py) {
    int pair[2];
    if (socketpair(AF_UNIX, SOCK_STREAM, 0, pair) < 0)
        alert_and_exit("Не удалось создать канал связи.");
    pid_t pid = fork();
    if (pid < 0) alert_and_exit("Не удалось запустить сервер.");
    if (pid == 0) {
        close(pair[0]);
        char fd[32];
        snprintf(fd, sizeof fd, "%d", pair[1]);
        setenv("JARVIS_SCREEN_FD", fd, 1);
        execl(py, py, "main.py", "--ui", (char *)NULL);
        _exit(127);
    }
    close(pair[1]);
    server_pid = pid;
    signal(SIGTERM, stop_server);
    signal(SIGINT, stop_server);
    signal(SIGPIPE, SIG_IGN);
    char request;
    while (1) {
        ssize_t count = read(pair[0], &request, 1);
        if (count < 0 && errno == EINTR) continue;
        if (count != 1) break;
        char result = '0';
        if (__builtin_available(macOS 10.15, *)) {
            if (CGPreflightScreenCaptureAccess() ||
                (request == 'R' && CGRequestScreenCaptureAccess()))
                result = '1';
        } else {
            result = '1';
        }
        if (write(pair[0], &result, 1) != 1) break;
    }
    close(pair[0]);
    int status;
    while (waitpid(pid, &status, 0) < 0)
        if (errno != EINTR) return 1;
    server_pid = 0;
    if (WIFEXITED(status) && WEXITSTATUS(status) == 127)
        alert_and_exit("Не удалось запустить Python из .venv.");
    return WIFEXITED(status) ? WEXITSTATUS(status) : 1;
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
        if (chdir(src) != 0) alert_and_exit("Не удалось открыть папку проекта.");
        return run_server(py);
    }

    if (access(script, X_OK) != 0)
        alert_and_exit("Не найден jarvis-src/scripts/bootstrap.sh.");

    // Первый запуск: установка зависимостей в видимом окне Terminal
    execl("/usr/bin/open", "open", "-a", "Terminal", script, (char *)NULL);
    alert_and_exit("Не удалось открыть Terminal для установки.");
    return 1;
}
