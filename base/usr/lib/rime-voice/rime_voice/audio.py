"""Microphone capture via PipeWire / PulseAudio / ALSA command line tools."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import subprocess
import threading
import time
from pathlib import Path

SAMPLE_RATE = 16000
BITS = 16
CHANNELS = 1
CHUNK_MS = 100
CHUNK_BYTES = SAMPLE_RATE * (BITS // 8) * CHANNELS * CHUNK_MS // 1000  # 3200


class AudioError(Exception):
    pass


def _which(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    for directory in ("/usr/bin", "/usr/local/bin", "/bin"):
        candidate = Path(directory) / name
        if candidate.exists():
            return str(candidate)
    return None


def _candidate_commands(cfg) -> list[tuple[str, list[str]]]:
    if cfg.audio_command.strip():
        return [("custom", shlex.split(cfg.audio_command))]

    target = (cfg.audio_target or "").strip()
    candidates: list[tuple[str, list[str]]] = []

    pw = _which("pw-record")
    if pw:
        cmd = [pw, "--rate", str(SAMPLE_RATE), "--channels", str(CHANNELS),
               "--format", "s16", "--latency", "40ms"]
        if target:
            cmd += ["--target", target]
        cmd += ["-"]
        candidates.append(("pw-record", cmd))

    parecord = _which("parecord")
    if parecord:
        cmd = [parecord, "--format=s16le", f"--rate={SAMPLE_RATE}",
               f"--channels={CHANNELS}", "--raw", "--latency-msec=50"]
        if target:
            cmd += [f"--device={target}"]
        candidates.append(("parecord", cmd))

    arecord = _which("arecord")
    if arecord:
        cmd = [arecord, "-q", "-t", "raw", "-f", "S16_LE",
               "-r", str(SAMPLE_RATE), "-c", str(CHANNELS),
               "-D", target or "default"]
        candidates.append(("arecord", cmd))

    if not candidates:
        raise AudioError("没有找到录音工具（需要 pw-record、parecord 或 arecord 之一）")
    return candidates


class AudioCapture:
    """Starts a capture process and exposes raw s16le 16k mono chunks."""

    def __init__(self, cfg):
        self.cfg = cfg
        self.proc: subprocess.Popen[bytes] | None = None
        self._queue: asyncio.Queue[bytes | None] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._threads: list[threading.Thread] = []
        self._stopped = threading.Event()
        self._stderr = bytearray()
        self._stderr_lock = threading.Lock()
        self.backend = ""

    def _stderr_reader(self) -> None:
        proc = self.proc
        if proc is None or proc.stderr is None:
            return
        try:
            while True:
                line = proc.stderr.readline()
                if not line:
                    break
                with self._stderr_lock:
                    self._stderr.extend(line)
                    if len(self._stderr) > 16384:
                        del self._stderr[: len(self._stderr) - 8192]
        except (OSError, ValueError):
            pass

    def _stdout_reader(self) -> None:
        proc = self.proc
        if proc is None or proc.stdout is None:
            return
        fd = proc.stdout.fileno()
        try:
            while True:
                data = os.read(fd, 4096)
                if not data:
                    break
                loop = self._loop
                queue = self._queue
                if loop is not None and queue is not None:
                    try:
                        loop.call_soon_threadsafe(queue.put_nowait, data)
                    except RuntimeError:
                        break
        except OSError:
            pass
        finally:
            loop = self._loop
            queue = self._queue
            if loop is not None and queue is not None:
                try:
                    loop.call_soon_threadsafe(queue.put_nowait, None)
                except RuntimeError:
                    pass

    def start(self, loop: asyncio.AbstractEventLoop) -> None:
        if self.proc is not None:
            return
        self._loop = loop
        self._queue = asyncio.Queue(maxsize=100)
        candidates = _candidate_commands(self.cfg)
        errors: list[str] = []
        for name, cmd in candidates:
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    bufsize=0,
                )
            except OSError as exc:
                errors.append(f"{name}: {exc}")
                continue
            # Give the backend a brief moment to fail (e.g. no server / bad device).
            time.sleep(0.08)
            if proc.poll() is not None:
                try:
                    err = proc.stderr.read().decode("utf-8", "replace").strip() if proc.stderr else ""
                except Exception:
                    err = ""
                errors.append(f"{name}: 退出码 {proc.returncode} {err}".strip())
                try:
                    proc.stdout.close()  # type: ignore[union-attr]
                    proc.stderr.close()  # type: ignore[union-attr]
                except Exception:
                    pass
                continue
            self.proc = proc
            self.backend = name
            stderr_thread = threading.Thread(target=self._stderr_reader, daemon=True)
            stderr_thread.start()
            self._threads.append(stderr_thread)
            stdout_thread = threading.Thread(target=self._stdout_reader, daemon=True)
            stdout_thread.start()
            self._threads.append(stdout_thread)
            return
        raise AudioError("无法启动麦克风录音: " + "; ".join(errors))

    async def chunks(self):
        if self._queue is None:
            raise AudioError("录音尚未启动")
        while True:
            data = await self._queue.get()
            if data is None:
                break
            yield data

    async def next_chunk(self, timeout: float | None = None) -> bytes | None:
        if self._queue is None:
            raise AudioError("录音尚未启动")
        if timeout is None:
            return await self._queue.get()
        return await asyncio.wait_for(self._queue.get(), timeout=timeout)

    def error_text(self) -> str:
        with self._stderr_lock:
            return bytes(self._stderr).decode("utf-8", "replace").strip()

    def stop(self) -> None:
        self._stopped.set()
        proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            proc.terminate()
        except OSError:
            return
        try:
            proc.wait(timeout=1.0)
        except subprocess.TimeoutExpired:
            try:
                proc.kill()
                proc.wait(timeout=1.0)
            except (OSError, subprocess.TimeoutExpired):
                pass

    def check_after_end(self) -> None:
        """Called after the chunk stream ended normally by EOF."""
        if self._stopped.is_set() or self.proc is None:
            return
        code = self.proc.poll()
        if code not in (None, 0):
            message = self.error_text()
            raise AudioError(f"麦克风录音异常退出 (exit {code}): {message}" if message else f"麦克风录音异常退出 (exit {code})")

    def close(self) -> None:
        self.stop()
        proc = self.proc
        if proc is not None:
            for stream in (proc.stdout, proc.stderr, proc.stdin):
                try:
                    if stream is not None:
                        stream.close()
                except Exception:
                    pass
            try:
                proc.wait(timeout=0.5)
            except Exception:
                pass
        for thread in self._threads:
            thread.join(timeout=0.3)
        self._threads.clear()
