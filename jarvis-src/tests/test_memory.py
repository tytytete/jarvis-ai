import json
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import Mock

from core.memory import Memory, MAX_BYTES, MAX_NOTES, PREFIX
from main import dispatch


class UserMemoryTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = directory.name + '/memory.sqlite3'
        self.memory = Memory(self.path)
        self.router = SimpleNamespace(memory=self.memory, route=lambda _: {"matched":False})
        self.model = Mock()
        self.model.ask.return_value = dict(ok=True, answer="Ответ")
        self.history = []

    def ask(self, text):
        return dispatch(text, self.model, self.router, None, {}, history=self.history, voice=False)

    def test_profile_and_persistence(self):
        self.ask("Меня зовут Дмитрий.")
        self.assertIn("Дмитрий", self.ask("Как меня зовут?"))
        self.ask("Запомни, что меня зовут Дима")
        again = Memory(self.path)
        self.assertEqual(len(again.page()["notes"]), 1)
        self.assertIn("Дима", again.handle("как меня зовут"))
        self.assertNotIn("Дмитрий", again.context("Дмитрий"))
        self.model.ask.assert_not_called()

    def test_keyword_search(self):
        self.ask("Я работаю над игрой в Roblox")
        self.ask("Запомни, что я люблю чёрный кофе")
        self.assertIn("Roblox", self.ask("Что ты помнишь про игру?"))
        self.assertIn("кофе", self.ask("Найди в памяти кофе"))
        self.model.ask.assert_not_called()
        self.ask("Как сделать меню в Роблоксе?")
        payload = self.model.ask.call_args.kwargs["history"]
        self.assertEqual(payload[0]["role"], "user")
        self.assertIn("Roblox", payload[0]["content"])
        self.assertNotIn("кофе", payload[0]["content"])
        self.assertNotIn(PREFIX, str(self.history))
        self.assertEqual(self.memory.context("Какая погода?"), "")
        self.model.ask.assert_called_once()

    def test_no_duplicate_context_or_history(self):
        self.ask("Я предпочитаю короткие ответы")
        self.ask("Я предпочитаю короткие ответы.")
        self.assertEqual(len(self.memory.page()["notes"]), 1)
        for _ in range(6):
            self.ask("Объясни гравитацию")
        self.assertEqual(len(self.history), 8)
        self.assertEqual(str(self.model.ask.call_args.kwargs["history"]).count(PREFIX), 1)
        self.ask("Забудь запись номер один")
        self.assertFalse(self.history)
        self.assertEqual(self.memory.context("ответы"), "")

    def test_limits(self):
        for i in range(100):
            self.memory.save("музыка " + "очень " * 14 + str(i))
        result = self.memory.context("музыка")
        self.assertTrue(result)
        self.assertLessEqual(len(result.encode()), MAX_BYTES)
        self.assertLessEqual(len(json.loads(result[len(PREFIX):])), MAX_NOTES)
        self.assertTrue(self.memory.page()["more"])
        self.assertFalse(self.memory.page(90)["more"])
        self.memory.clear()
        self.assertFalse(self.memory.page()["notes"])
        self.assertFalse(self.memory.context("музыка"))

    def test_private_and_manual(self):
        self.ask("выключи автозапоминание")
        self.assertIsNone(self.memory.handle("Я люблю музыку"))
        self.ask("Запомни, что я люблю музыку")
        self.ask("выключи память")
        self.assertFalse(self.memory.context("музыка"))
        self.ask("запомни, что я люблю театр")
        self.model.ask.assert_not_called()
        reopened = Memory(self.path)
        self.assertFalse(reopened.enabled)
        self.assertFalse(reopened.auto)
        reopened.handle("включи память")
        self.assertTrue(reopened.context("музыка"))
        self.assertFalse(reopened.context("театр"))

    def test_reject_obvious_secrets(self):
        for text in ("мой пароль тест", "API-ключ тест", "токен тест", "карта 1111 2222 3333 4444"):
            self.assertIn("Не сохранил", self.ask("запомни " + text))
        self.assertFalse(self.memory.page()["notes"])
        self.model.ask.assert_not_called()

    def test_not_a_command(self):
        for text in ("Я люблю чай посоветуй сорт", "Я живу в Москве?", "Он сказал запомни меня",
                     "Напомни через пять минут про кофе"):
            self.assertIsNone(self.memory.handle(text))
        self.assertFalse(self.memory.page()["notes"])

    def test_edit(self):
        self.memory.save("любимый цвет фиолетовый")
        self.memory.save("любимый цвет синий", replace=1)
        self.assertEqual(self.memory.context("фиолетовый"), "")
        self.assertIn("синий", self.memory.context("синий"))
