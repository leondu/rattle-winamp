#!/usr/bin/env python3
"""Pure Python stdlib (wave + struct) 10-band Winamp biquad EQ + gain + limiter baseline."""

import math
import struct
import sys
import wave

WINAMP_BANDS_HZ = [60.0, 170.0, 310.0, 600.0, 1000.0, 3000.0, 6000.0, 12000.0, 14000.0, 16000.0]

PRESETS = {
    "flat":  [0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0],
    "rock":  [4.8, 2.8, -3.4, -4.8, -2.2, 2.4, 5.4, 6.8, 6.8, 6.8],
    "bass":  [6.0, 5.0, 4.0, 2.0, 0.0, -1.0, -1.5, -1.5, -1.0, 0.0],
    "pop":   [-1.2, 2.8, 4.4, 4.8, 3.2, -0.6, -1.4, -1.4, -1.0, -1.0],
    "vocal": [-2.0, -2.5, -1.5, 1.5, 4.0, 5.0, 3.5, 1.0, -1.0, -2.0],
}


def design_band(band_idx: int, sample_rate: int, gain_db: float):
    if abs(gain_db) < 0.01:
        return (1.0, 0.0, 0.0, 0.0, 0.0)
    fs = float(sample_rate)
    f0 = min(WINAMP_BANDS_HZ[band_idx], fs * 0.45)
    a_lin = 10.0 ** (gain_db / 40.0)
    w0 = 2.0 * math.pi * f0 / fs
    cos_w0 = math.cos(w0)
    sin_w0 = math.sin(w0)
    if band_idx == 0:
        alpha = sin_w0 / math.sqrt(2.0)
        tsaa = 2.0 * math.sqrt(a_lin) * alpha
        b0 = a_lin * ((a_lin + 1.0) - (a_lin - 1.0) * cos_w0 + tsaa)
        b1 = 2.0 * a_lin * ((a_lin - 1.0) - (a_lin + 1.0) * cos_w0)
        b2 = a_lin * ((a_lin + 1.0) - (a_lin - 1.0) * cos_w0 - tsaa)
        a0 = (a_lin + 1.0) + (a_lin - 1.0) * cos_w0 + tsaa
        a1 = -2.0 * ((a_lin - 1.0) + (a_lin + 1.0) * cos_w0)
        a2 = (a_lin + 1.0) + (a_lin - 1.0) * cos_w0 - tsaa
    elif band_idx == 9:
        alpha = sin_w0 / math.sqrt(2.0)
        tsaa = 2.0 * math.sqrt(a_lin) * alpha
        b0 = a_lin * ((a_lin + 1.0) + (a_lin - 1.0) * cos_w0 + tsaa)
        b1 = -2.0 * a_lin * ((a_lin - 1.0) + (a_lin + 1.0) * cos_w0)
        b2 = a_lin * ((a_lin + 1.0) + (a_lin - 1.0) * cos_w0 - tsaa)
        a0 = (a_lin + 1.0) - (a_lin - 1.0) * cos_w0 + tsaa
        a1 = 2.0 * ((a_lin - 1.0) - (a_lin + 1.0) * cos_w0)
        a2 = (a_lin + 1.0) - (a_lin - 1.0) * cos_w0 - tsaa
    else:
        alpha = sin_w0 / (2.0 * 1.41)
        b0 = 1.0 + alpha * a_lin
        b1 = -2.0 * cos_w0
        b2 = 1.0 - alpha * a_lin
        a0 = 1.0 + alpha / a_lin
        a1 = -2.0 * cos_w0
        a2 = 1.0 - alpha / a_lin
    inv_a0 = 1.0 / a0
    return (b0 * inv_a0, b1 * inv_a0, b2 * inv_a0, a1 * inv_a0, a2 * inv_a0)


def process_channel(samples, coeffs_list, gain_lin: float):
    # Apply 10 cascaded Direct Form I biquad filters band-by-band (cache-friendly in Python)
    buf = [float(s) for s in samples]
    for (b0, b1, b2, a1, a2) in coeffs_list:
        x1 = 0.0
        x2 = 0.0
        y1 = 0.0
        y2 = 0.0
        out = [0.0] * len(buf)
        for i, x in enumerate(buf):
            y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
            x2 = x1
            x1 = x
            y2 = y1
            y1 = y
            out[i] = y
        buf = out

    # Apply master gain + soft-knee limiter + clamp to [-32768, 32767]
    knee = 28672.0
    headroom = 4095.0
    res = [0] * len(buf)
    for i, v in enumerate(buf):
        s = v * gain_lin
        if s > knee:
            ex = s - knee
            s = knee + (headroom * ex) / (ex + headroom)
        elif s < -knee:
            ex = -s - knee
            s = -knee - (headroom * ex) / (ex + headroom)
        iv = int(round(s))
        if iv > 32767:
            iv = 32767
        elif iv < -32768:
            iv = -32768
        res[i] = iv
    return res


def main() -> int:
    if len(sys.argv) < 3:
        print("usage: py_baseline.py <in.wav> <out.wav> [preset] [gain_db]", file=sys.stderr)
        return 2
    in_path = sys.argv[1]
    out_path = sys.argv[2]
    preset = sys.argv[3] if len(sys.argv) >= 4 else "rock"
    gain_db = float(sys.argv[4]) if len(sys.argv) >= 5 else 1.5

    with wave.open(in_path, "rb") as wf:
        channels = wf.getnchannels()
        sampwidth = wf.getsampwidth()
        sample_rate = wf.getframerate()
        nframes = wf.getnframes()
        raw = wf.readframes(nframes)

    if sampwidth != 2 or channels not in (1, 2):
        raise ValueError("only 16-bit mono/stereo PCM supported")

    total_samples = nframes * channels
    samples = struct.unpack(f"<{total_samples}h", raw)

    gains = PRESETS[preset]
    coeffs_list = [design_band(b, sample_rate, gains[b]) for b in range(10)]
    gain_lin = 10.0 ** (gain_db / 20.0)

    if channels == 2:
        left = process_channel(samples[0::2], coeffs_list, gain_lin)
        right = process_channel(samples[1::2], coeffs_list, gain_lin)
        interleaved = [0] * total_samples
        interleaved[0::2] = left
        interleaved[1::2] = right
    else:
        interleaved = process_channel(samples, coeffs_list, gain_lin)

    out_raw = struct.pack(f"<{total_samples}h", *interleaved)
    with wave.open(out_path, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(out_raw)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
