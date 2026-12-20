#!/usr/bin/env python3
"""Deterministic stdlib-only generator for 3 musical 44.1 kHz 16-bit stereo demo tracks.

Tracks (all original, royalty-free, seamlessly loopable):
  1. 01_neon_drive.wav   - 15.0s, 128 BPM retro synthwave / chiptune groove (Am-F-C-G)
  2. 02_sub_pulse.wav    - 14.4s, 133.3 BPM punchy electro bassline groove (Em-C-D-Bm)
  3. 03_velvet_rhodes.wav - 12.0s, 80 BPM warm Rhodes jazz-lofi progression (Dm9-G13-Cmaj9-A7)
"""

import array
import math
import os
import sys
import time
import wave

SAMPLE_RATE = 44100
CHANNELS = 2
SAMPLE_WIDTH = 2

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TRACKS_DIR = os.path.join(ROOT_DIR, "demo", "tracks")

# Precomputed 4096-point sine wavetable for fast, clean synthesis
TABLE_SIZE = 4096
TABLE_MASK = TABLE_SIZE - 1
SIN_TABLE = [math.sin(2.0 * math.pi * i / TABLE_SIZE) for i in range(TABLE_SIZE)]


def midi_to_hz(note: float) -> float:
    return 440.0 * (2.0 ** ((note - 69.0) / 12.0))


def make_rng(seed: int):
    """Deterministic LCG pseudo-random generator in [-1.0, 1.0]."""
    state = seed & 0xFFFFFFFF

    def nxt() -> float:
        nonlocal state
        state = (1664525 * state + 1013904223) & 0xFFFFFFFF
        return (state / 2147483648.0) - 1.0

    return nxt


def render_kick(duration: float = 0.28, f_start: float = 155.0, f_end: float = 52.0,
                click: float = 0.22, punch: float = 1.0) -> list[float]:
    n = int(duration * SAMPLE_RATE)
    out = [0.0] * n
    phase = 0.0
    rng = make_rng(101)
    for i in range(n):
        t = i / SAMPLE_RATE
        freq = f_end + (f_start - f_end) * math.exp(-t * 36.0)
        phase += freq * TABLE_SIZE / SAMPLE_RATE
        env = math.exp(-t * 11.5)
        body = SIN_TABLE[int(phase) & TABLE_MASK] * env
        # Subtle 2nd harmonic warmth + transient click
        body += 0.18 * SIN_TABLE[int(phase * 2.0) & TABLE_MASK] * math.exp(-t * 28.0)
        trans = click * rng() * math.exp(-t * 220.0)
        s = math.tanh((body + trans) * (1.25 * punch))
        out[i] = s
    return out


def render_snare(duration: float = 0.24, tone_hz: float = 195.0,
                 noise_amt: float = 0.75, bright: float = 1.0) -> list[float]:
    n = int(duration * SAMPLE_RATE)
    out = [0.0] * n
    rng = make_rng(202)
    phase = 0.0
    prev_n = 0.0
    prev_hp = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        freq = tone_hz * (1.0 + 0.4 * math.exp(-t * 45.0))
        phase += freq * TABLE_SIZE / SAMPLE_RATE
        body = SIN_TABLE[int(phase) & TABLE_MASK] * math.exp(-t * 24.0) * 0.55
        white = rng()
        # High-pass emphasize for snappy wire sheen
        hp = 0.82 * (prev_hp + white - prev_n)
        prev_n = white
        prev_hp = hp
        noise = (0.35 * white + 0.65 * bright * hp) * math.exp(-t * 17.5) * noise_amt
        out[i] = math.tanh((body + noise) * 1.15)
    return out


def render_hat(duration: float = 0.09, decay: float = 52.0, metallic: float = 0.45) -> list[float]:
    n = int(duration * SAMPLE_RATE)
    out = [0.0] * n
    rng = make_rng(303 + int(duration * 1000))
    # Metallic partials around 6k, 9.2k, 12.1k, 14.3k, 16.1k Hz
    freqs = (6050.0, 9180.0, 12050.0, 14200.0, 16050.0)
    steps = [f * TABLE_SIZE / SAMPLE_RATE for f in freqs]
    phases = [0.0] * len(freqs)
    prev = 0.0
    prev_hp = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        white = rng()
        hp = 0.88 * (prev_hp + white - prev)
        prev = white
        prev_hp = hp
        metal = 0.0
        for idx in range(len(freqs)):
            phases[idx] += steps[idx]
            metal += SIN_TABLE[int(phases[idx]) & TABLE_MASK]
        metal *= 0.2
        env = math.exp(-t * decay)
        if i < 40:
            env *= i / 40.0
        out[i] = (0.62 * hp + metallic * metal) * env
    return out


def render_clap(duration: float = 0.22) -> list[float]:
    n = int(duration * SAMPLE_RATE)
    out = [0.0] * n
    rng = make_rng(404)
    bp_l = 0.0
    bp_h = 0.0
    prev = 0.0
    for i in range(n):
        t = i / SAMPLE_RATE
        w = rng()
        # Band-emphasize 1k-6k Hz
        hp = 0.78 * (bp_h + w - prev)
        prev = w
        bp_h = hp
        bp_l = bp_l + 0.42 * (hp - bp_l)
        # Triple micro-burst envelope
        env = (
            math.exp(-max(0.0, t) * 140.0)
            + 0.85 * (math.exp(-(t - 0.011) * 140.0) if t >= 0.011 else 0.0)
            + 0.9 * (math.exp(-(t - 0.022) * 19.0) if t >= 0.022 else 0.0)
        )
        out[i] = math.tanh(bp_l * env * 1.4)
    return out


def add_mono(buf_l: list[float], buf_r: list[float], samples: list[float],
             start_idx: int, gain_l: float, gain_r: float, total_frames: int) -> None:
    """Mixes a mono hit/note into stereo buffers with wrap-around for seamless looping."""
    for i, s in enumerate(samples):
        pos = (start_idx + i) % total_frames
        buf_l[pos] += s * gain_l
        buf_r[pos] += s * gain_r


def add_saw_note(buf_l: list[float], buf_r: list[float], freq: float,
                 start_sec: float, dur_sec: float, gain: float, pan: float,
                 total_frames: int, brightness: float = 1.0, detune: float = 0.004,
                 attack: float = 0.008, release: float = 0.06) -> None:
    """Band-limited additive detuned saw/poly synth note."""
    start_idx = int(start_sec * SAMPLE_RATE)
    n = int((dur_sec + release) * SAMPLE_RATE)
    n_hold = int(dur_sec * SAMPLE_RATE)
    n_att = max(1, int(attack * SAMPLE_RATE))
    n_rel = max(1, int(release * SAMPLE_RATE))

    gl = gain * math.cos((pan + 1.0) * math.pi * 0.25)
    gr = gain * math.sin((pan + 1.0) * math.pi * 0.25)

    # Harmonics up to ~15 kHz
    max_h = min(12, max(1, int(15500.0 / max(freq, 20.0))))
    h_amps = [(brightness ** (h - 1)) / (h ** 0.9) for h in range(1, max_h + 1)]
    norm = 1.0 / max(1.0, sum(h_amps) * 0.55)
    h_amps = [a * norm for a in h_amps]

    step1 = freq * (1.0 - detune) * TABLE_SIZE / SAMPLE_RATE
    step2 = freq * (1.0 + detune) * TABLE_SIZE / SAMPLE_RATE
    p1 = 0.0
    p2 = 0.0
    st = SIN_TABLE
    mask = TABLE_MASK

    for i in range(n):
        if i < n_att:
            env = i / n_att
        elif i < n_hold:
            env = 0.72 + 0.28 * math.exp(-(i - n_att) / (0.18 * SAMPLE_RATE))
        else:
            env = 0.72 * max(0.0, 1.0 - (i - n_hold) / n_rel)

        p1 += step1
        p2 += step2
        v1 = 0.0
        v2 = 0.0
        for h_idx, ha in enumerate(h_amps):
            h = h_idx + 1
            v1 += ha * st[int(p1 * h) & mask]
            v2 += ha * st[int(p2 * h) & mask]

        pos = (start_idx + i) % total_frames
        buf_l[pos] += (0.7 * v1 + 0.3 * v2) * env * gl
        buf_r[pos] += (0.3 * v1 + 0.7 * v2) * env * gr


def add_bass_note(buf_l: list[float], buf_r: list[float], freq: float,
                  start_sec: float, dur_sec: float, gain: float,
                  total_frames: int, res_bite: float = 0.7) -> None:
    """Punchy analog/FM bass note with snappy filter envelope."""
    start_idx = int(start_sec * SAMPLE_RATE)
    n = int((dur_sec + 0.03) * SAMPLE_RATE)
    n_hold = int(dur_sec * SAMPLE_RATE)
    n_att = max(1, int(0.004 * SAMPLE_RATE))
    n_rel = max(1, int(0.03 * SAMPLE_RATE))

    step = freq * TABLE_SIZE / SAMPLE_RATE
    p = 0.0
    st = SIN_TABLE
    mask = TABLE_MASK

    for i in range(n):
        t = i / SAMPLE_RATE
        if i < n_att:
            env = i / n_att
        elif i < n_hold:
            env = 0.78 + 0.22 * math.exp(-t * 14.0)
        else:
            env = 0.78 * max(0.0, 1.0 - (i - n_hold) / n_rel)

        # Decaying brightness envelope (simulates resonant LP filter closing)
        f_env = math.exp(-t * 11.0)
        p += step
        s1 = st[int(p) & mask]
        s2 = st[int(p * 2.0) & mask] * (0.45 + 0.35 * f_env)
        s3 = st[int(p * 3.0) & mask] * (0.20 + 0.42 * f_env * res_bite)
        s4 = st[int(p * 4.0) & mask] * (0.08 + 0.32 * f_env * res_bite)
        s6 = st[int(p * 6.0) & mask] * (0.20 * f_env * f_env * res_bite)
        val = math.tanh((s1 + s2 + s3 + s4 + s6) * 0.95) * env * gain

        pos = (start_idx + i) % total_frames
        buf_l[pos] += val
        buf_r[pos] += val


def add_chiptune_note(buf_l: list[float], buf_r: list[float], freq: float,
                      start_sec: float, dur_sec: float, gain: float, pan: float,
                      total_frames: int) -> None:
    """Crisp pulse-like lead / arpeggio note with gentle vibrato and stereo delay."""
    start_idx = int(start_sec * SAMPLE_RATE)
    n = int((dur_sec + 0.04) * SAMPLE_RATE)
    n_hold = int(dur_sec * SAMPLE_RATE)
    n_att = max(1, int(0.005 * SAMPLE_RATE))
    n_rel = max(1, int(0.04 * SAMPLE_RATE))

    gl = gain * math.cos((pan + 1.0) * math.pi * 0.25)
    gr = gain * math.sin((pan + 1.0) * math.pi * 0.25)

    base_step = freq * TABLE_SIZE / SAMPLE_RATE
    vib_step = 5.5 * TABLE_SIZE / SAMPLE_RATE
    p = 0.0
    vp = 0.0
    st = SIN_TABLE
    mask = TABLE_MASK

    for i in range(n):
        if i < n_att:
            env = i / n_att
        elif i < n_hold:
            env = 0.65 + 0.35 * math.exp(-i / (0.09 * SAMPLE_RATE))
        else:
            env = 0.65 * max(0.0, 1.0 - (i - n_hold) / n_rel)

        vp += vib_step
        vib = 1.0 + 0.0035 * st[int(vp) & mask]
        p += base_step * vib
        # 25% pulse-like harmonic blend (1, 2, 3, 5, 7)
        s = (
            1.00 * st[int(p) & mask]
            + 0.55 * st[int(p * 2.0) & mask]
            + 0.32 * st[int(p * 3.0) & mask]
            + 0.16 * st[int(p * 5.0) & mask]
            + 0.08 * st[int(p * 7.0) & mask]
        ) * 0.52 * env

        pos = (start_idx + i) % total_frames
        buf_l[pos] += s * gl
        buf_r[pos] += s * gr


def add_rhodes_note(buf_l: list[float], buf_r: list[float], freq: float,
                    start_sec: float, dur_sec: float, gain: float, pan: float,
                    total_frames: int) -> None:
    """Warm Fender Rhodes electric piano tine + bell attack + gentle stereo tremolo."""
    start_idx = int(start_sec * SAMPLE_RATE)
    n = int((dur_sec + 0.35) * SAMPLE_RATE)
    n_hold = int(dur_sec * SAMPLE_RATE)
    n_att = max(1, int(0.006 * SAMPLE_RATE))
    n_rel = max(1, int(0.35 * SAMPLE_RATE))

    step = freq * TABLE_SIZE / SAMPLE_RATE
    trem_step = 3.333 * TABLE_SIZE / SAMPLE_RATE
    p = 0.0
    tp = 0.0
    st = SIN_TABLE
    mask = TABLE_MASK

    gl_base = gain * math.cos((pan + 1.0) * math.pi * 0.25)
    gr_base = gain * math.sin((pan + 1.0) * math.pi * 0.25)

    for i in range(n):
        t = i / SAMPLE_RATE
        if i < n_att:
            env = i / n_att
        elif i < n_hold:
            env = math.exp(-t * 0.95)
        else:
            env = math.exp(-(n_hold / SAMPLE_RATE) * 0.95) * max(0.0, 1.0 - (i - n_hold) / n_rel)

        p += step
        tp += trem_step
        trem = st[int(tp) & mask]

        # Warm fundamental + subtle 2nd + characteristic Rhodes bell tine (3rd & 7th decaying quickly)
        bell_env = math.exp(-t * 14.0)
        warmth = math.exp(-t * 3.2)
        s = (
            1.00 * st[int(p) & mask]
            + 0.22 * warmth * st[int(p * 2.0) & mask]
            + 0.16 * bell_env * st[int(p * 3.0) & mask]
            + 0.10 * bell_env * st[int(p * 7.0) & mask]
        ) * 0.72 * env

        pos = (start_idx + i) % total_frames
        buf_l[pos] += s * gl_base * (1.0 + 0.18 * trem)
        buf_r[pos] += s * gr_base * (1.0 - 0.18 * trem)


def apply_stereo_delay(buf_l: list[float], buf_r: list[float], delay_sec: float,
                       wet: float, total_frames: int) -> None:
    """Ping-pong style subtle stereo echo wrapping cleanly for seamless loops."""
    d_l = int(delay_sec * SAMPLE_RATE)
    d_r = int(delay_sec * 1.5 * SAMPLE_RATE)
    orig_l = buf_l[:]
    orig_r = buf_r[:]
    for i in range(total_frames):
        buf_l[i] += orig_r[(i - d_l) % total_frames] * wet
        buf_r[i] += orig_l[(i - d_r) % total_frames] * (wet * 0.85)


def write_master_wav(path: str, buf_l: list[float], buf_r: list[float], target_peak: float = 0.86) -> None:
    """Applies gentle master glue saturation, normalizes to target_peak, and writes 16-bit stereo WAV."""
    n = len(buf_l)
    # Soft glue saturation
    for i in range(n):
        buf_l[i] = math.tanh(buf_l[i] * 0.92)
        buf_r[i] = math.tanh(buf_r[i] * 0.92)

    peak = 1e-9
    for i in range(n):
        al = abs(buf_l[i])
        ar = abs(buf_r[i])
        if al > peak:
            peak = al
        if ar > peak:
            peak = ar

    scale = (target_peak * 32767.0) / peak
    pcm = array.array("h", [0]) * (n * 2)
    idx = 0
    for i in range(n):
        li = int(buf_l[i] * scale)
        ri = int(buf_r[i] * scale)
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

    os.makedirs(os.path.dirname(path), exist_ok=True)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm.tobytes())


def generate_track_1_neon_drive(out_path: str) -> None:
    """15.0s, 128 BPM retro synthwave / chiptune groove (8 bars: Am - F - C - G x 2)."""
    bpm = 128.0
    beat = 60.0 / bpm          # 0.46875 s
    sixteenth = beat / 4.0     # 0.1171875 s
    bars = 8
    duration = bars * 4.0 * beat  # 15.000 s exact
    total_frames = int(round(duration * SAMPLE_RATE))

    buf_l = [0.0] * total_frames
    buf_r = [0.0] * total_frames

    kick = render_kick(0.28, 160.0, 56.0, click=0.26, punch=1.05)
    snare = render_snare(0.24, 195.0, noise_amt=0.78, bright=1.15)
    hat_c = render_hat(0.065, decay=62.0, metallic=0.50)
    hat_o = render_hat(0.18, decay=18.0, metallic=0.55)

    # Chord progression: Am, F, C, G (2 cycles = 8 bars)
    chords = [
        (45, [57, 60, 64, 67]),  # Am7
        (41, [53, 57, 60, 64]),  # Fmaj7
        (48, [55, 60, 64, 67]),  # C
        (43, [55, 59, 62, 67]),  # G
    ] * 2

    # Arpeggio pattern (indices into chord + octave)
    arp_steps = [0, 1, 2, 3, 2, 1, 3, 2, 0, 2, 3, 1, 2, 3, 2, 1]

    # Lead melody (bars 4..7 bring in a soaring hook)
    lead_bar_notes = [
        [(0, 76, 3), (3, 79, 3), (6, 76, 2), (8, 72, 4), (12, 74, 4)],  # bar 4 (Am)
        [(0, 76, 3), (3, 72, 3), (6, 69, 4), (10, 72, 3), (13, 74, 3)], # bar 5 (F)
        [(0, 76, 4), (4, 79, 4), (8, 84, 4), (12, 79, 4)],              # bar 6 (C)
        [(0, 74, 3), (3, 76, 3), (6, 79, 4), (10, 76, 3), (13, 74, 3)], # bar 7 (G)
    ]

    for bar in range(bars):
        bar_t = bar * 4.0 * beat
        bass_root, chord_notes = chords[bar]

        # 1. Lush warm synthwave pad (full bar)
        for ci, note in enumerate(chord_notes):
            pan = -0.55 + (ci / 3.0) * 1.10
            add_saw_note(
                buf_l, buf_r, midi_to_hz(note),
                bar_t, 4.0 * beat - 0.04, gain=0.11, pan=pan,
                total_frames=total_frames, brightness=0.82, detune=0.0045,
                attack=0.05, release=0.14,
            )

        # 2. Driving 8th-note synthwave octave bassline
        for step8 in range(8):
            t = bar_t + step8 * (beat * 0.5)
            n_midi = bass_root if (step8 % 2 == 0) else (bass_root + 12)
            # Small octave-down sub weight on downbeats
            add_bass_note(
                buf_l, buf_r, midi_to_hz(n_midi),
                t, beat * 0.42, gain=0.36 if step8 % 2 == 0 else 0.28,
                total_frames=total_frames, res_bite=0.72,
            )

        # 3. 16th-note chiptune arpeggio
        for s16 in range(16):
            t = bar_t + s16 * sixteenth
            c_idx = arp_steps[s16]
            note = chord_notes[c_idx] + (12 if (s16 % 4 == 3) else 0)
            pan = -0.45 if (s16 % 2 == 0) else 0.45
            add_chiptune_note(
                buf_l, buf_r, midi_to_hz(note),
                t, sixteenth * 0.72, gain=0.145, pan=pan,
                total_frames=total_frames,
            )

        # 4. Soaring melody in second half (bars 4..7)
        if bar >= 4:
            for s16, note, len16 in lead_bar_notes[bar - 4]:
                t = bar_t + s16 * sixteenth
                add_chiptune_note(
                    buf_l, buf_r, midi_to_hz(note),
                    t, len16 * sixteenth * 0.88, gain=0.19, pan=0.12,
                    total_frames=total_frames,
                )

        # 5. Four-on-the-floor kick, gated snare, 16th hats
        for b in range(4):
            bt = bar_t + b * beat
            add_mono(buf_l, buf_r, kick, int(bt * SAMPLE_RATE), 0.58, 0.58, total_frames)
            if b in (1, 3):
                add_mono(buf_l, buf_r, snare, int(bt * SAMPLE_RATE), 0.40, 0.38, total_frames)

        for s16 in range(16):
            ht = bar_t + s16 * sixteenth
            pos = int(ht * SAMPLE_RATE)
            if s16 % 4 == 2:
                add_mono(buf_l, buf_r, hat_o, pos, 0.24, 0.28, total_frames)
            else:
                accent = 0.22 if (s16 % 2 == 0) else 0.13
                add_mono(buf_l, buf_r, hat_c, pos, accent * 1.1, accent * 0.9, total_frames)

    apply_stereo_delay(buf_l, buf_r, delay_sec=sixteenth * 3.0, wet=0.18, total_frames=total_frames)
    write_master_wav(out_path, buf_l, buf_r)


def generate_track_2_sub_pulse(out_path: str) -> None:
    """14.4s, 133.333 BPM punchy electro bassline groove (8 bars: Em - C - D - Bm x 2)."""
    beat = 0.45                # 133.333 BPM
    sixteenth = beat / 4.0     # 0.1125 s
    bars = 8
    duration = bars * 4.0 * beat  # 14.400 s exact
    total_frames = int(round(duration * SAMPLE_RATE))

    buf_l = [0.0] * total_frames
    buf_r = [0.0] * total_frames

    kick = render_kick(0.30, 148.0, 48.0, click=0.30, punch=1.18)
    snare = render_snare(0.20, 220.0, noise_amt=0.72, bright=1.25)
    clap = render_clap(0.21)
    hat_c = render_hat(0.055, decay=70.0, metallic=0.60)
    hat_o = render_hat(0.19, decay=16.0, metallic=0.65)

    # Syncopated electro bass patterns per bar (step16, midi_note, dur16)
    bass_bars = [
        [(0, 40, 2), (3, 40, 2), (6, 43, 2), (8, 47, 2), (10, 45, 2), (12, 43, 2), (14, 40, 2)],  # Em
        [(0, 36, 2), (3, 36, 2), (6, 40, 2), (8, 43, 2), (10, 48, 2), (12, 43, 2), (14, 40, 2)],  # C
        [(0, 38, 2), (3, 38, 2), (6, 42, 2), (8, 45, 2), (10, 50, 2), (12, 45, 2), (14, 42, 2)],  # D
        [(0, 35, 2), (3, 35, 2), (6, 38, 2), (8, 42, 2), (10, 47, 2), (12, 42, 2), (14, 40, 2)],  # Bm
    ] * 2

    stab_chords = [
        [52, 55, 59, 64],  # Em
        [48, 52, 55, 60],  # C
        [50, 54, 57, 62],  # D
        [47, 50, 54, 59],  # Bm
    ] * 2

    kick_steps = (0, 3, 6, 10, 12)
    stab_steps = (2, 7, 11, 14)

    for bar in range(bars):
        bar_t = bar * 4.0 * beat

        # 1. Punchy sub-heavy syncopated electro bass
        for s16, midi_n, len16 in bass_bars[bar]:
            t = bar_t + s16 * sixteenth
            add_bass_note(
                buf_l, buf_r, midi_to_hz(midi_n),
                t, len16 * sixteenth * 0.84, gain=0.48,
                total_frames=total_frames, res_bite=1.05,
            )

        # 2. Funky stereo saw chord stabs
        for si, s16 in enumerate(stab_steps):
            t = bar_t + s16 * sixteenth
            pan = -0.5 if (si % 2 == 0) else 0.5
            for note in stab_chords[bar]:
                add_saw_note(
                    buf_l, buf_r, midi_to_hz(note),
                    t, sixteenth * 1.15, gain=0.115, pan=pan,
                    total_frames=total_frames, brightness=0.92, detune=0.005,
                    attack=0.005, release=0.07,
                )

        # 3. High synth vocal-range pluck riff on alternating bars
        if bar % 2 == 1:
            riff = [(0, 71, 2), (2, 74, 2), (5, 76, 3), (8, 74, 2), (11, 71, 2), (13, 67, 3)]
            for s16, note, len16 in riff:
                add_chiptune_note(
                    buf_l, buf_r, midi_to_hz(note),
                    bar_t + s16 * sixteenth, len16 * sixteenth * 0.78,
                    gain=0.14, pan=-0.25 if s16 < 8 else 0.25,
                    total_frames=total_frames,
                )

        # 4. Electro drums: punchy kick, crisp snare + clap on 2 & 4, brisk 16th hats
        for ks in kick_steps:
            add_mono(buf_l, buf_r, kick, int((bar_t + ks * sixteenth) * SAMPLE_RATE),
                     0.64, 0.64, total_frames)

        for sn_step in (4, 12):
            pos = int((bar_t + sn_step * sixteenth) * SAMPLE_RATE)
            add_mono(buf_l, buf_r, snare, pos, 0.34, 0.34, total_frames)
            add_mono(buf_l, buf_r, clap, pos, 0.30, 0.36, total_frames)

        for s16 in range(16):
            pos = int((bar_t + s16 * sixteenth) * SAMPLE_RATE)
            if s16 in (2, 10, 14):
                add_mono(buf_l, buf_r, hat_o, pos, 0.25, 0.29, total_frames)
            else:
                acc = 0.24 if (s16 % 4 == 0) else 0.14
                add_mono(buf_l, buf_r, hat_c, pos, acc * 0.9, acc * 1.15, total_frames)

    apply_stereo_delay(buf_l, buf_r, delay_sec=sixteenth * 3.0, wet=0.15, total_frames=total_frames)
    write_master_wav(out_path, buf_l, buf_r)


def generate_track_3_velvet_rhodes(out_path: str) -> None:
    """12.0s, 80 BPM warm Rhodes jazz/lofi progression (4 bars: Dm9 - G13 - Cmaj9 - A7#5)."""
    bpm = 80.0
    beat = 60.0 / bpm          # 0.75 s
    eighth = beat / 2.0        # 0.375 s
    bars = 4
    duration = bars * 4.0 * beat  # 12.000 s exact
    total_frames = int(round(duration * SAMPLE_RATE))

    buf_l = [0.0] * total_frames
    buf_r = [0.0] * total_frames

    kick = render_kick(0.28, 128.0, 54.0, click=0.12, punch=0.88)
    snare = render_snare(0.22, 180.0, noise_amt=0.62, bright=0.85)
    hat_c = render_hat(0.06, decay=68.0, metallic=0.35)
    hat_o = render_hat(0.16, decay=22.0, metallic=0.40)

    # Rich jazz voicings: (bass_root, chord_notes, melody_notes)
    progression = [
        (38, [53, 57, 60, 64, 67], [(0.0, 72, 1.4), (1.5, 74, 1.0), (2.75, 76, 1.1)]),   # Dm9
        (43, [53, 59, 64, 67, 69], [(0.0, 74, 1.3), (1.5, 71, 1.1), (2.75, 69, 1.1)]),   # G13
        (36, [52, 55, 59, 62, 67], [(0.0, 71, 1.5), (1.75, 72, 1.0), (3.0, 76, 0.9)]),   # Cmaj9
        (45, [55, 61, 65, 69, 71], [(0.0, 73, 1.4), (1.5, 76, 1.0), (2.75, 74, 1.1)]),   # A7#5
    ]

    for bar in range(bars):
        bar_t = bar * 4.0 * beat
        bass_root, voicing, melody = progression[bar]

        # 1. Warm Rhodes chords (arpeggiated micro-strum on beat 1 + gentle comp on beat 3.5)
        for ci, note in enumerate(voicing):
            pan = -0.45 + (ci / max(1, len(voicing) - 1)) * 0.90
            strum = ci * 0.018
            add_rhodes_note(
                buf_l, buf_r, midi_to_hz(note),
                bar_t + strum, 2.8 * beat, gain=0.145, pan=pan,
                total_frames=total_frames,
            )
            # Soft re-voicing comp on beat 3.5
            add_rhodes_note(
                buf_l, buf_r, midi_to_hz(note),
                bar_t + 3.0 * beat + strum * 0.7, 0.95 * beat, gain=0.095, pan=-pan * 0.7,
                total_frames=total_frames,
            )

        # 2. Expressive bell-like Rhodes top melody
        for m_beat, note, m_dur in melody:
            add_rhodes_note(
                buf_l, buf_r, midi_to_hz(note),
                bar_t + m_beat * beat, m_dur * beat, gain=0.175, pan=0.18,
                total_frames=total_frames,
            )

        # 3. Round warm bassline (root, fifth, walking approach)
        bass_events = [
            (0.0, bass_root, 1.6),
            (2.0, bass_root + 7, 0.85),
            (3.0, bass_root + 5, 0.85),
        ]
        for b_off, note, b_dur in bass_events:
            add_bass_note(
                buf_l, buf_r, midi_to_hz(note),
                bar_t + b_off * beat, b_dur * beat, gain=0.38,
                total_frames=total_frames, res_bite=0.22,
            )

        # 4. Laid-back swung boom-bap groove
        for kb in (0.0, 1.75, 2.5):
            add_mono(buf_l, buf_r, kick, int((bar_t + kb * beat) * SAMPLE_RATE),
                     0.48, 0.48, total_frames)
        for sb in (1.0, 3.0):
            add_mono(buf_l, buf_r, snare, int((bar_t + sb * beat) * SAMPLE_RATE),
                     0.30, 0.28, total_frames)

        # Gentle swung 8th hi-hats
        for e in range(8):
            swing = 0.045 * beat if (e % 2 == 1) else 0.0
            ht = bar_t + e * eighth + swing
            pos = int(ht * SAMPLE_RATE)
            if e == 7:
                add_mono(buf_l, buf_r, hat_o, pos, 0.16, 0.19, total_frames)
            else:
                acc = 0.17 if (e % 2 == 0) else 0.11
                add_mono(buf_l, buf_r, hat_c, pos, acc * 1.05, acc * 0.92, total_frames)

    apply_stereo_delay(buf_l, buf_r, delay_sec=beat * 0.75, wet=0.14, total_frames=total_frames)
    write_master_wav(out_path, buf_l, buf_r)


TRACK_SPECS = [
    ("01_neon_drive.wav", "Neon Drive (Synthwave 128 BPM)", generate_track_1_neon_drive),
    ("02_sub_pulse.wav", "Sub Pulse (Electro Bass 133 BPM)", generate_track_2_sub_pulse),
    ("03_velvet_rhodes.wav", "Velvet Rhodes (Lo-Fi Piano 80 BPM)", generate_track_3_velvet_rhodes),
]


def ensure_tracks(force: bool = False) -> None:
    os.makedirs(TRACKS_DIR, exist_ok=True)
    for filename, title, fn in TRACK_SPECS:
        path = os.path.join(TRACKS_DIR, filename)
        if not force and os.path.isfile(path) and os.path.getsize(path) > 44:
            continue
        t0 = time.monotonic()
        fn(path)
        dt = time.monotonic() - t0
        sz = os.path.getsize(path)
        print(f"[generate_tracks] {filename} ({title}) -> {sz:,} bytes in {dt:.2f}s")


def main() -> int:
    force = "--force" in sys.argv
    ensure_tracks(force=force)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
