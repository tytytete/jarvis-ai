import unittest
from unittest.mock import patch, Mock
from core import screen_access as screen
from core import tools


@patch.object(screen.sys, "platform", "darwin")
class ScreenTests(unittest.TestCase):
    @patch.object(screen, "_requested", False)
    @patch.object(screen.subprocess, "run")
    @patch.object(screen, "_allowed", side_effect=[False, False, True])
    def test_denial_then_grant(self, check, run):
        for _ in range(2):
            with self.assertRaises(screen.ScreenError):
                screen.ensure_access()
        screen.ensure_access(manual=True)
        self.assertEqual([c.args[0] for c in check.call_args_list], [True, False, True])
        run.assert_called_once()
        self.assertIn("Privacy_ScreenCapture", run.call_args.args[0][1])

    @patch.object(screen, "_channel")
    def test_launcher(self, channel):
        channel.recv.return_value = b"1"
        self.assertTrue(screen._allowed(True))
        channel.sendall.assert_called_once_with(b"R")
        channel.recv.return_value = b""
        with self.assertRaises(screen.ScreenError):
            screen.ensure_access()

    @patch.object(tools, "capture", side_effect=screen.ScreenError("denied"))
    def test_both_modes(self, capture):
        for vision in (True, False):
            with self.assertRaisesRegex(screen.ScreenError, "denied"):
                tools.execute_tool("look_at_screen", {}, vision=vision)

    @patch.object(screen, "_allowed", return_value=True)
    @patch.object(screen.subprocess, "run", return_value=Mock(returncode=1, stderr=b"test"))
    def test_failure_after_grant(self, run, allowed):
        with self.assertRaisesRegex(screen.ScreenError, "Доступ к экрану есть"):
            screen.capture("example.png")

    @patch.object(screen, "_channel")
    @patch.object(screen.subprocess, "run")
    def test_recovery_scoped_to_jarvis(self, run, channel):
        channel.recv.return_value = b"1"
        screen.reset_access()
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0],
                         ["/usr/bin/tccutil", "reset", "ScreenCapture", "local.jarvis.ai"])
        channel.sendall.assert_called_once_with(b"R")
