#!/usr/bin/env python3
"""Stdlib-only smoke test for a running Rattle-Winamp Web Demo server.

Does NOT start a server; connects to an already-running server at:
  python3 demo/test_demo.py [http://127.0.0.1:8765]
or DEMO_URL env var.
"""

import io
import json
import os
import sys
import urllib.error
import urllib.request
import wave


def http_get(url: str, headers: dict | None = None) -> tuple[int, bytes, dict]:
    req = urllib.request.Request(url, headers=headers or {}, method="GET")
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


def main() -> int:
    base = (
        sys.argv[1]
        if len(sys.argv) > 1
        else os.environ.get("DEMO_URL", "http://127.0.0.1:8765")
    ).rstrip("/")

    print(f"[test_demo] Target server: {base}")

    # 1. Index HTML
    status, html_bytes, _ = http_get(f"{base}/")
    assert status == 200, f"GET / returned {status}"
    html = html_bytes.decode("utf-8")
    assert "WINAMP 2.X" in html and "RATTLE" in html, "index.html missing Winamp/Rattle markers"
    print(f"[PASS] GET / ({len(html_bytes):,} bytes)")

    # 2. Tracks API
    status, tracks_raw, _ = http_get(f"{base}/api/tracks")
    assert status == 200, f"GET /api/tracks returned {status}"
    tracks_resp = json.loads(tracks_raw.decode("utf-8"))
    assert tracks_resp.get("ok") is True
    tracks = tracks_resp.get("tracks", [])
    assert len(tracks) >= 3, f"Expected >= 3 demo tracks, got {len(tracks)}"
    tr0 = tracks[0]
    track_id = tr0["id"]
    print(f"[PASS] GET /api/tracks ({len(tracks)} tracks, binary={tracks_resp['binary']['name']} {tracks_resp['binary']['size_kib']} KiB)")

    # 3. Fetch original track WAV + Range check
    status, orig_wav, _ = http_get(f"{base}/api/track/{track_id}.wav")
    assert status == 200
    orig_meta = check_wav_bytes(orig_wav)
    status_r, partial, _ = http_get(f"{base}/api/track/{track_id}.wav", headers={"Range": "bytes=0-43"})
    assert status_r == 206 and len(partial) == 44, f"Range request failed: status={status_r} len={len(partial)}"
    print(f"[PASS] GET /api/track/{track_id}.wav ({len(orig_wav):,} bytes, sr={orig_meta[0]}, ch={orig_meta[1]}, Range 206 OK)")

    # 4. Render with kernel preset ('rock')
    status, rock_resp = http_post_json(
        f"{base}/api/render",
        {"track_id": track_id, "preset": "rock", "preamp": 1.0, "fps": 25},
    )
    assert status == 200 and rock_resp.get("ok") is True
    assert_telemetry(rock_resp["telemetry"])
    assert_spectrum(rock_resp["frames"], rock_resp["fps"])

    status, rock_wav, _ = http_get(f"{base}{rock_resp['audio_url']}")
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
    assert_telemetry(cust_resp["telemetry"])
    assert_spectrum(cust_resp["frames"], cust_resp["fps"])

    status, cust_wav, _ = http_get(f"{base}{cust_resp['audio_url']}")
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

    # 6. Invalid upload rejected cleanly with 400
    bad_req = urllib.request.Request(
        f"{base}/api/upload",
        data=b"NOT_A_WAV_FILE_AT_ALL_1234567890" * 4,
        headers={"Content-Type": "audio/wav", "X-Filename": "broken.wav"},
        method="POST",
    )
    try:
        urllib.request.urlopen(bad_req, timeout=10)
        raise AssertionError("Expected HTTP 400 for invalid WAV upload")
    except urllib.error.HTTPError as err:
        assert err.code == 400, f"Expected 400, got {err.code}"
        err_json = json.loads(err.read().decode("utf-8"))
        assert err_json.get("ok") is False and err_json.get("error")
        print(f"[PASS] POST /api/upload invalid WAV rejected cleanly (400: {err_json['error']})")

    print("[test_demo] ALL SMOKE TESTS PASSED!")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
