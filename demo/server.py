#!/usr/bin/env python3
"""Zero-dependency local HTTP server for the Rattle-Winamp 2.x Web Player Demo.

Backed 100% by the real compiled Rattle binary (`build/rattle-winamp-o3-stripped`
or `build/rattle-winamp-o3`). Uses only Python 3 standard library modules.
"""

import argparse
import atexit
import base64
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import resource
import shutil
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

MAX_UPLOAD_BYTES = 32 * 1024 * 1024  # 32 MiB limit for uploaded WAVs
MAX_RENDER_CACHE = 32
MAX_UPLOAD_CACHE = 8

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

MEASURE_RSS_RE = re.compile(r"max_rss=(\d+)KB\s*\(([0-9.]+)MB\)")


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


def inspect_wav(path: str) -> dict:
    with wave.open(path, "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nframes = wf.getnframes()
        comp = wf.getcomptype()
    if comp != "NONE":
        raise ValueError(f"Unsupported WAV compression '{comp}' (only uncompressed 16-bit PCM supported)")
    if sw != 2:
        raise ValueError(f"Unsupported bit depth ({sw * 8}-bit); only 16-bit PCM WAV is supported")
    if ch not in (1, 2):
        raise ValueError(f"Unsupported channel count ({ch}); only mono/stereo WAV is supported")
    if sr <= 0:
        raise ValueError("Invalid sample rate (0 Hz)")
    if nframes <= 0:
        raise ValueError("WAV file contains 0 audio frames")
    dur = nframes / float(sr)
    bitrate_kbps = int(round((sr * ch * 16) / 1000.0))
    return {
        "sample_rate": sr,
        "channels": ch,
        "bits_per_sample": 16,
        "frames": nframes,
        "duration_secs": round(dur, 4),
        "bitrate_kbps": bitrate_kbps,
        "size_bytes": os.path.getsize(path),
    }


class DemoState:
    def __init__(self) -> None:
        self.rattle_bin = find_rattle_binary()
        self.binary_name = os.path.basename(self.rattle_bin)
        self.binary_size_bytes = os.path.getsize(self.rattle_bin)
        self.binary_size_kib = round(self.binary_size_bytes / 1024.0, 1)
        self.has_measure = os.path.isfile(MEASURE_BIN) and os.access(MEASURE_BIN, os.X_OK)

        self.tmp_dir = tempfile.mkdtemp(prefix="rattle_winamp_demo_")
        atexit.register(self.cleanup)

        self.lock = threading.Lock()
        self.render_cache: OrderedDict[str, str] = OrderedDict()
        self.upload_cache: OrderedDict[str, dict] = OrderedDict()
        self.tracks = self._load_demo_tracks()

    def cleanup(self) -> None:
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _load_demo_tracks(self) -> list[dict]:
        tracks = []
        for spec in DEMO_TRACK_META:
            path = os.path.join(TRACKS_DIR, spec["filename"])
            if not os.path.isfile(path):
                continue
            info = inspect_wav(path)
            tracks.append({
                "id": spec["id"],
                "title": spec["title"],
                "artist": spec["artist"],
                "url": f"/api/track/{spec['id']}.wav",
                "path": path,
                **info,
            })
        return tracks

    def get_track_path(self, track_id: str) -> tuple[str, dict] | None:
        for tr in self.tracks:
            if tr["id"] == track_id:
                return tr["path"], tr
        with self.lock:
            up = self.upload_cache.get(track_id)
            if up and os.path.isfile(up["path"]):
                return up["path"], up
        return None

    def store_upload(self, raw_bytes: bytes, filename: str) -> dict:
        if len(raw_bytes) < 44:
            raise ValueError("File too small to be a valid WAV (need >= 44 bytes)")
        if len(raw_bytes) > MAX_UPLOAD_BYTES:
            raise ValueError(f"WAV file exceeds {MAX_UPLOAD_BYTES // (1024 * 1024)} MB limit")
        if raw_bytes[:4] != b"RIFF" or raw_bytes[8:12] != b"WAVE":
            raise ValueError("Not a valid RIFF/WAVE file")

        upload_id = "upload_" + uuid.uuid4().hex[:10]
        out_path = os.path.join(self.tmp_dir, f"{upload_id}.wav")
        with open(out_path, "wb") as f:
            f.write(raw_bytes)

        try:
            info = inspect_wav(out_path)
        except Exception:
            os.remove(out_path)
            raise

        safe_name = os.path.basename(filename or "local_track.wav")
        title = os.path.splitext(safe_name)[0][:48] or "Local WAV"
        entry = {
            "id": upload_id,
            "title": f"{title} (Local)",
            "artist": "Local File",
            "url": f"/api/track/{upload_id}.wav",
            "path": out_path,
            **info,
        }
        with self.lock:
            self.upload_cache[upload_id] = entry
            while len(self.upload_cache) > MAX_UPLOAD_CACHE:
                _, evicted = self.upload_cache.popitem(last=False)
                try:
                    os.remove(evicted["path"])
                except OSError:
                    pass
        return entry

    def store_rendered(self, out_path: str) -> str:
        token = uuid.uuid4().hex[:14]
        with self.lock:
            self.render_cache[token] = out_path
            while len(self.render_cache) > MAX_RENDER_CACHE:
                _, old_path = self.render_cache.popitem(last=False)
                try:
                    os.remove(old_path)
                except OSError:
                    pass
        return token

    def get_rendered_path(self, token: str) -> str | None:
        with self.lock:
            p = self.render_cache.get(token)
            if p and os.path.isfile(p):
                self.render_cache.move_to_end(token)
                return p
        return None

    def run_rattle_render(
        self,
        in_wav: str,
        bands: list[float] | None,
        preset: str | None,
        preamp_db: float,
        fps: int,
    ) -> tuple[dict, str]:
        out_wav = os.path.join(self.tmp_dir, f"render_{uuid.uuid4().hex[:12]}.wav")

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
        peak_rss_mb = 0.0
        rss_method = "os.wait4"

        if self.has_measure:
            full_cmd = [MEASURE_BIN] + cmd
            proc = subprocess.run(
                full_cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=30,
            )
            stdout = proc.stdout
            stderr = proc.stderr
            rc = proc.returncode
            m = MEASURE_RSS_RE.search(stderr)
            if m:
                peak_rss_mb = round(int(m.group(1)) / 1024.0, 2)
                rss_method = "vfork+wait4"
        else:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            # Read pipes in threads to avoid deadlock, then reap with os.wait4 for ru_maxrss
            out_chunks: list[bytes] = []
            err_chunks: list[bytes] = []

            def _read(stream, sink):
                sink.append(stream.read())

            t_out = threading.Thread(target=_read, args=(proc.stdout, out_chunks))
            t_err = threading.Thread(target=_read, args=(proc.stderr, err_chunks))
            t_out.start()
            t_err.start()
            t_out.join()
            t_err.join()
            _, status, rusage = os.wait4(proc.pid, 0)
            proc.returncode = os.waitstatus_to_exitcode(status)
            rc = proc.returncode
            stdout = b"".join(out_chunks).decode("utf-8", errors="replace")
            stderr = b"".join(err_chunks).decode("utf-8", errors="replace")
            # On Linux ru_maxrss is in KiB
            peak_rss_mb = round(rusage.ru_maxrss / 1024.0, 2)

        wall_ms = round((time.monotonic() - t0) * 1000.0, 3)

        if rc != 0:
            if os.path.exists(out_wav):
                try:
                    os.remove(out_wav)
                except OSError:
                    pass
            raise RuntimeError(f"rattle-winamp render failed (exit {rc}): {stderr.strip()}")

        try:
            payload = json.loads(stdout)
        except json.JSONDecodeError as exc:
            if os.path.exists(out_wav):
                try:
                    os.remove(out_wav)
                except OSError:
                    pass
            raise RuntimeError(f"Invalid JSON from rattle-winamp: {exc}") from exc

        token = self.store_rendered(out_wav)
        sr = int(payload.get("sample_rate", 44100))
        ch = int(payload.get("channels", 2))
        bitrate_kbps = int(round((sr * ch * 16) / 1000.0))

        # Re-check actual file size in case binary was rebuilt
        bin_bytes = os.path.getsize(self.rattle_bin)
        bin_kib = round(bin_bytes / 1024.0, 1)

        response = {
            "ok": True,
            "render_id": token,
            "audio_url": f"/api/rendered/{token}.wav",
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


def make_handler(state: DemoState):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, fmt: str, *args) -> None:
            # Concise request logging
            sys.stderr.write(f"[demo] {self.address_string()} - {fmt % args}\n")

        def send_json(self, obj: dict, status: int = HTTPStatus.OK) -> None:
            body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def send_file(self, path: str, content_type: str, cache_control: str = "no-store") -> None:
            file_size = os.path.getsize(path)
            range_hdr = self.headers.get("Range")
            start = 0
            end = file_size - 1
            status = HTTPStatus.OK

            if range_hdr and range_hdr.startswith("bytes="):
                spec = range_hdr[6:].split(",")[0].strip()
                if "-" in spec:
                    s_part, e_part = spec.split("-", 1)
                    if s_part:
                        start = int(s_part)
                        end = int(e_part) if e_part else file_size - 1
                    elif e_part:
                        suffix = int(e_part)
                        start = max(0, file_size - suffix)
                        end = file_size - 1
                    if start >= file_size or start > end:
                        self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                        self.send_header("Content-Range", f"bytes */{file_size}")
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    end = min(end, file_size - 1)
                    status = HTTPStatus.PARTIAL_CONTENT

            length = end - start + 1
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(length))
            self.send_header("Cache-Control", cache_control)
            if status == HTTPStatus.PARTIAL_CONTENT:
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
            self.end_headers()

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
            except (BrokenPipeError, ConnectionResetError):
                pass

        def do_GET(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            if path in ("/", "/index.html"):
                if not os.path.isfile(INDEX_HTML):
                    self.send_json({"ok": False, "error": "index.html missing"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_file(INDEX_HTML, "text/html; charset=utf-8", "no-cache")
                return

            if path == "/api/tracks":
                public_tracks = [
                    {k: v for k, v in tr.items() if k != "path"}
                    for tr in state.tracks
                ]
                self.send_json({
                    "ok": True,
                    "tracks": public_tracks,
                    "presets": PRESET_BANDS,
                    "binary": {
                        "name": state.binary_name,
                        "size_bytes": os.path.getsize(state.rattle_bin),
                        "size_kib": round(os.path.getsize(state.rattle_bin) / 1024.0, 1),
                    },
                })
                return

            if path.startswith("/api/track/") and path.endswith(".wav"):
                track_id = path[len("/api/track/"):-len(".wav")]
                found = state.get_track_path(track_id)
                if not found:
                    self.send_json({"ok": False, "error": f"Unknown track '{track_id}'"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_file(found[0], "audio/wav", "public, max-age=3600")
                return

            if path.startswith("/api/rendered/") and path.endswith(".wav"):
                token = path[len("/api/rendered/"):-len(".wav")]
                wav_path = state.get_rendered_path(token)
                if not wav_path:
                    self.send_json({"ok": False, "error": "Rendered audio expired or not found"}, HTTPStatus.NOT_FOUND)
                    return
                self.send_file(wav_path, "audio/wav", "no-store")
                return

            self.send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)

        def do_POST(self) -> None:
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path

            try:
                content_len = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                self.send_json({"ok": False, "error": "Invalid Content-Length"}, HTTPStatus.BAD_REQUEST)
                return

            if content_len <= 0 or content_len > MAX_UPLOAD_BYTES * 2:
                self.send_json({"ok": False, "error": "Request body empty or too large"}, HTTPStatus.BAD_REQUEST)
                return

            raw_body = self.rfile.read(content_len)

            if path == "/api/upload":
                ctype = self.headers.get("Content-Type", "")
                filename = urllib.parse.unquote(self.headers.get("X-Filename", "local_track.wav"))
                try:
                    if "application/json" in ctype:
                        req = json.loads(raw_body.decode("utf-8"))
                        b64 = req.get("wav_base64", "")
                        if "," in b64 and b64.startswith("data:"):
                            b64 = b64.split(",", 1)[1]
                        wav_bytes = base64.b64decode(b64, validate=True)
                        filename = req.get("filename", filename)
                    else:
                        wav_bytes = raw_body
                    entry = state.store_upload(wav_bytes, filename)
                except ValueError as exc:
                    self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                    return
                except Exception as exc:
                    self.send_json({"ok": False, "error": f"Upload failed: {exc}"}, HTTPStatus.BAD_REQUEST)
                    return
                pub = {k: v for k, v in entry.items() if k != "path"}
                self.send_json({"ok": True, "track": pub})
                return

            if path == "/api/render":
                try:
                    req = json.loads(raw_body.decode("utf-8"))
                except Exception as exc:
                    self.send_json({"ok": False, "error": f"Invalid JSON body: {exc}"}, HTTPStatus.BAD_REQUEST)
                    return

                temp_in_path = None
                try:
                    if req.get("wav_base64"):
                        b64 = req["wav_base64"]
                        if "," in b64 and b64.startswith("data:"):
                            b64 = b64.split(",", 1)[1]
                        wav_bytes = base64.b64decode(b64, validate=True)
                        entry = state.store_upload(wav_bytes, req.get("filename", "uploaded.wav"))
                        in_wav = entry["path"]
                    else:
                        track_id = req.get("track_id", "")
                        found = state.get_track_path(track_id)
                        if not found:
                            self.send_json(
                                {"ok": False, "error": f"Unknown track_id '{track_id}'"},
                                HTTPStatus.NOT_FOUND,
                            )
                            return
                        in_wav = found[0]

                    eq_enabled = req.get("eq_enabled", True)
                    preset = req.get("preset")
                    bands = req.get("bands")
                    preamp = float(req.get("preamp", req.get("gain", 0.0)))
                    fps = int(req.get("fps", 25))

                    if not eq_enabled:
                        bands = [0.0] * 10
                        preset = "bypass"
                        preamp = 0.0
                    elif bands is not None:
                        if not isinstance(bands, list) or len(bands) != 10:
                            raise ValueError("'bands' must be a list of 10 numeric dB values")
                        bands = [float(x) for x in bands]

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
                except ValueError as exc:
                    self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST)
                except Exception as exc:
                    self.send_json({"ok": False, "error": str(exc)}, HTTPStatus.INTERNAL_SERVER_ERROR)
                finally:
                    if temp_in_path and os.path.exists(temp_in_path):
                        try:
                            os.remove(temp_in_path)
                        except OSError:
                            pass
                return

            self.send_json({"ok": False, "error": "Not found"}, HTTPStatus.NOT_FOUND)

    return Handler


def main() -> int:
    parser = argparse.ArgumentParser(description="Rattle-Winamp 2.x Web Demo Server")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    args = parser.parse_args()

    state = DemoState()
    if not state.tracks:
        sys.stderr.write("[demo] Warning: no demo tracks found in demo/tracks/. Run python3 demo/generate_tracks.py\n")

    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}/"
    print(f"==================================================================")
    print(f"  Rattle-Winamp 2.x Web Player Demo")
    print(f"  URL:       {url}")
    print(f"  Showcase:  {url}?demo=1")
    print(f"  Kernel:    {state.binary_name} ({state.binary_size_kib} KiB static ELF)")
    print(f"  RSS probe: {'bench/measure (vfork+wait4)' if state.has_measure else 'os.wait4'}")
    print(f"  Tracks:    {len(state.tracks)} loaded")
    print(f"==================================================================", flush=True)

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
