#!/usr/bin/env python3
"""Deterministically generates a 10-second 44.1 kHz 16-bit stereo musical chord + sweep WAV."""

import array
import math
import os
import sys
import wave

SAMPLE_RATE = 44100
CHANNELS = 2
SAMPLE_WIDTH = 2  # 16-bit PCM
DURATION_SECS = 10
NUM_FRAMES = SAMPLE_RATE * DURATION_SECS

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_PATH = os.path.join(ROOT_DIR, "bench", "fixtures", "test_10s.wav")


def main() -> int:
    os.makedirs(os.path.dirname(OUT_PATH), exist_ok=True)

    # Multi-tone musical chord spanning Winamp bands + logarithmic sweep (200 Hz -> 16000 Hz)
    # Frequencies chosen to produce rich stereo harmonic content across all 10 Winamp bands.
    two_pi = 2.0 * math.pi
    inv_sr = 1.0 / SAMPLE_RATE

    # Chord components: (freq_hz, amp_left, amp_right)
    tones = [
        (60.0,    0.19, 0.17),  # 60 Hz sub-bass
        (170.0,   0.15, 0.16),  # 170 Hz punchy bass
        (310.0,   0.13, 0.11),  # 310 Hz low-mid
        (600.0,   0.11, 0.13),  # 600 Hz mid
        (1000.0,  0.10, 0.10),  # 1 kHz presence
        (3000.0,  0.07, 0.08),  # 3 kHz upper-mid
        (6000.0,  0.05, 0.04),  # 6 kHz brilliance
        (12000.0, 0.035, 0.03), # 12 kHz air
        (14000.0, 0.025, 0.03), # 14 kHz shimmer
        (16000.0, 0.020, 0.022),# 16 kHz ultra-high
    ]

    # Precompute angular velocities for fast recurrence/trig
    tone_params = [(two_pi * f * inv_sr, al, ar) for (f, al, ar) in tones]

    # Logarithmic sweep from f0=200 Hz to f1=16000 Hz over T=10s:
    # phase(t) = 2*pi * f0 * (T / ln(f1/f0)) * (exp(t * ln(f1/f0) / T) - 1)
    f0 = 200.0
    f1 = 16000.0
    k = math.log(f1 / f0) / DURATION_SECS
    sweep_coeff = two_pi * f0 / k
    sweep_amp = 0.06

    fade_frames = int(0.05 * SAMPLE_RATE)  # 50 ms fade-in/out
    scale = 32767.0 * 0.88  # Leave headroom (~ -1.1 dBFS max)

    sin = math.sin
    exp = math.exp

    pcm = array.array("h")
    pcm.fromlist([0] * (NUM_FRAMES * CHANNELS))

    # Extract locals for speed in pure Python
    w0, al0, ar0 = tone_params[0]
    w1, al1, ar1 = tone_params[1]
    w2, al2, ar2 = tone_params[2]
    w3, al3, ar3 = tone_params[3]
    w4, al4, ar4 = tone_params[4]
    w5, al5, ar5 = tone_params[5]
    w6, al6, ar6 = tone_params[6]
    w7, al7, ar7 = tone_params[7]
    w8, al8, ar8 = tone_params[8]
    w9, al9, ar9 = tone_params[9]

    last_fade_start = NUM_FRAMES - fade_frames
    idx = 0

    for i in range(NUM_FRAMES):
        t = i * inv_sr

        s0 = sin(w0 * i)
        s1 = sin(w1 * i)
        s2 = sin(w2 * i)
        s3 = sin(w3 * i)
        s4 = sin(w4 * i)
        s5 = sin(w5 * i)
        s6 = sin(w6 * i)
        s7 = sin(w7 * i)
        s8 = sin(w8 * i)
        s9 = sin(w9 * i)

        sw_phase = sweep_coeff * (exp(k * t) - 1.0)
        sw_l = sin(sw_phase) * sweep_amp
        sw_r = sin(sw_phase + 0.35) * sweep_amp

        # Subtle musical rhythmic modulation (~2 Hz)
        mod = 0.85 + 0.15 * sin(two_pi * 2.0 * t)

        l_val = (al0 * s0 + al1 * s1 + al2 * s2 + al3 * s3
                 + al4 * s4 + al5 * s5 + al6 * s6 + al7 * s7
                 + al8 * s8 + al9 * s9 + sw_l) * mod
        r_val = (ar0 * s0 + ar1 * s1 + ar2 * s2 + ar3 * s3
                 + ar4 * s4 + ar5 * s5 + ar6 * s6 + ar7 * s7
                 + ar8 * s8 + ar9 * s9 + sw_r) * mod

        if i < fade_frames:
            env = i / fade_frames
            l_val *= env
            r_val *= env
        elif i >= last_fade_start:
            env = (NUM_FRAMES - 1 - i) / fade_frames
            l_val *= env
            r_val *= env

        li = int(l_val * scale)
        ri = int(r_val * scale)
        if li > 32767:
            li = 32767
        elif li < -32768:
            li = -32768
        if ri > 32767:
            ri = 32767
        elif ri < -32768:
            ri = -32768

        pcm[idx] = li
        pcm[idx + 1] = ri
        idx += 2

    if sys.byteorder != "little":
        pcm.byteswap()

    with wave.open(OUT_PATH, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())

    size = os.path.getsize(OUT_PATH)
    print(f"[gen_fixture] Wrote {OUT_PATH} ({size:,} bytes, {size / 1e6:.2f} MB, {NUM_FRAMES} frames @ {SAMPLE_RATE} Hz stereo)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
