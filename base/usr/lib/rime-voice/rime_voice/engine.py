"""IBus engine process for Rime Voice."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import queue
import signal
import socket
import sys
import threading
from typing import Any

from . import ENGINE_NAME
from .asr import VoiceSession
from .config import Config, ConfigError, load_config
from .controller import notify
from .keys import keysym_from_name
from .runtime import (
    clear_previous_engine,
    control_socket_path,
    log_path,
    read_previous_engine,
    runtime_dir,
)

logger = logging.getLogger("rime_voice.engine")


def setup_logging() -> None:
    try:
        path = log_path()
        handler = logging.handlers.RotatingFileHandler(
            path, maxBytes=512 * 1024, backupCount=2, encoding="utf-8"
        )
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
        )
        root = logging.getLogger()
        root.setLevel(logging.INFO)
        root.addHandler(handler)
    except OSError:
        pass


class EngineController:
    """Thread-safe bridge between the control socket and the GLib main loop."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._engine: Any | None = None
        self._state: dict[str, Any] = {
            "active": False,
            "recording": False,
            "engine": ENGINE_NAME,
            "pid": os.getpid(),
        }
        self._enabled_instances: set[int] = set()
        self._commands: queue.Queue[tuple[Any, str]] = queue.Queue()

    def engine_enabled(self, engine: Any) -> None:
        with self._lock:
            self._engine = engine
            self._enabled_instances.add(id(engine))
            self._state["active"] = True
        logger.info("engine enabled")

    def engine_disabled(self, engine: Any) -> None:
        with self._lock:
            self._enabled_instances.discard(id(engine))
            if self._engine is engine:
                # Keep a disabled engine reference until another one is enabled so
                # status requests still see active=False, and start requests fail.
                self._engine = None
                self._state["active"] = False
                self._state["recording"] = False
        logger.info("engine disabled")

    def current_engine(self) -> Any | None:
        with self._lock:
            return self._engine

    def set_recording(self, value: bool) -> None:
        with self._lock:
            self._state["recording"] = bool(value)

    def enqueue(self, engine: Any, command: str) -> None:
        self._commands.put((engine, command))

    def drain(self) -> bool:
        """Run queued socket commands on the GLib main loop."""
        while True:
            try:
                engine, command = self._commands.get_nowait()
            except queue.Empty:
                return True
            if engine is not self.current_engine():
                continue
            try:
                engine.handle_control_command(command)
            except Exception:
                logger.exception("control command %s failed", command)

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            state = dict(self._state)
            state["active"] = bool(self._state["active"] and self._engine is not None)
            state["instances"] = len(self._enabled_instances)
            return state


class ControlServer(threading.Thread):
    def __init__(self, controller: EngineController) -> None:
        super().__init__(daemon=True, name="rime-voice-control")
        self.controller = controller
        self.sock_path = control_socket_path()
        self._stop_event = threading.Event()
        self._server: socket.socket | None = None

    def run(self) -> None:
        try:
            if self.sock_path.exists():
                try:
                    self.sock_path.unlink()
                except OSError:
                    pass
            server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            server.bind(str(self.sock_path))
            try:
                os.chmod(self.sock_path, 0o600)
            except OSError:
                pass
            server.listen(8)
            server.settimeout(0.5)
            self._server = server
            while not self._stop_event.is_set():
                try:
                    conn, _ = server.accept()
                except socket.timeout:
                    continue
                except OSError:
                    break
                try:
                    with conn:
                        conn.settimeout(0.5)
                        data = b""
                        while not data.endswith(b"\n") and len(data) < 4096:
                            chunk = conn.recv(1024)
                            if not chunk:
                                break
                            data += chunk
                        command = data.decode("utf-8", "replace").strip().split()[0] if data.strip() else ""
                        if not command:
                            continue
                        if command == "status":
                            reply = self.controller.snapshot()
                        elif command in ("start", "stop", "cancel", "toggle"):
                            engine = self.controller.current_engine()
                            if engine is None:
                                reply = {"ok": False, "message": "语音引擎尚未激活"}
                            else:
                                self.controller.enqueue(engine, command)
                                reply = {"ok": True, "action": command}
                        else:
                            reply = {"ok": False, "message": f"未知命令: {command}"}
                        conn.sendall((json.dumps(reply, ensure_ascii=False) + "\n").encode("utf-8"))
                except (OSError, ValueError):
                    pass
        finally:
            try:
                if self._server is not None:
                    self._server.close()
            except OSError:
                pass
            try:
                if self.sock_path.exists():
                    self.sock_path.unlink()
            except OSError:
                pass

    def stop(self) -> None:
        self._stop_event.set()
        try:
            if self._server is not None:
                self._server.close()
        except OSError:
            pass


controller = EngineController()


def _create_engine_class():
    import gi

    gi.require_version("IBus", "1.0")
    from gi.repository import GLib, IBus

    class RimeVoiceEngine(IBus.Engine):
        def __init__(self, bus, object_path):
            super().__init__(connection=bus.get_connection(), object_path=object_path)
            self._bus = bus
            self._enabled = False
            self._session: VoiceSession | None = None
            self._session_id = 0
            self._cfg = load_config(strict=False)
            self._stop_requested = False
            try:
                self.set_capabilities(IBus.Capabilite.PREEDIT_TEXT)
            except Exception:
                pass
            logger.info("engine instance created: %s", object_path)

        # ---- IBus signals ----

        def do_enable(self) -> None:
            self._enabled = True
            self._cfg = load_config(strict=False)
            controller.engine_enabled(self)
            logger.info("do_enable")

        def do_disable(self) -> None:
            self._enabled = False
            self._cancel_session()
            clear_previous_engine()
            controller.engine_disabled(self)
            logger.info("do_disable")

        def do_focus_in(self) -> None:
            pass

        def do_focus_out(self) -> None:
            pass

        def do_reset(self) -> None:
            if self._session is None:
                try:
                    self.hide_preedit_text()
                except Exception:
                    pass

        def do_destroy(self) -> None:
            self._cancel_session()
            controller.engine_disabled(self)
            try:
                super().destroy()
            except Exception:
                pass
            logger.info("engine instance destroyed")

        def do_process_key_event(self, keyval, keycode, state) -> bool:
            if not self._enabled:
                return False
            release = bool(state & IBus.ModifierType.RELEASE_MASK)
            try:
                hold_key = keysym_from_name(self._cfg.engine_hold_key) if self._cfg.engine_hold_key else 0
            except ValueError:
                hold_key = 0

            if hold_key and keyval == hold_key:
                if release:
                    if self._session is not None and not self._stop_requested:
                        self._stop_recording()
                else:
                    if self._session is None:
                        self._start_recording()
                return True

            if keyval == IBus.KEY_Escape and not release and self._session is not None:
                self._cancel_session()
                self._finish(switch_back=True)
                return True
            return False

        # ---- control socket actions (GLib main loop) ----

        def handle_control_command(self, command: str) -> bool:
            if command == "start":
                self._start_recording()
            elif command == "stop":
                self._stop_recording()
            elif command == "cancel":
                self._cancel_session()
            elif command == "toggle":
                if self._session is None:
                    self._start_recording()
                else:
                    self._stop_recording()
            return False

        # ---- session lifecycle ----

        def _start_recording(self) -> None:
            if self._session is not None:
                return
            try:
                self._cfg = load_config(strict=True)
                self._cfg.validate()
            except ConfigError as exc:
                logger.warning("cannot start: %s", exc)
                notify(str(exc), urgency="critical")
                self._finish(switch_back=True)
                return
            self._session_id += 1
            sid = self._session_id
            self._stop_requested = False
            self._session = VoiceSession(
                self._cfg,
                source="mic",
                on_partial=lambda text: GLib.idle_add(self._on_partial, sid, text),
                on_final=lambda text: GLib.idle_add(self._on_final, sid, text),
                on_error=lambda message: GLib.idle_add(self._on_error, sid, message),
                on_cancelled=lambda: GLib.idle_add(self._on_cancelled, sid),
            )
            controller.set_recording(True)
            self._show_preedit("🎤 正在聆听…")
            logger.info("recording started (%s)", self._cfg.resource_id)
            self._session.start()

        def _stop_recording(self) -> None:
            if self._session is None or self._stop_requested:
                return
            self._stop_requested = True
            logger.info("stop requested")
            self._show_preedit("⏳ 正在识别…")
            self._session.stop()

        def _cancel_session(self) -> None:
            session = self._session
            if session is None:
                controller.set_recording(False)
                return
            self._session_id += 1  # invalidate pending callbacks
            self._session = None
            self._stop_requested = False
            controller.set_recording(False)
            session.cancel()
            try:
                self.hide_preedit_text()
            except Exception:
                pass
            logger.info("session cancelled")

        def _finish(self, *, switch_back: bool) -> None:
            self._stop_requested = False
            controller.set_recording(False)
            try:
                self.hide_preedit_text()
            except Exception:
                pass
            previous = read_previous_engine() or self._cfg.return_engine
            clear_previous_engine()
            if switch_back and self._cfg.auto_switch_back and self._enabled:
                if previous and previous != ENGINE_NAME:
                    GLib.timeout_add(40, self._switch_engine, previous)
                else:
                    logger.info("no previous engine to restore")

        def _switch_engine(self, name: str) -> bool:
            if not self._enabled:
                return False
            try:
                self._bus.set_global_engine_async(name, -1, None, self._switch_done, None)
            except Exception as exc:
                logger.warning("switch back to %s failed: %s", name, exc)
            return False

        def _switch_done(self, bus, result, _data) -> None:
            try:
                bus.set_global_engine_async_finish(result)
            except Exception as exc:
                logger.warning("switch back failed: %s", exc)

        # ---- callbacks from the worker thread ----

        def _on_partial(self, sid: int, text: str) -> bool:
            if sid != self._session_id or self._session is None:
                return False
            if text:
                self._show_preedit(text)
            return False

        def _on_final(self, sid: int, text: str) -> bool:
            if sid != self._session_id:
                return False
            self._session = None
            self._session_id += 1
            self._stop_requested = False
            controller.set_recording(False)
            try:
                self.hide_preedit_text()
            except Exception:
                pass
            text = text.strip()
            logger.info("final text length=%d", len(text))
            if text:
                try:
                    self.commit_text(IBus.Text.new_from_string(text))
                except Exception as exc:
                    logger.warning("commit failed: %s", exc)
            else:
                notify("没有识别到内容，请再试一次。")
            self._finish(switch_back=True)
            return False

        def _on_error(self, sid: int, message: str) -> bool:
            if sid != self._session_id:
                return False
            self._session = None
            self._session_id += 1
            self._stop_requested = False
            controller.set_recording(False)
            try:
                self.hide_preedit_text()
            except Exception:
                pass
            logger.error("session error: %s", message)
            notify(message, urgency="critical")
            self._finish(switch_back=True)
            return False

        def _on_cancelled(self, sid: int) -> bool:
            if sid != self._session_id:
                return False
            self._session = None
            self._session_id += 1
            controller.set_recording(False)
            try:
                self.hide_preedit_text()
            except Exception:
                pass
            self._finish(switch_back=True)
            return False

        def _show_preedit(self, text: str) -> None:
            try:
                self.update_preedit_text(IBus.Text.new_from_string(text), len(text), True)
            except Exception:
                pass

    return RimeVoiceEngine


def run_engine() -> int:
    import gi

    gi.require_version("IBus", "1.0")
    from gi.repository import GLib, IBus

    setup_logging()
    logger.info("starting rime-voice engine process pid=%s", os.getpid())
    bus = IBus.Bus()
    if not bus.is_connected():
        logger.error("IBus bus is not connected")
        return 1

    runtime_dir().mkdir(mode=0o700, parents=True, exist_ok=True)
    pid_file = runtime_dir() / "engine.pid"
    try:
        pid_file.write_text(f"{os.getpid()}\n", encoding="utf-8")
    except OSError:
        pass

    server = ControlServer(controller)
    server.start()

    engine_class = _create_engine_class()

    class RimeVoiceFactory(IBus.Factory):
        def __init__(self, ibus_bus):
            super().__init__(
                connection=ibus_bus.get_connection(),
                object_path=IBus.PATH_FACTORY,
            )
            self._ibus_bus = ibus_bus
            self._engine_id = 0

        def do_create_engine(self, engine_name):
            logger.info("create engine requested: %s", engine_name)
            path = f"/org/freedesktop/IBus/RimeVoice/engine/{self._engine_id}"
            self._engine_id += 1
            return engine_class(self._ibus_bus, path)

    try:
        factory = RimeVoiceFactory(bus)
    except Exception:
        logger.exception("failed to register engine factory")
        server.stop()
        return 1
    try:
        bus.request_name("org.freedesktop.IBus.RimeVoice", 0)
    except Exception:
        logger.exception("failed to request bus name")
        server.stop()
        return 1

    GLib.timeout_add(30, controller.drain)

    loop = GLib.MainLoop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, sig, lambda: (loop.quit(), False)[1])
        except Exception:
            pass

    try:
        loop.run()
    finally:
        server.stop()
        server.join(timeout=1.0)
        try:
            pid_file.unlink()
        except OSError:
            pass
        logger.info("engine process stopped")
    return 0
