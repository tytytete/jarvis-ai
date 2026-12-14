import threading
import unittest
from contextlib import nullcontext
from unittest.mock import Mock, patch

from core.voice import stt, tts
from core.llm_client import LLMClient


class VoiceTests(unittest.TestCase):
    def test_address(self):
        self.assertEqual(stt.command_after_wake("Джарвис, который час"), "который час")
        self.assertEqual(stt.command_after_wake("джарвис"), "")
        for text in ("", "это джарвис говорит", "джарвиса", "сервис временно не отвечает"):
            self.assertIsNone(stt.command_after_wake(text))

    def test_say_blocks_capture_until_exit(self):
        started = threading.Event()
        finish = threading.Event()

        def playback(*args, **kwargs):
            started.set()
            finish.wait(3)
            return Mock(returncode=0)

        old = tts.capture_session()
        with patch.object(tts, "_speak_worker", tts._say), patch.object(
            tts.shutil, "which", return_value="say"
        ), patch.object(tts.subprocess, "run", side_effect=playback):
            worker = threading.Thread(target=tts.speak, args=("Джарвис", True))
            worker.start()
            try:
                self.assertTrue(started.wait(2))
                self.assertTrue(old.is_set())
                self.assertIsNone(tts.capture_session())
                listener = object.__new__(stt.VoiceListener)
                self.assertIsNone(listener.listen_for_wake())
                self.assertIsNone(listener.listen_for_command())
            finally:
                finish.set()
                worker.join(3)
        self.assertFalse(tts.capture_session().is_set())
        self.assertTrue(old.is_set())

    def test_interrupt_and_resume(self):
        listener = object.__new__(stt.VoiceListener)
        rec = Mock()
        listener._recognizer = lambda: rec
        rec.Result.return_value = '{"text":"джарвис повтори позже"}'

        def stream(callback):
            callback(b"audio", 1, None, None)
            return nullcontext()

        listener._new_stream = stream
        with patch.object(tts, "_speak_worker"):
            rec.AcceptWaveform.side_effect = lambda data: tts.speak("ответ", block=True)
            self.assertIsNone(listener.listen_for_wake(timeout=2))
            rec.AcceptWaveform.side_effect = None
            rec.AcceptWaveform.return_value = True
            self.assertEqual(listener.listen_for_wake(timeout=2), "повтори позже")

    def test_access_errors(self):
        client = object.__new__(LLMClient)
        for status in (401, 403, 429):
            client._last_status = status
            self.assertEqual(client._fallback_message(), client._friendly_error(status))
