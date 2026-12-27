"""Volcengine streaming ASR session used by the IBus engine and the CLI."""

from __future__ import annotations

import asyncio
import threading
import uuid
import wave
from typing import AsyncIterator, Callable

from .audio import AudioCapture, AudioError, CHUNK_BYTES
from .config import Config
from .protocol import (
    ASRServerError,
    ProtocolError,
    audio_request,
    extract_text,
    full_client_request,
    parse_server_message,
)
from .ws import AsyncWebSocket, WebSocketClosed, WebSocketError, WebSocketHandshakeError


class SessionError(Exception):
    pass


class SessionCancelled(Exception):
    pass


def build_headers(cfg: Config) -> dict[str, str]:
    headers = {
        "X-Api-Resource-Id": cfg.resource_id,
        "X-Api-Request-Id": str(uuid.uuid4()),
    }
    if cfg.auth_mode == "app_key":
        headers["X-Api-App-Key"] = cfg.app_key
        headers["X-Api-Access-Key"] = cfg.access_key
        headers["X-Api-Connect-Id"] = str(uuid.uuid4())
    else:
        headers["X-Api-Key"] = cfg.api_key
        headers["X-Api-Sequence"] = "-1"
    return headers


def build_request_payload(cfg: Config) -> dict:
    audio: dict[str, object] = {
        "format": "pcm",
        "codec": "raw",
        "rate": 16000,
        "bits": 16,
        "channel": 1,
    }
    if cfg.language:
        audio["language"] = cfg.language
    request = {
        "model_name": "bigmodel",
        "enable_itn": bool(cfg.enable_itn),
        "enable_punc": bool(cfg.enable_punc),
        "enable_ddc": bool(cfg.enable_ddc),
        "show_utterances": True,
        "result_type": "full",
        "enable_nonstream": bool(cfg.enable_nonstream),
    }
    return {
        "user": {"uid": "rime-voice", "platform": "Linux"},
        "audio": audio,
        "request": request,
    }


def describe_error(exc: BaseException) -> str:
    if isinstance(exc, WebSocketHandshakeError):
        if exc.status in (401, 403):
            return (
                f"火山引擎鉴权失败（HTTP {exc.status}）。请检查 API Key / 资源 ID "
                f"是否正确并已开通“豆包流式语音识别 2.0”。"
                + (f" logid={exc.headers.get('x-tt-logid')}" if exc.headers.get("x-tt-logid") else "")
            )
        if exc.status == 404:
            return f"火山引擎接口地址不正确（HTTP 404）。请检查 endpoint 配置。"
        return f"连接火山引擎失败（HTTP {exc.status}）。" + (
            f" logid={exc.headers.get('x-tt-logid')}" if exc.headers.get("x-tt-logid") else ""
        )
    if isinstance(exc, ASRServerError):
        return str(exc)
    if isinstance(exc, AudioError):
        return str(exc)
    if isinstance(exc, SessionError):
        return str(exc)
    if isinstance(exc, ProtocolError):
        return f"识别服务返回数据异常: {exc}"
    if isinstance(exc, WebSocketError):
        return str(exc)
    if isinstance(exc, asyncio.TimeoutError):
        return "等待识别结果超时，请检查网络后重试。"
    return f"语音识别失败: {exc}"


def _accumulate(raw_iter: AsyncIterator[bytes], chunk_bytes: int) -> AsyncIterator[bytes]:
    async def generator() -> AsyncIterator[bytes]:
        buffer = bytearray()
        async for data in raw_iter:
            buffer.extend(data)
            while len(buffer) >= chunk_bytes:
                yield bytes(buffer[:chunk_bytes])
                del buffer[:chunk_bytes]
        if buffer:
            yield bytes(buffer)

    return generator()


class VoiceSession:
    """Runs one recognition session in a background thread.

    Callbacks are invoked from the worker thread; the IBus engine marshals them
    onto the GLib main loop itself.
    """

    def __init__(
        self,
        cfg: Config,
        *,
        source: str = "mic",
        file_path: str | None = None,
        realtime: bool = True,
        on_partial: Callable[[str], None] | None = None,
        on_final: Callable[[str], None] | None = None,
        on_error: Callable[[str], None] | None = None,
        on_cancelled: Callable[[], None] | None = None,
    ):
        self.cfg = cfg
        self.source = source
        self.file_path = file_path
        self.realtime = realtime
        self.on_partial = on_partial
        self.on_final = on_final
        self.on_error = on_error
        self.on_cancelled = on_cancelled
        self._stop = threading.Event()
        self._cancel = threading.Event()
        self._capture: AudioCapture | None = None
        self._thread: threading.Thread | None = None
        self._started = threading.Event()

    # ---- public thread-safe control ----

    def start(self) -> None:
        if self._thread is not None:
            raise RuntimeError("session already started")
        self._thread = threading.Thread(target=self._thread_main, name="rime-voice-session", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        capture = self._capture
        if capture is not None:
            capture.stop()

    def cancel(self) -> None:
        self._cancel.set()
        self._stop.set()
        capture = self._capture
        if capture is not None:
            capture.stop()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ---- worker ----

    def _thread_main(self) -> None:
        self._started.set()
        try:
            text = asyncio.run(self._run())
        except BaseException as exc:  # noqa: BLE001 - report everything to the UI
            if self._cancel.is_set():
                if self.on_cancelled:
                    self.on_cancelled()
            else:
                if self.on_error:
                    self.on_error(describe_error(exc))
            return
        if self._cancel.is_set():
            if self.on_cancelled:
                self.on_cancelled()
            return
        if self.on_final:
            self.on_final(text)

    async def _file_chunks(self) -> AsyncIterator[bytes]:
        assert self.file_path is not None
        try:
            with wave.open(self.file_path, "rb") as wav:
                if wav.getnchannels() != 1 or wav.getsampwidth() != 2 or wav.getframerate() != 16000:
                    raise SessionError(
                        "测试音频必须是 16kHz / 16bit / 单声道 WAV，"
                        f"实际是 {wav.getframerate()}Hz / {wav.getsampwidth() * 8}bit / {wav.getnchannels()}ch"
                    )
                frames_per_chunk = CHUNK_BYTES // 2
                while True:
                    data = wav.readframes(frames_per_chunk)
                    if not data:
                        break
                    yield data
                    if self.realtime:
                        await asyncio.sleep(0.1)
        except (wave.Error, OSError) as exc:
            raise SessionError(f"无法读取测试音频: {exc}") from exc

    async def _mic_chunks(self) -> AsyncIterator[bytes]:
        assert self._capture is not None
        while True:
            if self._cancel.is_set():
                raise SessionCancelled()
            try:
                item = await self._capture.next_chunk(timeout=0.2)
            except asyncio.TimeoutError:
                if self._stop.is_set():
                    break
                continue
            if item is None:
                break
            if self._cancel.is_set():
                raise SessionCancelled()
            yield item
        if not self._stop.is_set():
            self._capture.check_after_end()

    async def _run(self) -> str:
        loop = asyncio.get_running_loop()
        capture: AudioCapture | None = None
        ws: AsyncWebSocket | None = None
        tasks: list[asyncio.Task] = []

        if self.source == "mic":
            capture = AudioCapture(self.cfg)
            self._capture = capture
            capture.start(loop)
            raw_iter = self._mic_chunks()
        else:
            raw_iter = self._file_chunks()

        if self._cancel.is_set():
            raise SessionCancelled()

        try:
            ws = await AsyncWebSocket.connect(
                self.cfg.endpoint,
                build_headers(self.cfg),
                timeout=self.cfg.connect_timeout,
            )
            if self._cancel.is_set():
                raise SessionCancelled()
            await ws.send(full_client_request(build_request_payload(self.cfg), seq=1))

            audio_iter = _accumulate(raw_iter, CHUNK_BYTES)
            sent_last = False
            last_text = ""

            async def sender() -> None:
                nonlocal sent_last
                seq = 2
                pending: bytes | None = None
                async for chunk in audio_iter:
                    if self._cancel.is_set():
                        raise SessionCancelled()
                    if pending is not None:
                        await ws.send(audio_request(seq, pending, last=False))
                        seq += 1
                    pending = chunk
                if self._cancel.is_set():
                    raise SessionCancelled()
                if pending is None:
                    pending = b"\x00\x00"
                await ws.send(audio_request(seq, pending, last=True))
                sent_last = True

            async def receiver() -> str:
                nonlocal last_text
                while True:
                    raw = await ws.recv()
                    msg = parse_server_message(raw)
                    text = extract_text(msg.payload)
                    if text:
                        last_text = text
                        if not msg.is_last and self.on_partial:
                            self.on_partial(text)
                    if msg.is_last:
                        return last_text
                    if self._cancel.is_set():
                        raise SessionCancelled()

            async def watcher() -> None:
                while not self._stop.is_set() and not self._cancel.is_set():
                    await asyncio.sleep(0.02)
                if self._cancel.is_set():
                    if capture is not None:
                        capture.stop()
                    try:
                        await ws.close()
                    except Exception:
                        pass
                else:
                    if capture is not None:
                        capture.stop()

            sender_task = asyncio.create_task(sender())
            receiver_task = asyncio.create_task(receiver())
            watcher_task = asyncio.create_task(watcher())
            tasks.extend([sender_task, receiver_task, watcher_task])

            done, _pending = await asyncio.wait(
                {sender_task, receiver_task}, return_when=asyncio.FIRST_COMPLETED
            )

            if receiver_task in done:
                if receiver_task.exception() is not None:
                    exc = receiver_task.exception()
                    if self._cancel.is_set():
                        raise SessionCancelled()
                    if isinstance(exc, WebSocketClosed) and sent_last and last_text:
                        return last_text
                    raise exc  # type: ignore[misc]
                return receiver_task.result()

            # sender finished first
            exc = sender_task.exception()
            if exc is not None:
                if self._cancel.is_set():
                    raise SessionCancelled()
                raise exc
            try:
                return await asyncio.wait_for(asyncio.shield(receiver_task), timeout=self.cfg.final_timeout)
            except asyncio.TimeoutError as exc:
                if self._cancel.is_set():
                    raise SessionCancelled() from exc
                raise SessionError("等待最终识别结果超时") from exc

        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            if tasks:
                await asyncio.gather(*tasks, return_exceptions=True)
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass
            if capture is not None:
                capture.close()
                self._capture = None
