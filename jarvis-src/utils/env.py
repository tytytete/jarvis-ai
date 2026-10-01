import os


def load_env(path=None):
    """Минимальный загрузчик .env (без сторонних зависимостей)."""
    if path is None:
        # <корень проекта>/config/.env (utils/ лежит в jarvis-src/)
        path = os.path.join(
            os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
            "config", ".env",
        )
    if not os.path.exists(path):
        return
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            # Файл .env имеет приоритет над переменными окружения шелла,
            # чтобы приложение всегда брало конфиг из файлов проекта.
            os.environ[key.strip()] = value.strip().strip('"').strip("'")
