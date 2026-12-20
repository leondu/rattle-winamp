#!/usr/bin/env python3
"""Zero-dependency HTTP server for the Rattle-Winamp 2.x Web Player Demo.

Backed 100% by the real compiled Rattle binary (`build/rattle-winamp-o3-stripped`
or `build/rattle-winamp-o3`). Uses only Python 3 standard library modules.
Hardened for public internet deployment behind an nginx subpath reverse proxy.
"""

import argparse
import atexit
import base64
import binascii
from collections import OrderedDict, deque
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import ipaddress
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import uuid
import wave

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEMO_DIR = os.path.join(ROOT_DIR, "demo")
TRACKS_DIR = os.path.join(DEMO_DIR, "tracks")
BUILD_DIR = os.path.join(ROOT_DIR, "build")
MEASURE_BIN = os.path.join(ROOT_DIR, "bench", "measure")
INDEX_HTML = os.path.join(DEMO_DIR, "index.html")

# Public-deployment limits
MAX_UPLOAD_BYTES = 5 * 1024 * 1024          # 5 MiB max per uploaded WAV
MAX_JSON_BODY_BYTES = 7 * 1024 * 1024       # 7 MiB max JSON body (covers 5 MiB base64 + metadata)
MAX_DRAIN_BYTES = 16 * 1024 * 1024          # Drain up to 16 MiB before returning 413 so clients read cleanly
MAX_DURATION_SECS = 120.0                   # 120 s max WAV duration

RATE_LIMIT_MAX_REQUESTS = 30                # Max POST /api/render + /api/upload per window per IP
RATE_LIMIT_WINDOW_SECS = 60.0               # 1-minute sliding window
RATE_LIMIT_MAX_IPS = 4096                   # Upper bound on tracked IPs in memory

MAX_CONCURRENT_RENDERS = 4                  # Bounded concurrency around rattle subprocess
RENDER_QUEUE_TIMEOUT_SECS = 2.0             # Short semaphore wait before 503
SUBPROCESS_TIMEOUT_SECS = 5.0               # Strict 5s timeout on rattle / bench/measure

MAX_RENDER_CACHE = 24
MAX_RENDER_CACHE_BYTES = 64 * 1024 * 1024
MAX_UPLOAD_CACHE = 8
MAX_UPLOAD_CACHE_BYTES = 32 * 1024 * 1024

SAFE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
MEASURE_RSS_RE = re.compile(r"max_rss=(\d+)KB\s*\(([0-9.]+)MB\)")

# Kernel preset band values (matching src/eq.rt + Classic Winamp Classical curve)
PRESET_BANDS = {
    "flat": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "rock": [4.8, 2.8, -3.4, -4.8, -2.2, 2.4, 5.4, 6.8, 6.8, 6.8],
    "bass": [6.0, 5.0, 4.0, 2.0, 0.0, -1.0, -1.5, -1.5, -1.0, 0.0],
    "vocal": [-2.0, -2.5, -1.5, 1.5, 4.0, 5.0, 3.5, 1.0, -1.0, -2.0],
    "classic": [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, -4.5, -4.5, -4.5, -6.0],
    "pop": [-1.2, 2.8, 4.4, 4.8, 3.2, -0.6, -1.4, -1.4, -1.0, -1.0],
    "club": [0.0, 0.0, 4.5, 3.5, 3.5, 3.5, 2.0, 0.0, 0.0, 0.0],
    "jazz": [3.0, 2.0, 1.0, 2.0, -1.5, -1.5, 0.0, 1.5, 2.5, 3.5],
}

KERNEL_PRESET_NAMES = {"flat", "rock", "bass", "pop", "vocal", "club", "jazz"}

DEMO_TRACK_META = [
    {
        "id": "01_neon_drive",
        "filename": "01_neon_drive.wav",
        "title": "Neon Drive (Synthwave 128 BPM)",
        "artist": "Rattle Synth",
    },
    {
        "id": "02_sub_pulse",
        "filename": "02_sub_pulse.wav",
        "title": "Sub Pulse (Electro Bass 133 BPM)",
        "artist": "Rattle Synth",
    },
    {
        "id": "03_velvet_rhodes",
        "filename": "03_velvet_rhodes.wav",
        "title": "Velvet Rhodes (Lo-Fi Piano 80 BPM)",
        "artist": "Rattle Synth",
    },
]


class ValidationError(Exception):
    """Client sent invalid input (HTTP 400)."""


class PayloadTooLargeError(Exception):
    """Client upload or request body exceeds size cap (HTTP 413)."""


class RenderBusyError(Exception):
    """Concurrency semaphore exhausted (HTTP 503)."""


class RenderTimeoutError(Exception):
    """Rattle subprocess exceeded timeout (HTTP 504)."""


class RenderFailedError(Exception):
    """Rattle subprocess failed (HTTP 500, sanitized message)."""


class RateLimiter:
    """Thread-safe, memory-bounded sliding-window per-IP rate limiter."""

    def __init__(
        self,
        max_requests: int = RATE_LIMIT_MAX_REQUESTS,
        window_secs: float = RATE_LIMIT_WINDOW_SECS,
        max_ips: int = RATE_LIMIT_MAX_IPS,
    ) -> None:
        self.max_requests = max_requests
        self.window_secs = window_secs
        self.max_ips = max_ips
        self._lock = threading.Lock()
        self._buckets: OrderedDict[str, deque[float]] = OrderedDict()

    def allow(self, ip: str) -> tuple[bool, int]:
        """Record a request if allowed. Returns (allowed, retry_after_secs)."""
        now = time.monotonic()
        cutoff = now - self.window_secs
        with self._lock:
            dq = self._buckets.get(ip)
            if dq is not None:
                while dq and dq[0] <= cutoff:
                    dq.popleft()
                self._buckets.move_to_end(ip)
            else:
                if len(self._buckets) >= self.max_ips:
                    self._evict_locked(cutoff)
                dq = deque()
                self._buckets[ip] = dq

            if len(dq) >= self.max_requests:
                retry_after = max(1, int(math.ceil(self.window_secs - (now - dq[0]))))
                return False, retry_after

            dq.append(now)
            return True, 0

    def _evict_locked(self, cutoff: float) -> None:
        # First drop up to 64 oldest expired buckets, then evict LRU if still full
        expired = []
        checked = 0
        for key, dq in self._buckets.items():
            checked += 1
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if not dq:
                expired.append(key)
            if checked >= 64 and len(self._buckets) - len(expired) < self.max_ips:
                break
        for key in expired:
            del self._buckets[key]
        while len(self._buckets) >= self.max_ips:
            self._buckets.popitem(last=False)


def _is_loopback(addr: str) -> bool:
    try:
        ip = ipaddress.ip_address(addr)
        if getattr(ip, "ipv4_mapped", None) is not None:
            return ip.ipv4_mapped.is_loopback
        return ip.is_loopback
    except ValueError:
        return False


def _parse_ip(raw: str | None) -> str | None:
    if not raw:
        return None
    candidate = raw.strip()
    if not candidate or len(candidate) > 64:
        return None
    try:
        return str(ipaddress.ip_address(candidate))
    except ValueError:
        return None


def get_client_ip(peer_addr: str, headers) -> str:
    """Resolve client IP: trust proxy headers ONLY when direct peer is localhost."""
    if _is_loopback(peer_addr):
        real_ip = _parse_ip(headers.get("X-Real-IP"))
        if real_ip:
            return real_ip
        xff = headers.get("X-Forwarded-For", "")
        if xff:
            first = xff.split(",", 1)[0]
            xff_ip = _parse_ip(first)
            if xff_ip:
                return xff_ip
    return peer_addr


def find_rattle_binary() -> str:
    candidates = [
        os.path.join(BUILD_DIR, "rattle-winamp-o3-stripped"),
        os.path.join(BUILD_DIR, "rattle-winamp-o3"),
        os.path.join(BUILD_DIR, "rattle-winamp-dev"),
    ]
    for c in candidates:
        if os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise FileNotFoundError(
        "Compiled Rattle binary not found in build/. Run ./scripts/build.sh first."
    )


def probe_measure_binary(rattle_bin: str) -> bool:
    """Verify bench/measure exists and actually executes cleanly on this host."""
    if not (os.path.isfile(MEASURE_BIN) and os.access(MEASURE_BIN, os.X_OK)):
        return False
    try:
        proc = subprocess.run(
            [MEASURE_BIN, rattle_bin, "version"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=3.0,
        )
        return proc.returncode == 0 and bool(MEASURE_RSS_RE.search(proc.stderr))
    except Exception:
        return False


def inspect_wav(path: str, enforce_duration: bool = True) -> dict:
    try:
        file_size = os.path.getsize(path)
    except OSError as exc:
        raise ValidationError("Unable to read WAV file") from exc

    if file_size < 44:
        raise ValidationError("File too small to be a valid RIFF/WAVE file")

    try:
        with open(path, "rb") as f:
            hdr = f.read(12)
    except OSError as exc:
        raise ValidationError("Unable to read WAV header") from exc

    if len(hdr) < 12 or hdr[:4] != b"RIFF" or hdr[8:12] != b"WAVE":
        raise ValidationError("Not a valid RIFF/WAVE file")

    try:
        with wave.open(path, "rb") as wf:
            ch = wf.getnchannels()
            sw = wf.getsampwidth()
            sr = wf.getframerate()
            nframes = wf.getnframes()
            comp = wf.getcomptype()
    except (wave.Error, EOFError, OSError) as exc:
        raise ValidationError("Invalid or unsupported RIFF/WAVE file (only uncompressed 16-bit PCM WAV supported)") from exc

    if comp != "NONE":
        raise ValidationError("Unsupported WAV compression; only uncompressed 16-bit PCM is supported")
    if sw != 2:
        raise ValidationError(f"Unsupported bit depth ({sw * 8}-bit); only 16-bit PCM WAV is supported")
    if ch not in (1, 2):
        raise ValidationError(f"Unsupported channel count ({ch}); only mono or stereo WAV is supported")
    if sr <= 0 or sr > 384000:
        raise ValidationError("Invalid WAV sample rate")
    if nframes <= 0:
        raise ValidationError("WAV file contains 0 audio frames")

    min_expected_bytes = 44 + nframes * ch * sw
    if file_size < min_expected_bytes:
        raise ValidationError("Truncated or corrupted WAV data chunk")

    dur = nframes / float(sr)
    if enforce_duration and dur > MAX_DURATION_SECS:
        raise ValidationError(
            f"WAV duration ({dur:.1f}s) exceeds maximum allowed {int(MAX_DURATION_SECS)} seconds"
        )

    bitrate_kbps = int(round((sr * ch * 16) / 1000.0))
    return {
        "sample_rate": sr,
        "channels": ch,
        "bits_per_sample": 16,
        "frames": nframes,
        "duration_secs": round(dur, 4),
        "bitrate_kbps": bitrate_kbps,
        "size_bytes": file_size,
    }


def decode_base64_wav(b64_raw: str) -> bytes:
    if not isinstance(b64_raw, str) or not b64_raw:
        raise ValidationError("Empty base64 WAV payload")
    b64 = b64_raw
    if "," in b64 and b64.startswith("data:"):
        b64 = b64.split(",", 1)[1]
    # Check encoded length BEFORE decoding to avoid unnecessary allocation
    max_b64_len = ((MAX_UPLOAD_BYTES + 2) // 3) * 4 + 4
    if len(b64) > max_b64_len:
        raise PayloadTooLargeError(
            f"Uploaded WAV exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"
        )
    try:
        wav_bytes = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValidationError("Invalid base64 WAV data") from exc
    if len(wav_bytes) > MAX_UPLOAD_BYTES:
        raise PayloadTooLargeError(
            f"Uploaded WAV exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"
        )
    return wav_bytes


def _safe_remove(path: str | None) -> None:
    if not path:
        return
    try:
        os.remove(path)
    except OSError:
        pass


def _kill_process_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        try:
            proc.kill()
        except OSError:
            pass


class DemoState:
    def __init__(self) -> None:
        self.rattle_bin = find_rattle_binary()
        self.binary_name = os.path.basename(self.rattle_bin)
        self.binary_size_bytes = os.path.getsize(self.rattle_bin)
        self.binary_size_kib = round(self.binary_size_bytes / 1024.0, 1)
        self.has_measure = probe_measure_binary(self.rattle_bin)

        self.tmp_dir = tempfile.mkdtemp(prefix="rattle_winamp_demo_")
        atexit.register(self.cleanup)

        self.lock = threading.Lock()
        self.render_sem = threading.Semaphore(MAX_CONCURRENT_RENDERS)
        self.rate_limiter = RateLimiter()

        # Bounded caches: token/id -> {"path": str, "size_bytes": int, ...}
        self.render_cache: OrderedDict[str, dict] = OrderedDict()
        self.render_cache_bytes = 0
        self.upload_cache: OrderedDict[str, dict] = OrderedDict()
        self.upload_cache_bytes = 0

        self.tracks = self._load_demo_tracks()

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _load_demo_tracks(self) -> list[dict]:
        tracks = []
        for spec in DEMO_TRACK_META:
            path = os.path.join(TRACKS_DIR, spec["filename"])
            if not os.path.isfile(path):
                continue
            info = inspect_wav(path, enforce_duration=False)
            tracks.append({
                "id": spec["id"],
                "title": spec["title"],
                "artist": spec["artist"],
                "url": f"api/track/{spec['id']}.wav",
                "path": path,
                **info,
            })
        return tracks

    def get_track_path(self, track_id: str) -> tuple[str, dict] | None:
        if not SAFE_ID_RE.match(track_id):
            return None
        for tr in self.tracks:
            if tr["id"] == track_id:
                return tr["path"], tr
        with self.lock:
            up = self.upload_cache.get(track_id)
            if up and os.path.isfile(up["path"]):
                self.upload_cache.move_to_end(track_id)
                return up["path"], up
        return None

    def write_validated_temp_wav(self, raw_bytes: bytes, prefix: str = "tmp") -> tuple[str, dict]:
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise PayloadTooLargeError(
                f"Uploaded WAV exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit"
            )
        if len(raw_bytes) < 44:
            raise ValidationError("File too small to be a valid WAV (need >= 44 bytes)")
        if raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
            raise ValidationError("Not a valid RIFF/WAVE file")

        out_path = os.path.join(self.tmp_dir, f"{prefix}_{uuid.uuid4().hex[:12]}.wav")
        ok = False
        try:
            with open(out_path, "wb") as f:
                f.write(raw_bytes)
            info = inspect_wav(out_path, enforce_duration=True)
            ok = True
            return out_path, info
        finally:
            if not ok:
                _safe_remove(out_path)

    def store_upload(self, raw_bytes: bytes, filename: str) -> dict:
        out_path, info = self.write_validated_temp_wav(raw_bytes, prefix="upload")
        upload_id = "upload_" + uuid.uuid4().hex[:10]

        safe_name = os.path.basename(filename or "local_track.wav")
        safe_name = re.sub(r"[\r\n\t\x00-\x1f]", "", safe_name)
        title = os.path.splitext(safe_name)[0][:48] or "Local WAV"

        entry = {
            "id": upload_id,
            "title": f"{title} (Local)",
            "artist": "Local File",
            "url": f"api/track/{upload_id}.wav",
            "path": out_path,
            **info,
        }
        evicted_paths: list[str] = []
        with self.lock:
            self.upload_cache[upload_id] = entry
            self.upload_cache_bytes += info["size_bytes"]
            while (
                len(self.upload_cache) > MAX_UPLOAD_CACHE
                or (len(self.upload_cache) > 1 and self.upload_cache_bytes > MAX_UPLOAD_CACHE_BYTES)
            ):
                _, evicted = self.upload_cache.popitem(last=False)
                self.upload_cache_bytes = max(0, self.upload_cache_bytes - evicted.get("size_bytes", 0))
                evicted_paths.append(evicted["path"])
        for p in evicted_paths:
            _safe_remove(p)
        return entry

    def store_rendered(self, out_path: str) -> str:
        token = uuid.uuid4().hex[:14]
        size_bytes = os.path.getsize(out_path)
        evicted_paths: list[str] = []
        with self.lock:
            self.render_cache[token] = {"path": out_path, "size_bytes": size_bytes}
            self.render_cache_bytes += size_bytes
            while (
                len(self.render_cache) > MAX_RENDER_CACHE
                or (len(self.render_cache) > 1 and self.render_cache_bytes > MAX_RENDER_CACHE_BYTES)
            ):
                _, evicted = self.render_cache.popitem(last=False)
                self.render_cache_bytes = max(0, self.render_cache_bytes - evicted.get("size_bytes", 0))
                evicted_paths.append(evicted["path"])
        for p in evicted_paths:
            _safe_remove(p)
        return token

    def get_rendered_path(self, token: str) -> str | None:
        if not SAFE_ID_RE.match(token):
            return None
        with self.lock:
            item = self.render_cache.get(token)
            if item and os.path.isfile(item["path"]):
                self.render_cache.move_to_end(token)
                return item["path"]
        return None

    def _exec_with_measure(self, cmd: list[str]) -> tuple[int, str, str, float, str]:
        full_cmd = [MEASURE_BIN] + cmd
        proc = subprocess.Popen(
            full_cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        try:
            stdout_b, stderr_b = proc.communicate(timeout=SUBPROCESS_TIMEOUT_SECS)
        except subprocess.TimeoutExpired as exc:
            _kill_process_group(proc)
            try:
                proc.communicate(timeout=1.0)
            except Exception:
                pass
            raise RenderTimeoutError("Audio processing timed out (5s limit)") from exc

        stdout = stdout_b.decode("utf-8", errors="replace")
        stderr = stderr_b.decode("utf-8", errors="replace")
        peak_rss_mb = 0.0
        m = MEASURE_RSS_RE.search(stderr)
        if m:
            peak_rss_mb = round(int(m.group(1)) / 1024.0, 2)
        return proc.returncode, stdout, stderr, peak_rss_mb, "vfork+wait4"

    def _exec_with_wait4(self, cmd: list[str]) -> tuple[int, str, str, float, str]:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
        )
        out_chunks: list[bytes] = []
        err_chunks: list[bytes] = []
        timed_out = threading.Event()

        def _read(stream, sink):
            try:
                sink.append(stream.read())
            except Exception:
                pass

        def _on_timeout():
            timed_out.set()
            _kill_process_group(proc)

        t_out = threading.Thread(target=_read, args=(proc.stdout, out_chunks), daemon=True)
        t_err = threading.Thread(target=_read, args=(proc.stderr, err_chunks), daemon=True)
        timer = threading.Timer(SUBPROCESS_TIMEOUT_SECS, _on_timeout)
        t_out.start()
        t_err.start()
        timer.start()

        try:
            _, status, rusage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
        finally:
            timer.cancel()
            t_out.join(timeout=1.0)
            t_err.join(timeout=1.0)
            if proc.stdout:
                try:
                    proc.stdout.close()
                except OSError:
                    pass
            if proc.stderr:
                try:
                    proc.stderr.close()
                except OSError:
                    pass

        if timed_out.is_set():
            raise RenderTimeoutError("Audio processing timed out (5s limit)")

        stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
        stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
        # On Linux ru_maxrss is in KiB
        peak_rss_mb = round(rusage.ru_maxrss / 1024.0, 2)
        return proc.returncode, stdout, stderr, peak_rss_mb, "os.wait4"

    def run_rattle_render(
        self,
        in_wav: str,
        bands: list[float] | None,
        preset: str | None,
        preamp_db: float,
        fps: int,
    ) -> tuple[dict, str]:
        if not self.render_sem.acquire(timeout=RENDER_QUEUE_TIMEOUT_SECS):
            raise RenderBusyError("Audio engine is busy; please retry shortly")

        out_wav = os.path.join(self.tmp_dir, f"render_{uuid.uuid4().hex[:12]}.wav")
        committed = False
        try:
            cmd = [self.rattle_bin, "render", in_wav, out_wav]
            preset_norm = (preset or "").strip().lower()
            if bands is not None:
                bands_csv = ",".join(f"{max(-12.0, min(12.0, float(v))):.2f}" for v in bands)
                cmd.extend(["--bands", bands_csv])
            elif preset_norm in KERNEL_PRESET_NAMES:
                cmd.extend(["--preset", preset_norm])
            elif preset_norm in PRESET_BANDS:
                bands_csv = ",".join(f"{v:.2f}" for v in PRESET_BANDS[preset_norm])
                cmd.extend(["--bands", bands_csv])
            else:
                cmd.extend(["--preset", "flat"])

            preamp_clamped = max(-12.0, min(12.0, float(preamp_db)))
            cmd.extend(["--gain", f"{preamp_clamped:.2f}"])
            cmd.extend(["--fps", str(max(10, min(60, int(fps))))])

            t0 = time.monotonic()
            if self.has_measure:
                rc, stdout, stderr, peak_rss_mb, rss_method = self._exec_with_measure(cmd)
            else:
                rc, stdout, stderr, peak_rss_mb, rss_method = self._exec_with_wait4(cmd)
            wall_ms = round((time.monotonic() - t0) * 1000.0, 3)

            if rc != 0:
                sys.stderr.write(f"[demo] rattle-winamp render failed (exit {rc}): {stderr.strip()}\n")
                raise RenderFailedError("Audio processing failed")

            try:
                payload = json.loads(stdout)
            except json.JSONDecodeError as exc:
                sys.stderr.write(f"[demo] Invalid JSON from rattle-winamp: {exc}\n")
                raise RenderFailedError("Audio engine returned invalid telemetry") from exc

            if not os.path.isfile(out_wav):
                raise RenderFailedError("Audio engine did not produce output WAV")

            token = self.store_rendered(out_wav)
            committed = True

            sr = int(payload.get("sample_rate", 44100))
            ch = int(payload.get("channels", 2))
            bitrate_kbps = int(round((sr * ch * 16) / 1000.0))

            bin_bytes = os.path.getsize(self.rattle_bin)
            bin_kib = round(bin_bytes / 1024.0, 1)

            response = {
                "ok": True,
                "render_id": token,
                "audio_url": f"api/rendered/{token}.wav",
                "preset": preset_norm or payload.get("preset", "custom"),
                "bands_db": payload.get("bands_db", [0.0] * 10),
                "gain_db": payload.get("gain_db", preamp_clamped),
                "sample_rate": sr,
                "channels": ch,
                "bitrate_kbps": bitrate_kbps,
                "duration_secs": payload.get("duration_secs", 0.0),
                "peak_db": payload.get("peak_db", -96.0),
                "rms_db": payload.get("rms_db", -96.0),
                "fps": payload.get("fps", fps),
                "window_len": payload.get("window_len", 2048),
                "frame_count": payload.get("frame_count", 0),
                "frames": payload.get("frames", []),
                "telemetry": {
                    "binary_name": self.binary_name,
                    "binary_size_bytes": bin_bytes,
                    "binary_size_kib": bin_kib,
                    "dsp_ms": payload.get("dsp_ms", 0.0),
                    "eq_ms": payload.get("eq_ms", 0.0),
                    "spectrum_ms": payload.get("spectrum_ms", 0.0),
                    "total_ms": payload.get("total_ms", wall_ms),
                    "server_wall_ms": wall_ms,
                    "realtime_x": payload.get("realtime_x", 0.0),
                    "eq_realtime_x": payload.get("eq_realtime_x", 0.0),
                    "peak_rss_mb": peak_rss_mb,
                    "rss_method": rss_method,
                },
            }
            return response, out_wav
        finally:
            if not committed:
                _safe_remove(out_wav)
            self.render_sem.release()


class DemoHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_handler(state: DemoState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def setup(self) -> None:
            super().setup()
            try:
                self.connection.settimeout(15.0)
            except OSError:
                pass

        def log_message(self, fmt: str, *args) -> None:
            client_ip = get_client_ip(self.client_address[0], self.headers)
            sys.stderr.write(f"[demo] {client_ip} - {fmt % args}\n")

        def send_json(
            self,
            obj: dict,
            status: int = HTTPStatus.OK,
            extra_headers: dict[str, str] | None = None,
            close_conn: bool = False,
            head_only: bool = False,
        ) -> None:
            body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            if close_conn:
                self.send_header("Connection", "close")
                self.close_connection = True
            self.end_headers()
            if head_only:
                return
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _drain_body(self, content_len: int) -> None:
            """Discard a bounded unread request body so clients cleanly receive error responses."""
            remaining = content_len
            while remaining > 0:
                chunk = self.rfile.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)

        def send_file(
            self,
            path: str,
            content_type: str,
            cache_control: str = "no-store",
            head_only: bool = False,
        ) -> None:
            try:
                file_size = os.path.getsize(path)
            except OSError:
                self.send_json(
                    {"ok": False, "error": "Resource not found"},
                    HTTPStatus.NOT_FOUND,
                    head_only=head_only,
                )
                return

            range_hdr = self.headers.get("Range")
            start = 0
            end = file_size - 1
            status = HTTPStatus.OK

            if range_hdr is not None:
                m = re.match(r"^\s*bytes\s*=\s*(.+?)\s*$", range_hdr, re.IGNORECASE)
                if m:
                    spec = m.group(1).split(",", 1)[0].strip()
                    valid_range = False
                    if "-" in spec:
                        s_part, e_part = spec.split("-", 1)
                        s_part = s_part.strip()
                        e_part = e_part.strip()
                        if s_part:
                            if s_part.isascii() and s_part.isdigit():
                                start = int(s_part)
                                if e_part:
                                    if e_part.isascii() and e_part.isdigit():
                                        end = int(e_part)
                                        valid_range = True
                                else:
                                    end = file_size - 1
                                    valid_range = True
                        elif e_part:
                            if e_part.isascii() and e_part.isdigit():
                                suffix = int(e_part)
                                if suffix > 0 and file_size > 0:
                                    start = max(0, file_size - suffix)
                                    end = file_size - 1
                                    valid_range = True

                    if not valid_range or file_size == 0 or start < 0 or start >= file_size or start > end:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return

                    end = min(end, file_size - 1)
                    status = HTTPStatus.PARTIAL_CONTENT

            length = max(0, end - start + 1)
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", cache_control)
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()
            if head_only or length == 0:
                return

            try:
                with open(path, "rb") as f:
                    f.seek(start)
                    remaining = length
                    while remaining > 0:
                        chunk = f.read(min(65536, remaining))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def _handle_get_or_head(self, head_only: bool = False) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                if not os.path.isfile(INDEX_HTML):
                    self.send_json(
                        {"ok": False, "error": "UI resource unavailable"},
                        HTTPStatus.NOT_FOUND,
                        head_only=head_only,
                    )
                    return
                self.send_file(INDEX_HTML, "text/html; charset=utf-8", "no-cache", head_only=head_only)
                return

            if path == "/api/tracks":
                public_tracks = [
                    {k: v for k, v in tr.items() if k != "path"}
                    for tr in state.tracks
                ]
                bin_bytes = os.path.getsize(state.rattle_bin)
                self.send_json({
                    "ok": True,
                    "tracks": public_tracks,
                    "presets": PRESET_BANDS,
                    "binary": {
                        "name": state.binary_name,
                        "size_bytes": bin_bytes,
                        "size_kib": round(bin_bytes / 1024.0, 1),
                    },
                }, head_only=head_only)
                return

            if path.startswith("/api/track/") and path.endswith(".wav"):
                track_id = path[len("/api/track/"):-len(".wav")]
                found = state.get_track_path(track_id)
                if not found:
                    self.send_json(
                        {"ok": False, "error": "Track not found"},
                        HTTPStatus.NOT_FOUND,
                        head_only=head_only,
                    )
                    return
                self.send_file(found[0], "audio/wav", "public, max-age=3600", head_only=head_only)
                return

            if path.startswith("/api/rendered/") and path.endswith(".wav"):
                token = path[len("/api/rendered/"):-len(".wav")]
                wav_path = state.get_rendered_path(token)
                if not wav_path:
                    self.send_json(
                        {"ok": False, "error": "Rendered audio expired or not found"},
                        HTTPStatus.NOT_FOUND,
                        head_only=head_only,
                    )
                    return
                self.send_file(wav_path, "audio/wav", "no-store", head_only=head_only)
                return

            self.send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND, head_only=head_only)

        def do_GET(self) -> None:
            self._handle_get_or_head(head_only=False)

        def do_HEAD(self) -> None:
            self._handle_get_or_head(head_only=True)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path not in ("/api/upload", "/api/render"):
                self.send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)
                return

            try:
                content_len = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_json({"ok": False, "error": "Invalid Content-Length"}, HTTPStatus.BAD_REQUEST)
                return

            if content_len <= 0:
                self.send_json({"ok": False, "error": "Empty request body"}, HTTPStatus.BAD_REQUEST)
                return

            # Per-IP rate limit on POST /api/render and POST /api/upload
            client_ip = get_client_ip(self.client_address[0], self.headers)
            allowed, retry_after = state.rate_limiter.allow(client_ip)
            if not allowed:
                if content_len <= MAX_DRAIN_BYTES:
                    self._drain_body(content_len)
                self.send_json(
                    {
                        "ok": False,
                        "error": (
                            f"Rate limit exceeded (max {RATE_LIMIT_MAX_REQUESTS} requests per minute). "
                            f"Please retry in {retry_after}s."
                        ),
                        "retry_after": retry_after,
                    },
                    HTTPStatus.TOO_MANY_REQUESTS,
                    extra_headers={"Retry-After": str(retry_after)},
                    close_conn=(content_len > MAX_DRAIN_BYTES),
                )
                return

            ctype = self.headers.get("Content-Type", "").lower()
            is_json = "application/json" in ctype or path == "/api/render"
            body_cap = MAX_JSON_BODY_BYTES if is_json else MAX_UPLOAD_BYTES

            if content_len > body_cap:
                if content_len <= MAX_DRAIN_BYTES:
                    self._drain_body(content_len)
                self.send_json(
                    {
                        "ok": False,
                        "error": f"Payload too large (max {MAX_UPLOAD_BYTES // (1024 * 1024)} MB WAV upload)",
                    },
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    close_conn=(content_len > MAX_DRAIN_BYTES),
                )
                return

            raw_body = self.rfile.read(content_len)

            if path == "/api/upload":
                filename = urllib.parse.unquote(self.headers.get("X-Filename", "local_track.wav"))
                try:
                    if "application/json" in ctype:
                        try:
                            req = json.loads(raw_body.decode("utf-8"))
                        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                            raise ValidationError("Invalid JSON request body") from exc
                        if not isinstance(req, dict):
                            raise ValidationError("JSON body must be an object")
                        wav_bytes = decode_base64_wav(req.get("wav_base64", ""))
                        if isinstance(req.get("filename"), str):
                            filename = req["filename"]
                    else:
                        wav_bytes = raw_body
                    entry = state.store_upload(wav_bytes, filename)
                except PayloadTooLargeError as exc:
                    self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
                    return
                except ValidationError as exc:
                    self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                except Exception as exc:
                    sys.stderr.write(f"[demo] Upload error: {exc}\n")
                    self.send_json({"ok": False, "error": "Failed to process uploaded WAV"}, HTTPStatus.BAD_REQUEST)
                    return

                pub = {k: v for k, v in entry.items() if k != "path"}
                self.send_json({"ok": True, "track": pub})
                return

            # path == "/api/render"
            try:
                req = json.loads(raw_body.decode("utf-8"))
                if not isinstance(req, dict):
                    raise ValidationError("JSON body must be an object")
            except (UnicodeDecodeError, json.JSONDecodeError, ValidationError):
                self.send_json({"ok": False, "error": "Invalid JSON request body"}, HTTPStatus.BAD_REQUEST)
                return

            temp_in_path: str | None = None
            try:
                if req.get("wav_base64"):
                    wav_bytes = decode_base64_wav(req["wav_base64"])
                    temp_in_path, _ = state.write_validated_temp_wav(wav_bytes, prefix="inline")
                    in_wav = temp_in_path
                else:
                    track_id = req.get("track_id", "")
                    if not isinstance(track_id, str):
                        raise ValidationError("Invalid track_id")
                    found = state.get_track_path(track_id)
                    if not found:
                        self.send_json({"ok": False, "error": "Track not found"}, HTTPStatus.NOT_FOUND)
                        return
                    in_wav = found[0]

                eq_enabled = bool(req.get("eq_enabled", True))
                preset = req.get("preset")
                if preset is not None and not isinstance(preset, str):
                    raise ValidationError("Invalid preset name")
                bands = req.get("bands")
                try:
                    preamp = float(req.get("preamp", req.get("gain", 0.0)))
                    fps = int(req.get("fps", 25))
                except (TypeError, ValueError) as exc:
                    raise ValidationError("Invalid numeric parameter for preamp or fps") from exc
                if not math.isfinite(preamp):
                    raise ValidationError("Invalid preamp value")

                if not eq_enabled:
                    bands = [0.0] * 10
                    preset = "bypass"
                    preamp = 0.0
                elif bands is not None:
                    if not isinstance(bands, list) or len(bands) != 10:
                        raise ValidationError("'bands' must be a list of 10 numeric dB values")
                    parsed_bands = []
                    for x in bands:
                        try:
                            val = float(x)
                        except (TypeError, ValueError) as exc:
                            raise ValidationError("'bands' must contain numeric dB values") from exc
                        if not math.isfinite(val):
                            raise ValidationError("'bands' must contain finite numbers")
                        parsed_bands.append(val)
                    bands = parsed_bands

                result, _ = state.run_rattle_render(
                    in_wav=in_wav,
                    bands=bands,
                    preset=preset,
                    preamp_db=preamp,
                    fps=fps,
                )
                if req.get("include_wav_base64"):
                    out_p = state.get_rendered_path(result["render_id"])
                    if out_p:
                        with open(out_p, "rb") as wf:
                            result["wav_base64"] = base64.b64encode(wf.read()).decode("ascii")
                self.send_json(result)
            except PayloadTooLargeError as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            except ValidationError as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
            except RenderBusyError as exc:
                self.send_json(
                    {"ok": False, "error": str(exc)},
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    extra_headers={"Retry-After": "1"},
                )
            except RenderTimeoutError as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.GATEWAY_TIMEOUT)
            except RenderFailedError as exc:
                self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
            except Exception as exc:
                sys.stderr.write(f"[demo] Unexpected render error: {exc}\n")
                self.send_json({"ok": False, "error": "Internal server error"}, HTTPStatus.INTERNAL_SERVER_ERROR)
            finally:
                _safe_remove(temp_in_path)

    return Handler


def main() -> int:
    default_port = 8765
    env_port = os.environ.get("PORT")
    if env_port:
        try:
            default_port = int(env_port)
        except ValueError:
            sys.stderr.write(f"[demo] Warning: ignoring invalid PORT env var {env_port!r}, using 8765\n")

    parser = argparse.ArgumentParser(description="Rattle-Winamp 2.x Web Demo Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=default_port, help="Bind port (default: $PORT or 8765)")
    args = parser.parse_args()

    state = DemoState()
    if not state.tracks:
        sys.stderr.write("[demo] Warning: no demo tracks found in demo/tracks/. Run python3 demo/generate_tracks.py\n")

    server = DemoHTTPServer((args.host, args.port), make_handler(state))
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print("==================================================================")
    print("  Rattle-Winamp 2.x Web Player Demo")
    print(f"  URL:       {url}")
    print(f"  Showcase:  {url}?demo=1")
    print(f"  Kernel:    {state.binary_name} ({state.binary_size_kib} KiB static ELF)")
    print(f"  RSS probe: {'bench/measure (vfork+wait4)' if state.has_measure else 'os.wait4'}")
    print(f"  Limits:    upload<={MAX_UPLOAD_BYTES // (1024 * 1024)}MB, dur<={int(MAX_DURATION_SECS)}s, "
          f"rate={RATE_LIMIT_MAX_REQUESTS}/min, conc={MAX_CONCURRENT_RENDERS}, timeout={int(SUBPROCESS_TIMEOUT_SECS)}s")
    print(f"  Tracks:    {len(state.tracks)} loaded")
    print("==================================================================", flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[demo] Shutting down...")
    finally:
        server.server_close()
        state.cleanup()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
