import json
import unittest
from unittest.mock import Mock, patch
import main
from core.llm_client import LLMClient
from core.voice import tts


class Responses(unittest.TestCase):
    @patch.object(main, "speak")
    def test_stream_no_repetition(self, speak):
        client = LLMClient(api_key="test")
        answer = "Я на связи. Давай разберёмся вместе."

        def post(payload, on_delta):
            events = [
                {"type": "response.output_text.delta", "delta": "Я на "},
                {"type": "response.output_text.delta", "delta": answer[5:]},
                {"type": "response.completed", "response": {"text": answer}},
            ]
            return client._read_stream([b"data: " + json.dumps(e).encode() for e in events], on_delta)

        client._post = post
        history = []
        self.assertEqual(main._slow_path("тест", client, history, voice=True,
                                         settings={"tts_enabled": True}), answer)
        self.assertEqual([c.args[0] for c in speak.call_args_list], ["Я на связи.", "Давай разберёмся вместе."])
        self.assertEqual(history[-1]["content"], answer)

    def test_tool_stream(self):
        delta = Mock()
        result = LLMClient._read_stream([
            b'data: {"type":"response.output_item.done","item":{"type":"function_call","name":"look_at_screen"}}',
            b'data: [DONE]'], delta)
        self.assertEqual(result["output"][0]["name"], "look_at_screen")
        delta.assert_not_called()

    def test_only_explicit_screen_request(self):
        client = LLMClient(api_key="test", model="test")
        client.vision_models = ["test"]
        client._post = Mock(return_value={"text": "Ответ."})
        tool = Mock(return_value={"__image__": "test"})
        for question in ("не смотри на экран", "объясни фразу что видишь на экране", "Что видишь на экране?"):
            client.ask(question, tools=[{"name": "look_at_screen"}], tool_executor=tool)
        tool.assert_called_once()
        self.assertEqual(client._post.call_count, 3)
        self.assertNotIn("tools", client._post.call_args.args[0])

    @patch.object(tts, "_play", return_value=False)
    def test_fallback(self, play):
        self.assertEqual(tts._local_speak("Привет!", lambda *args: True), (False, "Привет!"))

    def test_greeting_offline(self):
        llm = Mock()
        self.assertIn("Привет", main.dispatch("Привет!", llm, None, None, {}, voice=False))
        llm.ask.assert_not_called()
