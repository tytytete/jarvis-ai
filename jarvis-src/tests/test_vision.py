import base64
import io
import tempfile
import unittest
from unittest.mock import Mock, patch

from PIL import Image
from core.llm_client import LLMClient, _has_image, _screen_question
from core.tools import _screen_data_url


class VisionTests(unittest.TestCase):
    def test_agent_question(self):
        client = LLMClient(model="test", api_key="test")
        client.vision_models = ["test"]
        client._post = Mock(return_value={"text": "Готово."})
        shot = Mock(return_value={"__image__": "data:image/jpeg;base64,AAAA"})
        text = "посмотри на экран закончил ли агент работу"
        client.ask(text, tools=[{"name": "look_at_screen"}], tool_executor=shot)
        shot.assert_called_once()
        client._post.assert_called_once()
        payload = client._post.call_args.args[0]
        self.assertTrue(_has_image(payload))
        self.assertEqual(payload["input"][0]["content"][0]["text"], text)
        for other in ("не посмотри на экран", "объясни фразу посмотри на экран", "посмотри на экранную клавиатуру"):
            self.assertFalse(_screen_question(other))

    @patch("core.llm_client.urllib.request.urlopen", side_effect=TimeoutError())
    def test_timeout(self, request):
        client = LLMClient(timeout=45, api_key="test")
        for content, limit, message in [
            ("вопрос", 45, "ответа модели"),
            ([{"type": "input_image", "image_url": "mock"}], 105, "анализа снимка"),
        ]:
            client._post({"model": "test", "input": [{"role": "user", "content": content}]})
            self.assertEqual(request.call_args.kwargs["timeout"], limit)
            self.assertIn(message, client._fallback_message())

    def test_retina(self):
        with tempfile.NamedTemporaryFile(suffix=".png") as path:
            Image.new("RGBA", (3456, 2234), "blue").save(path.name)
            header, data = _screen_data_url(path.name).split(",")
            self.assertEqual(header, "data:image/jpeg;base64")
            with Image.open(io.BytesIO(base64.b64decode(data))) as im:
                self.assertEqual(im.size, (1920, 1241))
