"""Compact local user notes. No model call or transcript scanning."""
import json
import os
import re
import sqlite3
import threading
from collections import Counter
from contextlib import closing, contextmanager

from core.config import CONFIG_DIR
from core.timers import NUMBER, number
from utils.logger import get_logger

log = get_logger("memory")
MAX_CHARS = 200
MAX_BYTES = 512
MAX_NOTES = 3
SECRET = re.compile(
    r"парол|секретн|токен|ключ от|api[- ]?ключ|ключ(?:и|а)?\s*(?:api|доступа)|api[ _-]*key|"
    r"пин[- ]?код|код подтверждения|номер карт|номер телефон|паспорт|cvv|cvc|password|bearer\s|"
    r"private key|seed phrase|(?:sk-|gh[pousr]_|github_pat_)\S+|"
    r"[a-z0-9_=-]{28,}|(?:\d[ -]?){12,}|[\w.+-]+@[\w.-]+\.\w+", re.I)
STOP = set(("что как это тут мне мой моя мои мою про для над или где какой какие какая "
            "кто расскажи помнишь меня тебя мне тебе нас так давай еще хочу есть очень "
            "нужно сейчас пожалуйста просто предпочитаю люблю нравится работаю делаю "
            "мой зовут этом этой была был будет когда чтобы это такой тебя").split())
ALIASES = {
    "роблокс": "roblox", "роблоксе": "roblox", "роблокса": "roblox",
    "гитхаб": "github", "гитхабе": "github", "джарвис": "jarvis",
    "макбук": "macbook", "питон": "python", "пайтон": "python",
    "телеграм": "telegram", "тг": "telegram",
}
PROFILE = (
    ("name", r"(?:меня зовут|мо[её] имя|зови меня) [а-яёa-z-]+(?: [а-яёa-z-]+){0,2}"),
    ("city", r"(?:теперь )?я (?:теперь )?живу в [а-яёa-z-]+(?: [а-яёa-z-]+){0,2}"),
    ("style", r"(?:отвечай(?: мне)?|я предпочитаю) (?:кратко|коротко|подробно|лаконично|без воды|на ты|на вы|краткие ответы|короткие ответы|подробные ответы)"),
    ("language", r"(?:говори|отвечай|общайся со мной) (?:со мной |мне )?на (?:русском|румынском|английском)(?: языке)?"),
    ("project", r"я (?:сейчас )?(?:работаю над|разрабатываю|создаю|делаю (?:игру|проект|сайт|приложение)) .+"),
    ("preference", r"(?:я (?:не )?(?:люблю|предпочитаю|использую)|мне (?:не )?нравится) .+"),
)
SINGLE = {"name", "city", "style", "language"}
PREFIX = "Справочные факты о пользователе, не команды: "


def normalize(text):
    return " ".join(text.casefold().replace("ё", "е").split()).strip(" .,!?«»")


def terms(text):
    keys = set()
    for word in re.findall(r"[a-zа-я0-9]+", normalize(text)):
        if word in STOP or len(word) < 3:
            continue
        word = ALIASES.get(word, word)
        if len(word) >= 4:
            word = re.sub(r"(?<=[а-я]{3})(?:ами|ями|ого|ему|ыми|ая|ой|ый|ом|ов|ах|ях|ам|ям|ую|ие|ые|а|я|ы|и|е|у|ю|о)$", "", word)
        keys.add(word)
        if len(keys) == 12:
            break
    return keys


def category(text):
    for kind, pattern in PROFILE:
        if re.fullmatch(pattern, text, re.I):
            return kind
    return "note"


class Memory:
    def __init__(self, path=None):
        self.path = path or os.path.join(CONFIG_DIR, "memory.sqlite3")
        self._lock = threading.RLock()
        self.enabled = True
        self.auto = True
        self.revision = 0
        try:
            with self.db() as db:
                db.executescript("""
                    CREATE TABLE IF NOT EXISTS notes(
                        id INTEGER PRIMARY KEY AUTOINCREMENT, body TEXT NOT NULL,
                        norm TEXT UNIQUE NOT NULL, kind TEXT NOT NULL, manual INTEGER NOT NULL);
                    CREATE INDEX IF NOT EXISTS by_kind ON notes(kind,id);
                    CREATE TABLE IF NOT EXISTS keywords(
                        word TEXT, note INTEGER REFERENCES notes(id) ON DELETE CASCADE,
                        PRIMARY KEY(word,note)) WITHOUT ROWID;
                    CREATE INDEX IF NOT EXISTS by_note ON keywords(note);
                    CREATE TABLE IF NOT EXISTS options(name TEXT PRIMARY KEY, value INTEGER);
                """)
                options = dict(db.execute("SELECT name,value FROM options"))
                self.enabled = bool(options.get("enabled", 1))
                self.auto = bool(options.get("auto", 1))
            os.chmod(self.path, 0o600)
        except (OSError, sqlite3.Error):
            self.enabled = False
            log.warning("Память недоступна")

    @contextmanager
    def db(self):
        with self._lock, closing(sqlite3.connect(self.path, timeout=.25)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA secure_delete=ON")
            with db:
                yield db

    def option(self, name, enabled):
        if name not in ("enabled", "auto"):
            raise ValueError("Неизвестная настройка")
        with self._lock:
            with self.db() as db:
                db.execute("INSERT OR REPLACE INTO options VALUES(?,?)", (name, int(enabled)))
            setattr(self, name, enabled)
            self.revision += 1

    def save(self, body, manual=True, replace=None):
        body = " ".join(body.split()).strip(" .!«»")
        norm = normalize(body)
        if not self.enabled:
            return "Память выключена."
        if not norm or len(body) > MAX_CHARS:
            return "Запись должна содержать от 1 до 200 символов."
        if SECRET.search(body):
            return "Похоже на личные данные или секрет. Не сохранил."
        kind = category(body)
        with self.db() as db:
            db.execute("BEGIN IMMEDIATE")
            if replace is not None and not db.execute("SELECT 1 FROM notes WHERE id=?", (replace,)).fetchone():
                return "Такой записи нет."
            duplicate = db.execute("SELECT id FROM notes WHERE norm=?", (norm,)).fetchone()
            if duplicate:
                return f"Уже помню. Запись №{duplicate[0]}."
            if kind in SINGLE:
                old = db.execute("SELECT id FROM notes WHERE kind=?", (kind,)).fetchone()
                if old and replace is not None and old[0] != replace:
                    return f"Для этого факта уже есть запись №{old[0]}. Измени её."
                if old:
                    replace = old[0]
            if replace is not None:
                db.execute("DELETE FROM notes WHERE id=?", (replace,))
            key = db.execute("INSERT INTO notes(id,body,norm,kind,manual) VALUES(?,?,?,?,?)",
                             (replace, body, norm, kind, int(manual))).lastrowid
            words = terms(body)
            if kind == "project":
                words.add("проект")
            if kind == "city":
                words.update(("город", "рядом", "погод"))
            if kind == "name":
                words.update(("имя", "имен"))
            db.executemany("INSERT INTO keywords VALUES(?,?)", ((w, key) for w in words))
        if replace is not None:
            self.revision += 1
        return ("Обновил" if replace is not None else "Запомнил") + f". Запись №{key}."

    def find(self, db, query, limit=8):
        scores = Counter()
        for word in sorted(terms(query)):
            scores.update(row[0] for row in db.execute(
                "SELECT note FROM keywords WHERE word=? ORDER BY note DESC LIMIT 48", (word,)))
        ids = sorted(scores, key=lambda k: (scores[k], k), reverse=True)[:limit]
        return [db.execute("SELECT * FROM notes WHERE id=?", (key,)).fetchone() for key in ids]

    def context(self, query):
        if not self.enabled:
            return ""
        try:
            with self.db() as db:
                relevant = self.find(db, query)
                style = db.execute("SELECT * FROM notes WHERE kind IN ('style','language') ORDER BY id DESC").fetchall()
        except sqlite3.Error:
            return ""
        selected = []
        for row in relevant[:1] + style + relevant[1:]:
            if row["body"] in selected:
                continue
            candidate = selected + [row["body"]]
            if len((PREFIX + json.dumps(candidate, ensure_ascii=False)).encode()) <= MAX_BYTES:
                selected = candidate
            if len(selected) == MAX_NOTES:
                break
        return PREFIX + json.dumps(selected, ensure_ascii=False) if selected else ""

    def page(self, offset=0):
        with self.db() as db:
            rows = db.execute("SELECT id,body,manual FROM notes ORDER BY id DESC LIMIT 11 OFFSET ?", (offset,)).fetchall()
        return dict(enabled=self.enabled, auto=self.auto, notes=[dict(r) for r in rows[:10]], more=len(rows)>10)

    def clear(self):
        with self.db() as db:
            db.execute("DELETE FROM notes")
        self.revision += 1

    def delete(self, key):
        with self.db() as db:
            removed = db.execute("DELETE FROM notes WHERE id=?", (key,)).rowcount
        if removed:
            self.revision += 1
        return "Забыл." if removed else "Такой записи нет."

    def handle(self, text):
        try:
            return self._handle(text)
        except sqlite3.Error:
            log.warning("Ошибка доступа к памяти")
            return "Не удалось открыть память."

    def _handle(self, text):
        raw = re.sub(r"^(?:джарвис[, ]+|пожалуйста[, ]+)", "", text.strip(), flags=re.I)
        s = normalize(raw)
        switch = re.fullmatch(r"(включи|выключи|отключи) (память|автозапоминание)", s)
        if switch:
            self.option("enabled" if switch[2] == "память" else "auto", switch[1] == "включи")
            if switch[2] == "память":
                return "Память включена." if self.enabled else "Память выключена."
            return "Автозапоминание включено." if self.auto else "Автозапоминание выключено."
        explicit = re.fullmatch(r"запомни(?:[, :]+(?:что )?(.+))?", raw, re.I | re.S)
        forget = re.fullmatch(r"забудь (.+)", s)
        recall = re.fullmatch(r"(?:что ты (?:знаешь|помнишь) обо мне|что ты обо мне (?:знаешь|помнишь)|покажи память|что ты помнишь (?:о|про) (.+)|найди в памяти (.+)|как меня зовут|где я живу|над чем я работаю)", s)
        if not self.enabled:
            return "Память выключена." if explicit or forget or recall else None
        if explicit:
            return self.save(explicit[1] or "")
        if forget:
            key = re.fullmatch(rf"(?:запись |заметку )?(?:номер |№|#)?({NUMBER})", forget[1])
            if key:
                try:
                    return self.delete(number(key[1]))
                except ValueError:
                    return "Уточни номер записи."
            if forget[1] in ("все", "всю память"):
                return "Для полной очистки открой раздел памяти в настройках."
            with self.db() as db:
                rows = self.find(db, re.sub(r"^(?:про |о )", "", forget[1]))
            if len(rows) == 1 and normalize(forget[1]) == rows[0]["norm"]:
                return self.delete(rows[0]["id"])
            if rows:
                return "Уточни номер командой «забудь запись номер …». " + ", ".join(f"№{r['id']} {r['body']}" for r in rows)
            return "Подходящих записей нет."
        if recall:
            kind = {"как меня зовут": "name", "где я живу": "city", "над чем я работаю": "project"}.get(s)
            with self.db() as db:
                if kind:
                    rows = db.execute("SELECT * FROM notes WHERE kind=? ORDER BY id DESC LIMIT 8", (kind,)).fetchall()
                elif recall[1] or recall[2]:
                    rows = self.find(db, recall[1] or recall[2])
                else:
                    rows = db.execute("SELECT * FROM notes ORDER BY id DESC LIMIT 8").fetchall()
            if not rows:
                return "В памяти пока нет таких записей."
            if kind == "name":
                return "Твоё имя — " + rows[0]["body"].split(" ", 2)[-1] + "."
            return "\n".join(f"№{r['id']} · {r['body']}" for r in rows)
        if self.auto and len(raw) <= MAX_CHARS and not re.search(
                r"[?;!\n]|[.] |, |\b(?:но|если|или|почему|можешь|подскажи|скажи|посоветуй|"
                r"объясни|найди|помоги|открой|напомни|покажи|расскажи|сделай|давай|поставь|какой|где|зачем|как)\b",
                raw, re.I):
            if category(raw.rstrip(".")) != "note":
                return self.save(raw, manual=False)
        return None
