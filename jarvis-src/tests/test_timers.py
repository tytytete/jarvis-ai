import datetime as dt
import tempfile
import threading
import time
import unittest
from unittest.mock import Mock, patch

from core.timers import Timers
from main import dispatch


class Schedule(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.now = dt.datetime(2026, 12, 16, 18, 30).timestamp()
        self.t = Timers(folder.name + "/timers.db", lambda: self.now)
        self.addCleanup(self.t.close)
        self.say = self.t.handle

    def test_original_dialog(self):
        llm = Mock()
        router = Mock(timers=self.t)
        def ask(text):
            return dispatch(text, llm, router, None, {}, voice=False)
        ask("Джарвис, поставь мне таймер на пять минут")
        self.now += 20
        self.assertIn("4 минуты 40 секунд", ask("что я просил тебя сделайте сколько осталось до конца"))
        self.assertIn("20 секунд", ask("сколько времени прошло"))
        self.assertIn("4 минуты 40 секунд", ask("сколько времени осталось на таймере"))
        llm.ask.assert_not_called()
        router.route.assert_not_called()

    def test_numbers(self):
        for cmd, seconds in [
            ("засеки полторы минуты", 90), ("таймер на 5 мин 30 сек", 330),
            ("поставь таймер на час и двадцать две минуты", 4920),
            ("таймер на полчаса", 1800), ("таймер на одну секунду", 1),
            ("поставь на пять минут таймер", 300),
        ]:
            with self.subTest(cmd=cmd):
                self.assertIn("Запустил", self.say(cmd))
                self.assertEqual(self.t.items()[0]["seconds"], seconds)
                self.say("отмени таймер")

    def test_multiple(self):
        self.say("таймер чай на три минуты")
        self.say("таймер на две минуты кофе")
        self.assertIn("Уточни", self.say("отмени таймер"))
        self.assertEqual(len(self.t.items()), 2)
        self.assertIn("чай", self.say("приостанови таймер чай"))
        self.now += 20
        self.say("продли Таймер номер 1 на минуту")
        self.assertEqual(self.t.items()[-1]["seconds"], 240)
        self.say("возобнови Таймер номер 1")
        self.say("отмени таймер номер два")
        self.now += 10
        self.assertEqual(self.t.items()[0]["seconds"], 230)
        self.assertIn("10 секунд", self.say("сколько прошло на таймере"))

    def test_reminders(self):
        self.say("через полчаса напомни мне размяться")
        self.say("напомни завтра в девять утра позвонить маме")
        self.say("разбуди меня в 07:15")
        self.assertEqual([i["seconds"] for i in self.t.items()], [1800,45900,52200])
        self.now += 1800
        other = Timers(self.t.path, self.t.clock)
        self.assertEqual(other.collect()[0]["label"], "размяться")
        self.assertEqual(self.t.collect(), [])
        self.say("отложи на пять минут")
        self.now += 300
        self.assertEqual(self.t.collect()[0]["label"], "размяться")

    def test_daily(self):
        self.say("напомни каждый день в 19:00 проверить календарь")
        self.now += 3*86400 + 1800
        self.assertEqual(len(self.t.collect()), 1)
        self.assertEqual(self.t.items()[0]["seconds"], 86400)
        self.assertEqual(self.t.collect(), [])
        self.say("отмени напоминание номер 1")
        self.assertFalse(self.t.items())

    def test_invalid(self):
        for cmd in ["таймер на -3 минуты", "таймер на ноль минут", "напомни в 25:12 отдохнуть",
                    "напомни сегодня в 8 утра позвонить", "таймер на пять", "таймер на 3.5 минуты"]:
            self.assertIsNotNone(self.say(cmd))
            self.assertFalse(self.t.items(), cmd)
        for cmd in ["сколько времени", "привет", "сколько осталось до нового года", "открой музыку"]:
            self.assertIsNone(self.say(cmd))

    def test_unrelated_requests_leave_timer_alone(self):
        self.say("таймер на 5 минут")
        for text in ("продли подписку на час", "напомни что мы обсуждали", "как работает таймер"):
            self.assertIsNone(self.say(text))
        self.assertEqual(self.t.items()[0]["seconds"], 300)

    def test_real_delivery(self):
        self.t.clock = time.time
        fired = threading.Event()
        results = []
        def notify(message):
            results.append(message)
            fired.set()
        self.t.start(notify)
        self.say("таймер на 1 секунду чай")
        self.assertTrue(fired.wait(3))
        self.assertEqual(results, ["Таймер «чай». Время вышло!"])
        self.assertEqual(self.t.items(), [])
