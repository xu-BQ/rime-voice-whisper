"""A tiny asyncio WebSocket client (RFC 6455) with no third-party deps."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import ssl
import struct
from urllib.parse import urlsplit

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_MESSAGE_SIZE = 64 * 1024 * 1024


class WebSocketError(Exception):
    pass


class WebSocketClosed(WebSocketError):
    def __init__(self, code: int | None = None, reason: str = ""):
        self.code = code
        self.reason = reason
        super().__init__(f"WebSocket 已关闭 (code={code}): {reason}" if reason else f"WebSocket 已关闭 (code={code})")


class WebSocketHandshakeError(WebSocketError):
    def __init__(self, status: int, headers: dict[str, str], body: str = ""):
        self.status = status
        self.headers = headers
        self.body = body
        logid = headers.get("x-tt-logid") or headers.get("x-request-id") or ""
        suffix = f" logid={logid}" if logid else ""
        super().__init__(f"WebSocket 握手失败: HTTP {status}{suffix}")


class AsyncWebSocket:
    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter, headers: dict[str, str]):
        self._reader = reader
        self._writer = writer
        self.headers = headers
        self._closed = False

    @property
    def logid(self) -> str:
        return self.headers.get("x-tt-logid", "")

    @classmethod
    async def connect(
        cls,
        url: str,
        headers: dict[str, str] | None = None,
        *,
        timeout: float = 10.0,
        ssl_context: ssl.SSLContext | None = None,
    ) -> "AsyncWebSocket":
        parsed = urlsplit(url)
        if parsed.scheme not in ("ws", "wss"):
            raise ValueError("WebSocket URL 必须以 ws:// 或 wss:// 开头")
        host = parsed.hostname
        if not host:
            raise ValueError("WebSocket URL 缺少主机名")
        default_port = 443 if parsed.scheme == "wss" else 80
        port = parsed.port or default_port
        path = parsed.path or "/"
        if parsed.query:
            path += "?" + parsed.query

        if parsed.scheme == "wss":
            context = ssl_context or ssl.create_default_context()
        else:
            context = None

        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(
                    host,
                    port,
                    ssl=context,
                    server_hostname=host if context is not None else None,
                ),
                timeout=timeout,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            raise WebSocketError(f"无法连接火山识别服务 {host}:{port}: {exc}") from exc

        key = base64.b64encode(os.urandom(16)).decode("ascii")
        host_header = host if port == default_port else f"{host}:{port}"
        request_headers: dict[str, str] = {
            "Host": host_header,
            "Upgrade": "websocket",
            "Connection": "Upgrade",
            "Sec-WebSocket-Key": key,
            "Sec-WebSocket-Version": "13",
            "User-Agent": "rime-voice/0.1",
        }
        for name, value in (headers or {}).items():
            if value is None or value == "":
                continue
            lowered = name.lower()
            if lowered in ("host", "upgrade", "connection", "sec-websocket-key", "sec-websocket-version"):
                continue
            request_headers[name] = str(value)

        lines = [f"GET {path} HTTP/1.1"]
        lines.extend(f"{name}: {value}" for name, value in request_headers.items())
        request = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8")

        try:
            writer.write(request)
            await asyncio.wait_for(writer.drain(), timeout=timeout)
            raw = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=timeout)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError) as exc:
            writer.close()
            raise WebSocketError(f"WebSocket 握手失败: {exc}") from exc

        response_lines = raw.decode("iso-8859-1").split("\r\n")
        status_parts = response_lines[0].split(" ", 2)
        try:
            status = int(status_parts[1])
        except (IndexError, ValueError):
            writer.close()
            raise WebSocketError("WebSocket 握手响应格式异常")
        response_headers: dict[str, str] = {}
        for line in response_lines[1:]:
            if not line or ":" not in line:
                continue
            k, v = line.split(":", 1)
            response_headers[k.strip().lower()] = v.strip()

        if status != 101:
            # Try to read a small error body for diagnostics.
            body = b""
            try:
                length = int(response_headers.get("content-length", "0"))
                if 0 < length <= 65536:
                    body = await asyncio.wait_for(reader.readexactly(length), timeout=2.0)
                else:
                    body = await asyncio.wait_for(reader.read(4096), timeout=0.5)
            except Exception:
                pass
            writer.close()
            try:
                await writer.wait_closed()
            except Exception:
                pass
            raise WebSocketHandshakeError(
                status,
                response_headers,
                body.decode("utf-8", "replace")[:1000],
            )

        accept = response_headers.get("sec-websocket-accept", "")
        expected = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")
        if accept != expected:
            writer.close()
            raise WebSocketError("WebSocket 握手失败: Sec-WebSocket-Accept 不匹配")

        return cls(reader, writer, response_headers)

    async def _read_exact(self, n: int) -> bytes:
        try:
            return await self._reader.readexactly(n)
        except asyncio.IncompleteReadError as exc:
            raise WebSocketClosed(1006, "连接中断") from exc
        except ConnectionError as exc:
            raise WebSocketClosed(1006, str(exc)) from exc

    async def _send_frame(self, opcode: int, payload: bytes) -> None:
        if self._closed:
            raise WebSocketClosed(1000, "already closed")
        header = bytearray([0x80 | (opcode & 0x0F)])
        length = len(payload)
        if length < 126:
            header.append(0x80 | length)
        elif length < 65536:
            header.append(0x80 | 126)
            header += struct.pack(">H", length)
        else:
            header.append(0x80 | 127)
            header += struct.pack(">Q", length)
        mask = os.urandom(4)
        header += mask
        masked = bytearray(payload)
        for i in range(len(masked)):
            masked[i] ^= mask[i & 3]
        try:
            self._writer.write(bytes(header) + bytes(masked))
            await self._writer.drain()
        except (ConnectionError, OSError) as exc:
            raise WebSocketClosed(1006, str(exc)) from exc

    async def send(self, data: bytes) -> None:
        await self._send_frame(0x2, data)

    async def recv(self) -> bytes:
        fragments = bytearray()
        message_opcode = 0
        while True:
            head = await self._read_exact(2)
            fin = bool(head[0] & 0x80)
            opcode = head[0] & 0x0F
            masked = bool(head[1] & 0x80)
            length = head[1] & 0x7F
            if length == 126:
                length = struct.unpack(">H", await self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", await self._read_exact(8))[0]
            if length > MAX_MESSAGE_SIZE:
                raise WebSocketError(f"服务端消息过大: {length}")
            mask = await self._read_exact(4) if masked else None
            payload = await self._read_exact(length) if length else b""
            if mask:
                payload = bytes(b ^ mask[i & 3] for i, b in enumerate(payload))

            if opcode == 0x9:  # ping
                await self._send_frame(0xA, payload)
                continue
            if opcode == 0xA:  # pong
                continue
            if opcode == 0x8:  # close
                code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else 1000
                reason = payload[2:].decode("utf-8", "replace") if len(payload) > 2 else ""
                raise WebSocketClosed(code, reason)
            if opcode in (0x1, 0x2):
                message_opcode = opcode
                fragments = bytearray(payload)
            elif opcode == 0x0:
                if message_opcode == 0:
                    raise WebSocketError("收到意外的 continuation 帧")
                fragments.extend(payload)
            else:
                raise WebSocketError(f"收到未知 WebSocket opcode {opcode}")
            if len(fragments) > MAX_MESSAGE_SIZE:
                raise WebSocketError("WebSocket 消息过大")
            if fin:
                return bytes(fragments)

    async def close(self, code: int = 1000) -> None:
        if self._closed:
            return
        try:
            await asyncio.wait_for(self._send_frame(0x8, struct.pack(">H", code)), timeout=1.0)
        except Exception:
            pass
        self._closed = True
        try:
            self._writer.close()
            await asyncio.wait_for(self._writer.wait_closed(), timeout=2.0)
        except Exception:
            pass
