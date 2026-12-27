"""Volcengine Doubao streaming ASR binary protocol (v3 / Seed ASR 2.0).

Frame layout (all integers big-endian):
  header (4 bytes) | [sequence (4 bytes)] | payload size (4 bytes) | payload

Header bytes:
  0: protocol version << 4 | header size (in 4-byte words)
  1: message type << 4 | message-type-specific flags
  2: serialization << 4 | compression
  3: reserved
"""

from __future__ import annotations

import gzip
import json
import struct
from dataclasses import dataclass
from typing import Any

PROTOCOL_VERSION = 1
HEADER_SIZE_WORDS = 1
HEADER_SIZE = 4

MSG_FULL_CLIENT_REQUEST = 0b0001
MSG_AUDIO_ONLY_REQUEST = 0b0010
MSG_FULL_SERVER_RESPONSE = 0b1001
MSG_SERVER_ERROR_RESPONSE = 0b1111

FLAG_NO_SEQUENCE = 0b0000
FLAG_POS_SEQUENCE = 0b0001
FLAG_NEG_SEQUENCE = 0b0010
FLAG_NEG_WITH_SEQUENCE = 0b0011

SERIAL_NONE = 0b0000
SERIAL_JSON = 0b0001

COMP_NONE = 0b0000
COMP_GZIP = 0b0001

SUCCESS_CODES = {0, 20000000}


class ProtocolError(Exception):
    pass


class ASRServerError(Exception):
    def __init__(self, code: int, message: str):
        self.code = code
        self.message = message
        super().__init__(f"ASR 服务返回错误 {code}: {message}")


def _header(msg_type: int, flags: int, serialization: int, compression: int) -> bytes:
    return bytes(
        [
            (PROTOCOL_VERSION << 4) | HEADER_SIZE_WORDS,
            (msg_type << 4) | (flags & 0x0F),
            (serialization << 4) | (compression & 0x0F),
            0,
        ]
    )


def full_client_request(payload: dict[str, Any], seq: int = 1) -> bytes:
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    compressed = gzip.compress(raw)
    return (
        _header(MSG_FULL_CLIENT_REQUEST, FLAG_POS_SEQUENCE, SERIAL_JSON, COMP_GZIP)
        + struct.pack(">i", seq)
        + struct.pack(">I", len(compressed))
        + compressed
    )


def audio_request(seq: int, pcm: bytes, *, last: bool = False) -> bytes:
    """Build an audio-only request.

    The final packet uses NEG_WITH_SEQUENCE with the negative sequence number,
    per the official SAUC protocol. seq must be a positive positive-sequence id.
    """
    compressed = gzip.compress(pcm)
    if last:
        flags = FLAG_NEG_WITH_SEQUENCE
        wire_seq = -abs(seq)
    else:
        flags = FLAG_POS_SEQUENCE
        wire_seq = abs(seq)
    return (
        _header(MSG_AUDIO_ONLY_REQUEST, flags, SERIAL_NONE, COMP_GZIP)
        + struct.pack(">i", wire_seq)
        + struct.pack(">I", len(compressed))
        + compressed
    )


@dataclass
class ServerMessage:
    msg_type: int
    flags: int
    sequence: int | None
    event: int | None
    is_last: bool
    code: int
    payload: dict[str, Any] | None
    raw_payload: bytes


def parse_server_message(message: bytes | str) -> ServerMessage:
    if isinstance(message, str):
        message = message.encode("latin-1")
    if len(message) < 4:
        raise ProtocolError("服务端消息太短")

    header_size = (message[0] & 0x0F) * 4
    if header_size < 4 or len(message) < header_size:
        raise ProtocolError("服务端消息 header 长度非法")
    msg_type = (message[1] >> 4) & 0x0F
    flags = message[1] & 0x0F
    serialization = (message[2] >> 4) & 0x0F
    compression = message[2] & 0x0F
    pos = header_size

    def take(n: int, what: str) -> bytes:
        nonlocal pos
        if pos + n > len(message):
            raise ProtocolError(f"服务端消息缺少{what}")
        value = message[pos : pos + n]
        pos += n
        return value

    sequence: int | None = None
    event: int | None = None
    if flags & FLAG_POS_SEQUENCE:
        sequence = struct.unpack(">i", take(4, " sequence"))[0]
    if flags & FLAG_NEG_SEQUENCE:
        is_last = True
    else:
        is_last = False
    if flags & 0x04:
        event = struct.unpack(">i", take(4, " event"))[0]

    code = 0
    if msg_type == MSG_FULL_SERVER_RESPONSE:
        size = struct.unpack(">I", take(4, " payload size"))[0]
        body = take(size, " payload")
    elif msg_type == MSG_SERVER_ERROR_RESPONSE:
        code = struct.unpack(">i", take(4, " error code"))[0]
        size = struct.unpack(">I", take(4, " error payload size"))[0]
        body = take(size, " error payload")
    else:
        # Unknown/unsupported message type: keep the rest as opaque body.
        size = struct.unpack(">I", take(4, " payload size"))[0]
        body = take(size, " payload")

    if compression == COMP_GZIP and body:
        try:
            body = gzip.decompress(body)
        except OSError as exc:
            raise ProtocolError(f"gzip 解压失败: {exc}") from exc

    payload: dict[str, Any] | None = None
    if body:
        if serialization == SERIAL_JSON:
            try:
                decoded = json.loads(body.decode("utf-8"))
            except ValueError as exc:
                raise ProtocolError(f"服务端 JSON 解析失败: {exc}") from exc
            if isinstance(decoded, dict):
                payload = decoded
        else:
            # Error frames may be JSON even if the serialization hints differ.
            try:
                decoded = json.loads(body.decode("utf-8"))
                if isinstance(decoded, dict):
                    payload = decoded
            except (ValueError, UnicodeDecodeError):
                payload = None

    if msg_type == MSG_SERVER_ERROR_RESPONSE:
        text = ""
        if payload is not None:
            text = str(payload.get("message") or payload.get("error") or payload)
        else:
            try:
                text = body.decode("utf-8", "replace")
            except Exception:
                text = ""
        raise ASRServerError(code, text.strip() or "未知错误")

    if msg_type != MSG_FULL_SERVER_RESPONSE:
        raise ProtocolError(f"未知的服务端消息类型 {msg_type}")

    return ServerMessage(
        msg_type=msg_type,
        flags=flags,
        sequence=sequence,
        event=event,
        is_last=is_last,
        code=code,
        payload=payload,
        raw_payload=body,
    )


def extract_text(payload: dict[str, Any] | None) -> str:
    """Extract the transcript text from a full server response payload."""
    if not isinstance(payload, dict):
        return ""

    # Payload may carry a business code in some variants.
    code = payload.get("code")
    if isinstance(code, int) and code not in SUCCESS_CODES:
        raise ASRServerError(code, str(payload.get("message") or payload.get("msg") or ""))

    result = payload.get("result")
    candidates: list[Any] = []
    if isinstance(result, dict):
        candidates.append(result.get("text"))
        utterances = result.get("utterances")
        if isinstance(utterances, list):
            text = "".join(
                str(item.get("text", ""))
                for item in utterances
                if isinstance(item, dict) and item.get("text")
            )
            candidates.append(text)
    elif isinstance(result, list):
        parts: list[str] = []
        for item in result:
            if isinstance(item, dict):
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        candidates.append("".join(parts))
    elif isinstance(result, str):
        candidates.append(result)

    # Older payload_msg wrapper, kept as a compatibility fallback.
    payload_msg = payload.get("payload_msg")
    if isinstance(payload_msg, dict):
        candidates.append(extract_text(payload_msg))
    elif isinstance(payload_msg, str):
        candidates.append(payload_msg)

    for value in candidates:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return ""
