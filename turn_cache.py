"""Private, bounded reuse of validated cast WAVs for one episode."""

from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import wave

SCHEMA = 1
MAX_ENTRIES = 1024
MAX_BYTES = 128 * 1024 * 1024
MAX_WAV_BYTES = 12 * 1024 * 1024
MAX_MANIFEST_BYTES = 64 * 1024
MAX_RUNTIME_FILES = 128
MAX_RUNTIME_FILE_BYTES = 8 * 1024**3
MAX_RUNTIME_BYTES = 16 * 1024**3
DIGEST = re.compile(r"[a-f0-9]{64}")
DIGEST_BYTES = 32


def _identity(value) -> str:
    payload = json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("ascii")).hexdigest()


def is_digest(value) -> bool:
    return isinstance(value, str) and DIGEST.fullmatch(value) is not None


@contextmanager
def _open_regular(path: Path, limit: int, *, private: bool = False):
    flags = os.O_RDONLY | os.O_NONBLOCK
    if private:
        flags |= os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
            raise ValueError("expected a bounded regular file")
        if private and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
            raise ValueError("expected a private file")
        yield stream, info


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate manifest key")
        result[key] = value
    return result


def _file_snapshot(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _runtime_file(path, expected, limit):
    path = Path(path)
    with _open_regular(path, limit) as (stream, before):
        digest = hashlib.sha256()
        remaining = before.st_size
        while remaining:
            chunk = stream.read(min(remaining, 1024 * 1024))
            if not chunk:
                break
            digest.update(chunk)
            remaining -= len(chunk)
        if (remaining or stream.read(1) or digest.hexdigest() != expected
                or _file_snapshot(path.stat()) != _file_snapshot(before)):
            raise ValueError("voice runtime manifest does not match installed files")
    return before.st_size


def runtime_fingerprint(manifest_path: str | Path, command: list[str], voices=()) -> str:
    """Check the pinned runtime assets and bind the cache namespace to the worker command."""
    try:
        with _open_regular(Path(manifest_path), MAX_MANIFEST_BYTES) as (stream, _):
            raw = stream.read(MAX_MANIFEST_BYTES + 1)
        if len(raw) > MAX_MANIFEST_BYTES:
            raise ValueError("voice runtime manifest exceeds its size limit")
        manifest = json.loads(raw, object_pairs_hook=_unique_keys)
        files = manifest.get("files") if isinstance(manifest, dict) else None
        if (not isinstance(files, dict) or set(manifest) != {"files"}
                or not 1 <= len(files) <= MAX_RUNTIME_FILES
                or any(not Path(path).is_absolute() or "\0" in path or not is_digest(sha)
                       for path, sha in files.items())):
            raise ValueError("invalid voice runtime manifest")
        executable = shutil.which(command[0])
        if executable is None:
            raise ValueError("voice worker executable is missing")
        launcher = Path(executable).resolve(strict=True)
        targets = {Path(path).resolve(strict=True) for path in files}
        required = {launcher}
        bundled_worker = Path(__file__).with_name("local_voices.py").resolve()
        config_path = None
        if launcher.name.startswith("python"):
            operands = [arg for arg in command[1:] if not arg.startswith("-")]
            if not operands or any(arg in {"-c", "-m"} for arg in command[1:]):
                raise ValueError("voice reuse requires a pinned Python script")
            script = Path(operands[0])
            if not script.is_absolute() or script.suffix != ".py":
                raise ValueError("voice reuse requires an absolute Python script path")
            script = script.resolve(strict=True)
            required.add(script)
            if script == bundled_worker:
                if len(operands) != 2 or not Path(operands[1]).is_absolute():
                    raise ValueError("voice reuse requires an absolute voice asset config path")
                config_path = Path(operands[1])
                required.add(config_path.resolve(strict=True))
        if not required <= targets:
            raise ValueError("the voice renderer executable, script and config must be pinned")
        remaining = MAX_RUNTIME_BYTES
        for path, expected in sorted(files.items()):
            remaining -= _runtime_file(path, expected, min(remaining, MAX_RUNTIME_FILE_BYTES))
        if config_path is not None:
            from local_voices import runtime_asset_paths

            if not {path.resolve(strict=True) for path in runtime_asset_paths(config_path, voices)} <= targets:
                raise ValueError("all configured voice models and tools must be pinned")
    except (OSError, ValueError, RecursionError) as exc:
        raise ValueError("voice runtime manifest could not be verified") from exc
    return _identity([SCHEMA, command, str(launcher), files])


def _usable_wave(wav: bytes) -> bool:
    from audio import SR, speech_bounds
    import numpy as np

    if (wav[:4] != b"RIFF" or int.from_bytes(wav[4:8], "little") != len(wav) - 8):
        return False
    offset = 12
    while offset + 8 <= len(wav):
        chunk, size = struct.unpack_from("<4sI", wav, offset)
        offset += 8
        if chunk == b"fmt ":
            break
        offset += size + size % 2
    else:
        return False
    if size < 16 or offset + size > len(wav):
        return False
    _format, channels, rate, byte_rate, block_size, bits = struct.unpack_from("<HHIIHH", wav, offset)
    if (channels, rate, byte_rate, block_size, bits) != (1, SR, SR * 2, 2, 16):
        return False
    try:
        with wave.open(io.BytesIO(wav), "rb") as source:
            if (source.getnchannels(), source.getsampwidth(), source.getframerate(),
                    source.getcomptype()) != (1, 2, SR, "NONE"):
                return False
            frames = source.readframes(source.getnframes())
            if len(frames) != source.getnframes() * 2 or source.readframes(1):
                return False
    except (EOFError, wave.Error):
        return False
    samples = np.frombuffer(frames, dtype="<i2").astype(np.float32) / 32768
    start, end = speech_bounds(samples)
    return end - start >= SR // 20


def _entry_digest(key: str, wav: bytes) -> bytes:
    digest = hashlib.sha256(bytes.fromhex(key))
    digest.update(wav)
    return digest.digest()


def _cached_wave(path: Path) -> bytes | None:
    try:
        limit = MAX_WAV_BYTES + DIGEST_BYTES
        with _open_regular(path, limit, private=True) as (stream, _):
            entry = stream.read(limit + 1)
    except (OSError, ValueError):
        return None
    checksum, wav = entry[:DIGEST_BYTES], entry[DIGEST_BYTES:]
    if len(wav) <= MAX_WAV_BYTES and _entry_digest(path.name, wav) == checksum and _usable_wave(wav):
        return wav
    return None


class TurnCache:
    def __init__(self, root: Path, runtime_digest: str):
        if not is_digest(runtime_digest):
            raise ValueError("invalid voice runtime SHA-256")
        self.root = root
        self.runtime_digest = runtime_digest

    def verify_runtime(self, manifest_path: Path | None, command: list[str], voices, check_cancelled):
        if manifest_path is None:
            raise ValueError("cast turn reuse requires a voice runtime manifest")
        check_cancelled()
        if runtime_fingerprint(manifest_path, command, voices) != self.runtime_digest:
            raise ValueError("voice runtime SHA-256 does not match the verified manifest")
        check_cancelled()

    def key(self, voice: str, text: str) -> str:
        return _identity([SCHEMA, self.runtime_digest, voice, text])

    def _private_root(self) -> bool:
        info = self.root.lstat()
        return (stat.S_ISDIR(info.st_mode) and info.st_uid == os.geteuid()
                and not info.st_mode & 0o077)

    def restore(self, key: str, target: Path) -> bool:
        try:
            if self._private_root() and (wav := _cached_wave(self.root / key)) is not None:
                target.write_bytes(wav)
                return True
        except OSError:
            pass
        return False

    @contextmanager
    def _write_lock(self):
        self.root.mkdir(mode=0o700, exist_ok=True)
        if not self._private_root():
            raise PermissionError("expected a private turn cache directory")
        lock = self.root / ".lock"
        flags = os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        with os.fdopen(os.open(lock, flags, 0o600), "wb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                    or info.st_mode & 0o077):
                raise PermissionError("expected a private turn cache lock")
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
            yield

    def save(self, clips: list[tuple[str, Path]], check_cancelled):
        if not clips:
            return
        # These files are an optimization. A local filesystem failure leaves the MP3 usable.
        try:
            with self._write_lock():
                self._save_locked(clips, check_cancelled)
        except OSError:
            pass

    def _save_locked(self, clips, check_cancelled):
        entries = {}
        total = 0
        for path in self.root.iterdir():
            if is_digest(path.name):
                size = path.lstat().st_size
                entries[path.name] = size
                total += size
        staging = self.root / ".pending"
        staging.unlink(missing_ok=True)
        for key, source in clips:
            check_cancelled()
            entry = self.root / key
            if key in entries:
                if _cached_wave(entry) is not None:
                    continue
                try:
                    entry.unlink()
                except OSError:
                    continue
                total -= entries.pop(key)
            if len(entries) >= MAX_ENTRIES:
                continue
            try:
                with _open_regular(source, MAX_WAV_BYTES) as (stream, info):
                    available = min(MAX_WAV_BYTES, MAX_BYTES - total - DIGEST_BYTES)
                    if not 0 < info.st_size <= available:
                        continue
                    wav = stream.read(available + 1)
            except (OSError, ValueError):
                continue
            if len(wav) > available or not _usable_wave(wav):
                continue
            fd = os.open(staging, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb") as stream:
                    stream.write(_entry_digest(key, wav))
                    stream.write(wav)
                os.link(staging, entry)
            finally:
                staging.unlink(missing_ok=True)
            size = len(wav) + DIGEST_BYTES
            entries[key] = size
            total += size
