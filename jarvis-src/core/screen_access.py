"""macOS screen permission, requested only for an explicit screen operation."""
import os
import socket
import subprocess
import sys
import threading

from utils.logger import get_logger

log = get_logger("screen")
_lock = threading.Lock()
_fd = os.environ.pop("JARVIS_SCREEN_FD", None)
_channel = socket.socket(fileno=int(_fd)) if _fd else None
if _channel:
    _channel.set_inheritable(False)
_requested = False
_SETTINGS = "x-apple.systempreferences:com.apple.preference.security?Privacy_ScreenCapture"


class ScreenError(RuntimeError):
    pass


def _allowed(request):
    if _channel is not None:
        _channel.sendall(b"R" if request else b"P")
        reply = _channel.recv(1)
        if reply not in (b"0", b"1"):
            raise OSError("Jarvis launcher disconnected")
        return reply == b"1"

    # При запуске из Terminal запрос должен исходить из текущего процесса.
    import ctypes
    cg = ctypes.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
    if not hasattr(cg, "CGPreflightScreenCaptureAccess"):
        return True
    cg.CGPreflightScreenCaptureAccess.restype = ctypes.c_bool
    cg.CGRequestScreenCaptureAccess.restype = ctypes.c_bool
    return cg.CGPreflightScreenCaptureAccess() or (request and cg.CGRequestScreenCaptureAccess())


def reset_access():
    global _requested
    if sys.platform != "darwin" or _channel is None:
        raise ScreenError("Для восстановления открой Jarvis.app.")
    with _lock:
        try:
            subprocess.run(["/usr/bin/tccutil", "reset", "ScreenCapture", "local.jarvis.ai"],
                           check=True, capture_output=True, timeout=10)
        except (OSError, subprocess.SubprocessError) as exc:
            log.warning("Screen permission reset failed: %s", exc)
            raise ScreenError("macOS не сбросила разрешение Jarvis.") from exc
        _requested = False
    ensure_access(manual=True)


def ensure_access(manual=False):
    global _requested
    if sys.platform != "darwin":
        raise ScreenError("Эта функция доступна в macOS.")
    with _lock:
        try:
            if _allowed(manual or not _requested):
                return
        except OSError as exc:
            log.warning("Screen permission check failed: %s", exc)
            raise ScreenError("Не удалось проверить доступ к экрану. Перезапусти Jarvis.") from exc
        if manual or not _requested:
            _requested = True
            try:
                subprocess.run(["/usr/bin/open", _SETTINGS], check=True, timeout=5)
            except (OSError, subprocess.SubprocessError) as exc:
                log.warning("Opening screen settings failed: %s", exc)
        app = "Jarvis" if _channel is not None else "приложения, из которого запущен Джарвис"
        raise ScreenError(f"Разреши запись экрана для {app} в настройках macOS. "
                          "Если после перезапуска доступ не появился, нажми «Восстановить доступ» в настройках Джарвиса.")


def capture(path):
    ensure_access()
    try:
        result = subprocess.run(["/usr/sbin/screencapture", "-x", "-m", path],
                                capture_output=True, timeout=15)
        if result.returncode == 0 and os.path.getsize(path):
            return
        log.warning("screencapture %s: %r", result.returncode, result.stderr[:300])
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("screencapture failed: %s", exc)
    raise ScreenError("Доступ к экрану есть, но снимок не получился. Подробности в jarvis.log.")
