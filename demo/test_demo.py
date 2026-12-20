#!/usr/bin/env python3
"""Stdlib-only smoke test for a running Rattle-Winamp Web Demo server.

Does NOT start a server; connects to an already-running server at:
  python3 demo/test_demo.py [http://127.0.0.1:8765]
or DEMO_URL env var. Also works when pointed at a subpath reverse proxy
such as http://127.0.0.1:18766/rattle-winamp .
"""

import base64
import io
import json
import os
import re
import struct
import sys
import urllib.error
import urllib.parse
import urllib.request
import wave


def http_get(url: str, headers: dict | None = None) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read(), dict(resp.headers)


def http_head(url: str, headers: dict | None = None) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers=headers or {}, method="HEAD")
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status, resp.read(), dict(resp.headers)


def http_post_json(url: str, payload: dict) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        return resp.status, json.loads(resp.read().decode("utf-8"))


def make_wav_bytes(sample_rate: int, channels: int, sampwidth: int, num_frames: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(sampwidth)
        wf.setframerate(sample_rate)
        if sampwidth == 2:
            # Simple low-level triangle-ish tone so spectrum is non-zero
            frame_sample = struct.pack("<h", 4000) * channels
            wf.writeframes(frame_sample * num_frames)
        else:
            wf.writeframes(b"\x80" * (num_frames * channels * sampwidth))
    return buf.getvalue()


def check_wav_bytes(wav_bytes: bytes) -> tuple[int, int, int, int]:
    with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
        ch = wf.getnchannels()
        sw = wf.getsampwidth()
        sr = wf.getframerate()
        nf = wf.getnframes()
    assert sw == 2, f"Expected 16-bit PCM WAV, got {sw * 8}-bit"
    assert ch in (1, 2), f"Unexpected channels: {ch}"
    assert sr > 0 and nf > 0, f"Invalid WAV params sr={sr} frames={nf}"
    return sr, ch, sw, nf


def assert_telemetry(tel: dict) -> None:
    for key in (
        "binary_name",
        "binary_size_bytes",
        "binary_size_kib",
        "dsp_ms",
        "eq_ms",
        "spectrum_ms",
        "realtime_x",
        "peak_rss_mb",
    ):
        assert key in tel, f"Missing telemetry key '{key}'"
    assert tel["binary_size_bytes"] > 10_000, f"Unexpected binary_size_bytes: {tel['binary_size_bytes']}"
    assert tel["binary_size_kib"] > 10.0, f"Unexpected binary_size_kib: {tel['binary_size_kib']}"
    assert tel["dsp_ms"] > 0.0, f"Unexpected dsp_ms: {tel['dsp_ms']}"
    assert tel["realtime_x"] > 1.0, f"Unexpected realtime_x: {tel['realtime_x']}"
    assert tel["peak_rss_mb"] > 0.0, f"Unexpected peak_rss_mb: {tel['peak_rss_mb']}"


def assert_spectrum(frames: list, fps: int) -> None:
    assert fps >= 10, f"Unexpected fps: {fps}"
    assert isinstance(frames, list) and len(frames) >= 10, f"Expected non-empty spectrum frames, got {len(frames)}"
    non_zero = 0
    for row in frames:
        assert isinstance(row, list) and len(row) == 10, f"Expected 10-band frame, got {row}"
        for v in row:
            assert 0 <= v <= 100, f"Spectrum value out of range 0..100: {v}"
            if v > 0:
                non_zero += 1
    assert non_zero > 0, "All spectrum frame values are 0"


def assert_no_path_leak(msg: str) -> None:
    for forbidden in ("/workspace/", "/home/", "/tmp/"):
        assert forbidden not in msg, f"Error response leaked server path '{forbidden}': {msg}"


def expect_http_error(req: urllib.request.Request, expected_code: int, label: str) -> dict:
    try:
        urllib.request.urlopen(req, timeout=15)
        raise AssertionError(f"Expected HTTP {expected_code} for {label}, but got 200")
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        assert err.code == expected_code, f"Expected {expected_code} for {label}, got {err.code} ({body})"
        err_json = json.loads(body)
        assert err_json.get("ok") is False and err_json.get("error"), f"Invalid JSON error for {label}: {err_json}"
        assert_no_path_leak(err_json["error"])
        return err_json


def main() -> int:
    base = (
        sys.argv[1]
        if len(sys.argv) > 1
        else os.environ.get("DEMO_URL", "http://127.0.0.1:8765")
    ).rstrip("/")
    base_dir = base + "/"

    print(f"[test_demo] Target server: {base}")

    # 1. Index HTML: subpath safety + inline favicon check + HEAD check
    status, html_bytes, _ = http_get(base_dir)
    assert status == 200, f"GET / returned {status}"
    html = html_bytes.decode("utf-8")
    assert "WINAMP 2.X" in html and "RATTLE" in html, "index.html missing Winamp/Rattle markers"
    assert not re.search(r"""["']/api/""", html), "index.html still contains a leading-slash '/api/' URL!"
    assert 'rel="icon"' in html, 'index.html missing <link rel="icon">!'
    print(f"[PASS] GET / ({len(html_bytes):,} bytes, subpath-safe, rel=icon present)")

    head_status, head_body, head_headers = http_head(base_dir)
    assert head_status == 200, f"HEAD / returned {head_status}"
    assert head_body == b"", f"HEAD / returned non-empty body ({len(head_body)} bytes)"
    head_headers_lower = {k.lower(): v for k, v in head_headers.items()}
    assert head_headers_lower.get("content-length") == str(len(html_bytes)), (
        f"HEAD / Content-Length mismatch: {head_headers_lower.get('content-length')!r} != {len(html_bytes)}"
    )
    print(f"[PASS] HEAD / (200, Content-Length={len(html_bytes):,}, empty body)")

    # 2. Tracks API
    status, tracks_raw, _ = http_get(f"{base}/api/tracks")
    assert status == 200, f"GET /api/tracks returned {status}"
    tracks_resp = json.loads(tracks_raw.decode("utf-8"))
    assert tracks_resp.get("ok") is True
    tracks = tracks_resp.get("tracks", [])
    assert len(tracks) >= 3, f"Expected >= 3 demo tracks, got {len(tracks)}"
    tr0 = tracks[0]
    track_id = tr0["id"]
    assert not tr0["url"].startswith("/"), f"Track url must be relative for subpath safety, got {tr0['url']!r}"
    print(f"[PASS] GET /api/tracks ({len(tracks)} tracks, binary={tracks_resp['binary']['name']} {tracks_resp['binary']['size_kib']} KiB)")

    # 3. Fetch original track WAV via returned relative URL + Range check
    track_url = urllib.parse.urljoin(base_dir, tr0["url"])
    status, orig_wav, _ = http_get(track_url)
    assert status == 200
    orig_meta = check_wav_bytes(orig_wav)
    status_r, partial, _ = http_get(track_url, headers={"Range": "bytes=0-43"})
    assert status_r == 206 and len(partial) == 44, f"Range request failed: status={status_r} len={len(partial)}"
    print(f"[PASS] GET {tr0['url']} ({len(orig_wav):,} bytes, sr={orig_meta[0]}, ch={orig_meta[1]}, Range 206 OK)")

    # 4. Render with kernel preset ('rock')
    status, rock_resp = http_post_json(
        f"{base}/api/render",
        {"track_id": track_id, "preset": "rock", "preamp": 1.0, "fps": 25},
    )
    assert status == 200 and rock_resp.get("ok") is True
    assert not rock_resp["audio_url"].startswith("/"), f"audio_url must be relative, got {rock_resp['audio_url']!r}"
    assert_telemetry(rock_resp["telemetry"])
    assert_spectrum(rock_resp["frames"], rock_resp["fps"])

    rock_url = urllib.parse.urljoin(base_dir, rock_resp["audio_url"])
    status, rock_wav, _ = http_get(rock_url)
    assert status == 200
    rock_meta = check_wav_bytes(rock_wav)
    assert rock_meta == orig_meta, f"WAV format changed: {orig_meta} -> {rock_meta}"
    assert rock_wav != orig_wav, "Rock EQ processed WAV is identical to input WAV!"
    tel_r = rock_resp["telemetry"]
    print(
        f"[PASS] POST /api/render (preset=rock): dsp={tel_r['dsp_ms']:.1f}ms "
        f"({tel_r['realtime_x']:.1f}x rt) rss={tel_r['peak_rss_mb']:.2f}MB "
        f"frames={len(rock_resp['frames'])} audio_differs=True"
    )

    # 5. Render with custom 10-band gains
    custom_bands = [9.5, 6.0, 2.0, -4.5, -6.0, -3.0, 2.5, 7.0, 8.5, 9.0]
    status, cust_resp = http_post_json(
        f"{base}/api/render",
        {"track_id": track_id, "bands": custom_bands, "preamp": 1.5, "fps": 25},
    )
    assert status == 200 and cust_resp.get("ok") is True
    assert not cust_resp["audio_url"].startswith("/"), f"audio_url must be relative, got {cust_resp['audio_url']!r}"
    assert_telemetry(cust_resp["telemetry"])
    assert_spectrum(cust_resp["frames"], cust_resp["fps"])

    cust_url = urllib.parse.urljoin(base_dir, cust_resp["audio_url"])
    status, cust_wav, _ = http_get(cust_url)
    assert status == 200
    check_wav_bytes(cust_wav)
    assert cust_wav != orig_wav, "Custom EQ processed WAV is identical to input WAV!"
    assert cust_wav != rock_wav, "Custom EQ processed WAV is identical to rock preset WAV!"
    tel_c = cust_resp["telemetry"]
    print(
        f"[PASS] POST /api/render (custom bands): dsp={tel_c['dsp_ms']:.1f}ms "
        f"({tel_c['realtime_x']:.1f}x rt) rss={tel_c['peak_rss_mb']:.2f}MB "
        f"frames={len(cust_resp['frames'])} audio_differs=True"
    )

    # 6. Invalid / non-WAV upload rejected cleanly with 400
    bad_req = urllib.request.Request(
        f"{base}/api/upload",
        data=b"NOT_A_WAV_FILE_AT_ALL_1234567890" * 4,
        headers={"Content-Type": "audio/wav", "X-Filename": "broken.wav"},
        method="POST",
    )
    err_json = expect_http_error(bad_req, 400, "invalid non-WAV upload")
    print(f"[PASS] POST /api/upload non-WAV rejected cleanly (400: {err_json['error']})")

    # 7. Invalid bit depth (8-bit WAV) rejected with 400
    wav_8bit = make_wav_bytes(sample_rate=44100, channels=1, sampwidth=1, num_frames=4410)
    req_8bit = urllib.request.Request(
        f"{base}/api/upload",
        data=wav_8bit,
        headers={"Content-Type": "audio/wav", "X-Filename": "eight_bit.wav"},
        method="POST",
    )
    err_8bit = expect_http_error(req_8bit, 400, "8-bit WAV upload")
    print(f"[PASS] POST /api/upload 8-bit WAV rejected cleanly (400: {err_8bit['error']})")

    # 8. Duration > 120s WAV (under 5 MB) rejected with 400
    wav_long = make_wav_bytes(sample_rate=8000, channels=1, sampwidth=2, num_frames=8000 * 121)
    assert len(wav_long) < 5 * 1024 * 1024
    req_long = urllib.request.Request(
        f"{base}/api/upload",
        data=wav_long,
        headers={"Content-Type": "audio/wav", "X-Filename": "too_long.wav"},
        method="POST",
    )
    err_long = expect_http_error(req_long, 400, ">120s WAV upload")
    print(f"[PASS] POST /api/upload >120s WAV rejected cleanly (400: {err_long['error']})")

    # 9. Oversized upload (> 5 MB raw binary) rejected cleanly with 413
    oversized = b"RIFF" + b"\x00" * (5 * 1024 * 1024 + 1024)
    big_req = urllib.request.Request(
        f"{base}/api/upload",
        data=oversized,
        headers={"Content-Type": "audio/wav", "X-Filename": "too_big.wav"},
        method="POST",
    )
    err_413 = expect_http_error(big_req, 413, "oversized raw WAV upload")
    print(f"[PASS] POST /api/upload >5MB raw WAV rejected cleanly (413: {err_413['error']})")

    # 10. Oversized JSON base64 upload (> 5 MB decoded) rejected cleanly with 413
    big_b64_payload = json.dumps({
        "filename": "big_b64.wav",
        "wav_base64": base64.b64encode(b"\x00" * (5 * 1024 * 1024 + 64)).decode("ascii"),
    }).encode("utf-8")
    big_json_req = urllib.request.Request(
        f"{base}/api/upload",
        data=big_b64_payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    err_413_json = expect_http_error(big_json_req, 413, "oversized JSON base64 upload")
    print(f"[PASS] POST /api/upload >5MB JSON base64 rejected cleanly (413: {err_413_json['error']})")

    print("[test_demo] ALL SMOKE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
