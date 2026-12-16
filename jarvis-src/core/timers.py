"""Локальное расписание. Время хранится в секундах Unix, включая сон Mac."""
import datetime as dt
import math
import os
import re
import sqlite3
import subprocess
import sys
import threading
import time
from contextlib import contextmanager

from core.config import CONFIG_DIR
from utils.logger import get_logger

log = get_logger("timers")
NUM = dict(zip("ноль один два три четыре пять шесть семь восемь девять десять одиннадцать двенадцать тринадцать четырнадцать пятнадцать шестнадцать семнадцать восемнадцать девятнадцать".split(), range(20)))
NUM.update(zip("двадцать тридцать сорок пятьдесят шестьдесят семьдесят восемьдесят девяносто".split(), range(20, 100, 10)))
NUM.update(одна=1, одну=1, две=2, сто=100, пару=2)
WORD = "(?:" + "|".join(NUM) + ")"
NUMBER = rf"(?:\d{{1,6}}|{WORD}(?: +{WORD})?)"
UNIT = r"(?:секунд[ауы]?|сек|с|минут[ауы]?|мин|м|час(?:а|ов)?|ч|день|дня|дней)"
PART = re.compile(rf"(?:(?P<n>{NUMBER}|полтора|полторы)\s*)?(?P<u>{UNIT})\b|полчаса\b")
KIND = r"(?:таймер(?:а|ы|ов|у|е)?|напоминани[еяйюи]|будильник(?:а|и|ов|е)?)"
CREATE = re.compile(r"^(?:(?:пожалуйста |давай )?(?:поставь|заведи|установи|включи|запусти|создай|сделай|добавь|засеки|поставить|поставим) (?:мне )?)?"
                    r"(таймер|напоминание|будильник|напомни|разбуди)(?: мне| меня)?\b")
CLOCK = re.compile(rf"(?:(сегодня|завтра|послезавтра) )?(?:в|на) ({NUMBER})(?:(?::| +)(\d{{1,2}}|{WORD}(?: +{WORD})?))?(?: час(?:а|ов)?)?(?: (утра|дня|вечера|ночи))?\b")


def number(value):
    if value.isdigit():
        return int(value)
    parts = [NUM[w] for w in value.split()]
    if len(parts) == 2 and not (parts[0] >= 20 and 0 < parts[1] < 10):
        raise ValueError
    return sum(parts)


def duration(text):
    total = 0
    end = 0
    while True:
        start = end
        if end:
            start += len(re.match(r"(?:,? +(?:и +)?)?", text[end:])[0])
        m = PART.match(text, start)
        if not m:
            break
        if not m["u"]:
            total += 1800
        else:
            n = m["n"] or "1"
            if not m["n"] and m["u"] not in ("секунду", "минуту", "час", "день", "секунда", "минута"):
                raise ValueError
            count = 1.5 if n in ("полтора", "полторы") else number(n)
            total += count * {"с": 1, "м": 60, "ч": 3600, "д": 86400}[m["u"][0]]
        end = m.end()
    if not 1 <= total <= 365 * 86400:
        raise ValueError
    return int(total), text[end:].strip(" ,.-")


def span(seconds, accusative=False):
    remaining = max(0, math.ceil(seconds))
    result = []
    for size, forms in [(86400, "день дня дней"), (3600, "час часа часов"),
                        (60, "минута минуты минут"), (1, "секунда секунды секунд")]:
        n, remaining = divmod(remaining, size)
        if n:
            idx = 2 if 11 <= n % 100 <= 14 else 0 if n % 10 == 1 else 1 if 2 <= n % 10 <= 4 else 2
            unit = forms.split()[idx]
            if accusative and unit in ("минута", "секунда"):
                unit = unit[:-1] + "у"
            result.append(f"{n} {unit}")
    return " ".join(result) or "0 секунд"


def schedule(body, kind, now):
    body = body.strip(" ,")
    relative = re.search(r"\bчерез +", body)
    if kind == "Таймер" or relative:
        marker = relative or re.search(r"\bна +(?=\d|" + WORD + r"\b|пол|час|минуту|секунду)", body)
        label, value = (body[:marker.start()], body[marker.end():]) if marker else ("", body)
        seconds, tail = duration(value)
        if re.match(r"^(?:и |\d|с половиной|назад\b)", tail):
            raise ValueError
        if label.strip() and tail:
            raise ValueError
        return now + seconds, (label.strip() or tail)
    trailing = re.search(r" (сегодня|завтра|послезавтра)$", body)
    if trailing and body.startswith(("в ", "на ")):
        body = trailing[1] + " " + body[:trailing.start()]
    match = CLOCK.search(body)
    if not match:
        raise ValueError
    day, hour, minute, period = match.groups()
    h, m = number(hour), number(minute or "0")
    if period and not 1 <= h <= 12:
        raise ValueError
    if period:
        h = h % 12 + (12 if period in ("дня", "вечера") else 0)
    date = dt.datetime.fromtimestamp(now).date()
    date += dt.timedelta(days={None: 0, "сегодня": 0, "завтра": 1, "послезавтра": 2}[day])
    target = dt.datetime.combine(date, dt.time(h, m))
    if target.timestamp() <= now:
        if day:
            raise ValueError
        target += dt.timedelta(days=1)
    return target.timestamp(), (body[:match.start()] + " " + body[match.end():]).strip(" ,")


def notify_desktop(message):
    if sys.platform == "darwin":
        script = 'on run argv\ndisplay notification (item 1 of argv) with title "Джарвис" sound name "Glass"\nend run'
        subprocess.Popen(["/usr/bin/osascript", "-e", script, "--", message],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Timers:
    def __init__(self, path=None, clock=time.time):
        self.path = path or os.path.join(CONFIG_DIR, "timers.sqlite3")
        self.clock = clock
        self.wake = threading.Event()
        self.stop = threading.Event()
        self.worker = None
        with self.db() as con:
            con.execute("""CREATE TABLE IF NOT EXISTS tasks (
                id INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT, label TEXT,
                due REAL, paused REAL, finished REAL, total REAL, daily TEXT)""")

    @contextmanager
    def db(self):
        con = sqlite3.connect(self.path)
        con.row_factory = sqlite3.Row
        try:
            with con:
                yield con
        finally:
            con.close()

    def start(self, callback):
        if self.worker and self.worker.is_alive():
            return
        self.stop.clear()

        def loop():
            while not self.stop.is_set():
                self.wake.clear()
                delay = 2
                try:
                    for item in self.collect():
                        try:
                            callback(f"{item['title']}. Время вышло!" if item["kind"] == "Таймер" else item["title"])
                        except Exception:
                            log.exception("Ошибка уведомления")
                    with self.db() as con:
                        due = con.execute("SELECT min(due) FROM tasks WHERE finished IS NULL").fetchone()[0]
                    if due:
                        delay = min(delay, max(0, due - self.clock()))
                except sqlite3.Error:
                    log.exception("Ошибка расписания")
                if not self.stop.is_set():
                    self.wake.wait(delay)
        self.worker = threading.Thread(target=loop, daemon=True, name="jarvis-timers")
        self.worker.start()

    def close(self):
        self.stop.set()
        self.wake.set()
        if self.worker:
            self.worker.join(timeout=2)

    def collect(self):
        now = self.clock()
        with self.db() as con:
            con.execute("BEGIN IMMEDIATE")
            rows = con.execute("SELECT * FROM tasks WHERE finished IS NULL AND due<=? ORDER BY due", (now,)).fetchall()
            if rows:
                for row in rows:
                    if row["daily"]:
                        local = dt.datetime.fromtimestamp(now)
                        target = dt.datetime.combine(local.date(), dt.time.fromisoformat(row["daily"]))
                        if target.timestamp() <= now:
                            target += dt.timedelta(days=1)
                        con.execute("UPDATE tasks SET due=?, total=? WHERE id=?",
                                    (target.timestamp(), target.timestamp()-now, row["id"]))
                    else:
                        con.execute("UPDATE tasks SET finished=? WHERE id=?", (now, row["id"]))
            con.execute("DELETE FROM tasks WHERE finished<?", (now - 86400,))
            return [self.view(row, now) for row in rows]

    @staticmethod
    def view(row, now):
        title = row["kind"] + (" «" + row["label"] + "»" if row["label"] else "")
        if row["daily"]:
            title += " · ежедневно в " + row["daily"]
        paused = row["paused"] is not None
        left = row["paused"] if paused else max(0, row["due"] - now)
        return dict(id=row["id"], kind=row["kind"], title=title, paused=paused,
                    seconds=math.ceil(left), elapsed=max(0, math.floor(row["total"] - left)), label=row["label"])

    def items(self):
        with self.db() as con:
            return self.active(con, self.clock())

    def active(self, con, now):
        return [self.view(row, now) for row in con.execute(
            "SELECT * FROM tasks WHERE finished IS NULL ORDER BY due IS NULL, due, id")]

    def handle(self, text):
        s = re.sub(r"\s+", " ", text.lower().replace("ё", "е")).strip(" .!?,")
        s = re.sub(r"^(?:джарвис[, ]+|пожалуйста[, ]+|можешь )", "", s)
        s = re.sub(r"^(?:поставь |установи )?таймер на паузу$", "приостанови таймер", s)
        s = re.sub(r"^засеки (?!таймер)", "таймер ", s)
        s = re.sub(r"^напомнить ", "напомни ", s)
        s = re.sub(r"^сколько осталось времени", "сколько времени осталось", s)
        s = re.sub(r"^сколько еще до конца", "сколько до конца", s)
        s = re.sub(r"^поставь (таймер .+) на паузу$", r"приостанови \1", s)
        s = re.sub(r"^добавь к таймеру ", "продли таймер ", s)
        s = re.sub(r"^поставь напоминание на завтра ", "напомни завтра ", s)
        s = re.sub(r"^поставь на паузу ", "приостанови ", s)
        s = re.sub(r"^через (.+?) напомни(?: мне)? ", r"напомни через \1 ", s)
        s = re.sub(r"^поставь (?:мне )?на (.+) таймер$", r"таймер на \1", s)
        s = re.sub(r"^напомни мне ", "напомни ", s)
        if not re.search(r"таймер|напомин|напомн|будильник|разбуди|продли|отложи|остал|до конца|прошло", s):
            return None
        try:
            with self.db() as con:
                con.execute("BEGIN IMMEDIATE")
                answer = self.command(con, s, self.clock())
            if answer:
                self.wake.set()
            return answer
        except ValueError:
            return "Не удалось разобрать время. Ничего не изменил. Скажи «таймер на 5 минут» или «напомни завтра в 9 утра позвонить»."
        except sqlite3.Error:
            log.exception("Ошибка сохранения расписания")
            return "Не удалось открыть расписание. Проверь доступ к папке config."

    def command(self, con, s, now):
        daily = bool(re.search(r"\b(?:каждый день|ежедневно)\b", s))
        if daily:
            s = re.sub(r" *(?:каждый день|ежедневно) *", " ", s).strip()
        create = CREATE.match(s)
        if create and not (create[1] == "таймер" and "осталось" in s):
            if create[1] == "напомни" and not re.search(r"\b(?:через|завтра|сегодня|послезавтра|в|на)\b", s):
                if re.match(r"напомни (?:что|как|где|кто|почему|когда)\b", s):
                    return None
            if re.search(r"\b(?:понедельник|вторник|среду|четверг|пятницу|субботу|воскресенье|выходным)\b", s):
                return "Укажи день словами «сегодня», «завтра» или «послезавтра». Ничего не добавил."
            kind = {"таймер": "Таймер", "будильник": "Будильник", "разбуди": "Будильник"}.get(create[1], "Напоминание")
            if daily and (kind == "Таймер" or "через" in s):
                return "Для ежедневного сигнала укажи время, например «напомни каждый день в 9 утра сделать зарядку»."
            due, label = schedule(s[create.end():], kind, now)
            label = re.sub(r"^(?:под названием |назови |для )", "", label).strip(' «»",')
            if kind == "Напоминание" and not label:
                return "О чём напомнить? Скажи, например, «напомни через час проверить почту»."
            if re.search(r"\b(?:кажд\w*|ежедневно|по будням)\b", s):
                return "Поддерживаю разовые сигналы и повтор каждый день в заданное время. Ничего не добавил."
            repeat = dt.datetime.fromtimestamp(due).strftime("%H:%M") if daily else None
            con.execute("INSERT INTO tasks(kind,label,due,total,daily) VALUES(?,?,?,?,?)",
                        (kind, label, due, due-now, repeat))
            when = ("ежедневно в " + repeat) if repeat else dt.datetime.fromtimestamp(due).strftime("%d.%m в %H:%M:%S")
            name = f" «{label}»" if label else ""
            if kind == "Таймер":
                return f"Запустил таймер{name} на {span(due-now, True)}."
            return f"{kind}{name} — {when}."

        query = re.search(r"\b(?:сколько (?:еще )?(?:времени )?(?:остал\w*|прошло)|сколько до конца|какие (?:у меня )?(?:есть )?"+KIND+r"|список "+KIND+r"|покажи (?:все )?"+KIND+r")", s)
        edit = re.match(r"^(отмени|сними|удали|останови|выключи|приостанови|пауза|продли|добавь|возобнови|продолжи|отложи)\b", s)
        noun = re.search(r"\b"+KIND+r"\b", s)
        if not noun and not (query and re.search(r"остал|до конца|прошло", s)) and not re.match(r"^(продли|отложи) на ", s):
            return None
        if not noun and query and not re.search(r"до конца$|до сигнала$", s) and not re.fullmatch(r"сколько (?:еще )?(?:времени )?(?:остал\w*|прошло)", s):
            return None
        if noun and not (query or edit or re.fullmatch(KIND, s)):
            if re.search(r"\b(?:постав|заве|запус|установ|созда|напомни|отмен|включ)\w*", s):
                return "Не изменил расписание. Попробуй «таймер на пять минут» или «отмени таймер»."
            return None
        if re.fullmatch(r"отложи на .+", s):
            recent = con.execute("SELECT * FROM tasks WHERE finished>=? ORDER BY finished DESC, id DESC LIMIT 1",
                                 (now-3600,)).fetchone()
            if recent:
                seconds, rest = duration(s[len("отложи на "):])
                if rest:
                    raise ValueError
                con.execute("UPDATE tasks SET due=?, total=?, finished=NULL WHERE id=?",
                            (now+seconds, seconds, recent["id"]))
                return f"Повторю сигнал через {span(seconds, True)}."
            return "За последний час не было завершённых разовых сигналов."
        items = self.active(con, now)
        if noun:
            items = [i for i in items if i["kind"].lower()[:5] == noun[0][:5]]
        by_id = re.search(rf"(?:номер |#|№)({NUMBER})\b", s)
        if by_id:
            items = [i for i in items if i["id"] == number(by_id[1])]
        elif noun and edit:
            target = s[noun.end():].strip(' «»"')
            if edit[1] in ("продли", "добавь", "отложи"):
                target = re.split(r"\bна ", target, 1)[0].strip()
            if target:
                items = [i for i in items if i["label"] == target]
        elif query:
            named = [i for i in items if i["label"] and i["label"] in s]
            items = named or items
        if not items and not noun and query:
            last = con.execute("SELECT * FROM tasks WHERE finished>=? ORDER BY finished DESC, id DESC LIMIT 1",
                               (now-3600,)).fetchone()
            if last:
                return self.view(last, now)["title"] + ". Время уже вышло."
        if not items:
            return "Подходящих активных таймеров или напоминаний нет."
        if not edit:
            if "прошло" in s:
                return "\n".join(f"{i['title']} №{i['id']}. Прошло {span(i['elapsed'])}." for i in items)
            return "\n".join(f"{i['title']} №{i['id']}. " + ("На паузе. " if i["paused"] else "") +
                             "Осталось " + span(i["seconds"]) + "." for i in items)
        if len(items) != 1:
            return "Уточни номер или название. " + ", ".join(f"{i['title']} №{i['id']}" for i in items)
        item = items[0]
        key = item["id"]
        verb = edit[1]
        if verb in ("продли", "добавь", "отложи"):
            seconds, rest = duration(re.split(r"\bна ", s)[-1])
            if rest:
                raise ValueError
            con.execute("UPDATE tasks SET due=due+?, paused=paused+?, total=total+? WHERE id=?", (seconds, seconds, seconds, key))
            return f"Добавил {span(seconds, True)}. Осталось {span(item['seconds']+seconds)}."
        if verb in ("приостанови", "пауза"):
            if not item["paused"]:
                con.execute("UPDATE tasks SET paused=max(0,due-?), due=NULL WHERE id=?", (now,key))
            return f"{item['title']} на паузе. Осталось {span(item['seconds'])}."
        if verb in ("возобнови", "продолжи"):
            if item["paused"]:
                con.execute("UPDATE tasks SET due=?+paused, paused=NULL WHERE id=?", (now,key))
            return f"{item['title']} идёт. Осталось {span(item['seconds'])}."
        con.execute("DELETE FROM tasks WHERE id=?", (key,))
        return f"Отменил {item['title'].lower()}."
