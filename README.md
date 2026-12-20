# rattle-winamp

[中文文档 (README.zh-CN.md)](README.zh-CN.md) | [Engineering Devlog (DEVLOG.md)](DEVLOG.md)

A modern, ultra-lightweight "Winamp" audio processing kernel written in Anthropic's [Rattle](https://github.com/anthropics/rattle) programming language.

> **Live Demo:** [**https://leondu.com/rattle-winamp/**](https://leondu.com/rattle-winamp/) — runs the real **345 KiB** compiled `rattle-winamp-o3` Linux binary live on the server: every preset switch, EQ slider drag, and WAV upload executes Rattle in real time (protected with a 5 MB upload cap, 120 s max duration, and per-IP rate limiting).

[![Rattle-Winamp Demo](assets/winamp-demo.gif)](https://leondu.com/rattle-winamp/)

- **v0.1 (current):** x86-64 Linux fixed-point DSP core + CLI (`260.9 KiB` initial v0.1 CLI / `345.1 KiB` with `render` + frame-by-frame Goertzel JSON, `0.216 ms` cold start, `1.19 MB` idle RSS, `331.0x` realtime 10-band EQ + limiter on 44.1 kHz stereo WAV) + interactive **Classic Winamp 2.x Web Player Demo** backed 100% by the real compiled Rattle binary.
- **Direction:** Keep the audio DSP and parsing core small, statically compiled, and contract-annotated in Rattle; later wrap it in a thin native macOS Swift/AppKit + CoreAudio desktop shell.

---

## Interactive Classic Winamp 2.x Web Demo

Try it online at [**https://leondu.com/rattle-winamp/**](https://leondu.com/rattle-winamp/) (backed live by the real 345 KiB `rattle-winamp-o3` binary on the server, with a 5 MB WAV upload cap, 120 s max duration, per-IP rate limiting, bounded concurrency, and a 5 s subprocess timeout), or run the zero-dependency local web player (Python 3 stdlib only, offline, zero CDN) with one command:

```bash
./demo/run.sh
```

`demo/run.sh` builds the Rattle binary via `./scripts/build.sh` if missing, deterministically synthesizes 3 royalty-free 44.1 kHz 16-bit stereo demo tracks (`demo/generate_tracks.py`), picks a free port (or `$PORT`), and prints the local URL (append `?demo=1` for the automated 14-second showcase, or `?record=1` for tightly framed capture).

### Web Demo Architecture (100% Real Rattle Backend)

```
demo/index.html (Classic Winamp 2.x UI: Main + 10-Band EQ + Playlist + Telemetry)
       │  HTTP JSON / WAV (Web Audio sample-accurate playback + Goertzel canvas)
       ▼
demo/server.py (Python 3 stdlib ThreadingHTTPServer)
       │  vfork+wait4 via bench/measure (unpolluted child Peak RSS)
       ▼
build/rattle-winamp-o3-stripped render <in.wav> <out.wav> --bands ... --gain ... --fps 25
       │  10-band Q24 biquad EQ + Q15 preamp + soft limiter + 25 fps Q24 Goertzel spectrum
       ▼
Processed WAV + frame-by-frame 10-band spectrum + live telemetry (DSP ms, realtime x, RSS, binary size)
```

Every slider move, preset switch (`Flat`, `Rock`, `Bass Boost`, `Vocal`, `Classic`), EQ toggle, or dropped local 16-bit `.wav` invokes the **real compiled Rattle binary** via its `render` subcommand — nothing is faked in JavaScript:

- `GET /` — Self-contained classic Winamp 2.x UI (`demo/index.html`)
- `GET /api/tracks` — Track catalog, kernel preset curves, and live stripped binary size
- `GET /api/track/<id>.wav` — Original WAV audio (with HTTP `Range` support)
- `POST /api/upload` — Validates and stages a user-dropped 16-bit PCM `.wav`
- `POST /api/render` — Invokes `rattle-winamp render`, returns processed `audio_url`, 25 fps 10-band Goertzel `frames`, and live `telemetry` (`dsp_ms`, `eq_ms`, `spectrum_ms`, `realtime_x`, `peak_rss_mb`, `binary_size_kib`)
- `GET /api/rendered/<token>.wav` — Streams the Rattle-processed WAV (with HTTP `Range` support)

Verify a running demo server with the stdlib smoke test:

```bash
python3 demo/test_demo.py http://127.0.0.1:8765
```

---

## Architecture

```
                         +-----------------------------+
                         |        src/main.rt          |
                         |  CLI: version / selftest /  |
                         |  info / spectrum / process  |
                         |  / bench  (#[unconfined])   |
                         +--------------+--------------+
                                        |
         +------------------------------+------------------------------+
         |                              |                              |
         v                              v                              v
+------------------+          +-------------------+          +--------------------+
|   src/wav.rt     |          |    src/eq.rt      |          |  src/spectrum.rt   |
| RIFF/WAVE 16-bit |          | Classic Winamp    |          | 10-Band Q24        |
| PCM parser,      |          | 10-Band Q24       |          | Goertzel analyzer  |
| validator,       |          | biquad EQ (7      |          | (Hann-windowed) +  |
| writer & stats   |          | presets) + gain   |          | ASCII visualizer   |
+--------+---------+          +---------+---------+          +---------+----------+
         |                              |                              |
         +------------------------------+------------------------------+
                                        |
                                        v
                         +-----------------------------+
                         |         src/dsp.rt          |
                         | Pure #[total] fixed-point   |
                         | primitives: Q8/Q15/Q24 math,|
                         | saturating ops, soft-knee   |
                         | limiter, PCM clamping       |
                         +--------------+--------------+
                                        |
                         specs & proof stubs (Bazel / AnTT)
                  specs/Lib.antt  |  proofs/Invariants.antt  |  proofs/Lib.antt
```

### Module Breakdown

| Path | Lines | Role |
| :--- | ---: | :--- |
| `src/dsp.rt` | 150 | Pure (`#[total]`) fixed-point primitives: `clamp_i16`, `clamp_i32`, `clamp_signal_q8`, `sat_add_i32`, `mul_q24`, `apply_gain_q15`, rational `soft_limit_i16`, `db_to_q15`, `abs_i16_to_u16`. |
| `src/wav.rt` | 349 | RIFF/WAVE 16-bit mono/stereo PCM parser (skips `JUNK`/`LIST`/`INFO` chunks with 2-byte word alignment), parameter validator, 44-byte header encoder, peak/RMS dBFS stats. |
| `src/eq.rt` | 352 | Classic Winamp 10-band graphic EQ (`60, 170, 310, 600, 1k, 3k, 6k, 12k, 14k, 16k Hz`): RBJ low-shelf (band 0), peaking EQ (bands 1–8), high-shelf (band 9), Direct Form I Q24 biquad on a Q8 internal path, 7 presets (`flat`, `rock`, `bass`, `pop`, `vocal`, `club`, `jazz`), Q15 master gain, soft limiter. |
| `src/spectrum.rt` | 501 | Hann-windowed Q24 Goertzel 10-band spectrum analyzer (`analyze_spectrum` ASCII renderer + `analyze_spectrum_frames` 25 fps frame-by-frame analyzer for the web demo). |
| `src/main.rt` | 889 | CLI frontend (`version`, `selftest`, `info`, `spectrum`, `process`, `render`, `bench`) and 5-part built-in self-test suite. |
| `demo/` | — | Classic Winamp 2.x web player (`index.html`), stdlib HTTP bridge (`server.py`), deterministic 3-track WAV synthesizer (`generate_tracks.py`), launcher (`run.sh`), and smoke test (`test_demo.py`). |
| `specs/Lib.antt` | 63 | Mathematical specifications (`pcm_min`/`pcm_max`, `in_signal_bounds`, `clamp_i16`, `valid_wav_params`, `u16_le`/`u32_le`, `bar_in_bounds`). |
| `proofs/Invariants.antt` | 40 | Loop invariants and termination measures for `wav`, `eq`, and `spectrum` loops. |
| `proofs/Lib.antt` | 55 | Default tactic configuration (`auto`, `signed`, list lemmas) and proof obligation checklist. |
| `BUILD.bazel` | 7 | `rattle_binary(name = "rattle_winamp", o3 = True, deps = ["@rattle//library/std"])` target for full Bazel verification. |
| `bench/` & `scripts/` | — | `measure.c` (`vfork`+`wait4` harness), `py_baseline.py`, `results.json`, `build.sh`, `gen_fixture.py`, `bench.py`. |

Total Rattle + AnTT + Bazel source: **1,823 lines** (`1,658` lines in `src/*.rt`, `165` lines in `specs/`, `proofs/`, and `BUILD.bazel`).

---

## Real Benchmark Results

All numbers below come directly from [`bench/results.json`](bench/results.json) (recorded `2026-12-20T04:23:36Z`).

**Host & Fixture:**
- **CPU / OS:** `Intel(R) Xeon(R) Processor` (8 vCPU, x86_64), `Linux 6.12.94+` (`glibc 2.41`)
- **Tooling:** Rattle precompiled `3237c14-1`, `gcc 14.2.0`, `ffmpeg 7.1.5`, `Python 3.13.5`
- **Fixture:** `bench/fixtures/test_10s.wav` — `1,764,044` bytes (`10.0 s`, 44.1 kHz, 16-bit stereo PCM, 441,000 frames / 882,000 samples)
- **Workload:** Classic Winamp `rock` 10-band EQ preset + `+1.5 dB` master gain + soft limiter

### Compilation & Binary Size

| Metric | Wall Time | Peak RSS | Binary Size |
| :--- | ---: | ---: | ---: |
| `rattle build --unproved` (dev) | `37.61 ms` | `59.14 MB` (`60,556 KB`) | `286,824 B` (`280.1 KiB`) |
| `rattle build --unproved -O3` | `155.32 ms` | `133.16 MB` (`136,356 KB`) | `287,272 B` (`280.5 KiB`) |
| `strip` on `-O3` binary | — | — | `267,192 B` (`260.9 KiB`, static ELF64 PIE) |

### Cold Start & Audio Processing

| Benchmark | Runs | Median Wall | Realtime | Median Peak RSS |
| :--- | ---: | ---: | ---: | ---: |
| Cold start: `rattle-winamp-o3 version` | 5 | `0.302 ms` | — | `1.19 MB` (`1,220 KB`) |
| Cold start: `rattle-winamp-o3-stripped version` | 5 | `0.216 ms` | — | `1.19 MB` (`1,220 KB`) |
| **10s WAV pipeline:** `rattle-winamp-o3 process` (`rock`, `+1.5 dB`) | 5 | **`30.21 ms`** | **`331.0x`** | **`5.29 MB`** (`5,420 KB`) |
| 10s WAV pipeline: `rattle-winamp-dev process` (`rock`, `+1.5 dB`) | 5 | `36.74 ms` | `272.2x` | `5.29 MB` (`5,412 KB`) |
| 10s WAV pipeline: `ffmpeg` 10-band `equalizer` + `volume` + `alimiter` | 3 | `109.45 ms` | `91.4x` | `56.59 MB` (`57,944 KB`) |
| 10s WAV pipeline: `python3` stdlib (`wave`+`struct`) 10-band EQ + limiter | 3 | `1003.29 ms` | `10.0x` | `115.05 MB` (`117,808 KB`) |
| **In-memory 100s DSP:** `rattle-winamp-o3 bench` (10x 10s stereo) | 3 | **`210.34 ms`** | **`475.4x`** | **`3.54 MB`** (`3,628 KB`) |

Summary comparisons on the 10-second full WAV pipeline (disk read + decode + 10-band EQ + gain + limiter + WAV encode + disk write):
- vs. `ffmpeg 7.1.5`: **3.62x faster** wall time (`30.21 ms` vs `109.45 ms`) and **10.7x lower** peak RSS (`5.29 MB` vs `56.59 MB`). Note that `ffmpeg` is a general-purpose multimedia framework with substantial filtergraph and shared-library initialization overhead; `rattle-winamp` is a single-purpose statically linked binary.
- vs. Pure Python stdlib (`bench/py_baseline.py`): **33.2x faster** wall time (`30.21 ms` vs `1003.29 ms`) and **21.7x lower** peak RSS (`5.29 MB` vs `115.05 MB`).

### Measurement Methodology

All timings and peak RSS figures are captured with [`bench/measure.c`](bench/measure.c), a 29-line C wrapper using `vfork()` + `execvp()` + `wait4()` + `CLOCK_MONOTONIC`. Using `vfork()` instead of Python's `subprocess` (`fork()` + `os.wait4()`) avoids a known Linux `ru_maxrss` measurement pitfall where `fork()` inherits the parent Python interpreter's ~11 MB RSS and `execve()` never resets the child's high-water mark.

---

## CLI Output Preview

Actual output from running `./build/rattle-winamp-o3 spectrum bench/fixtures/test_10s.wav`:

```text
Spectrum for: bench/fixtures/test_10s.wav (44100 Hz, 2 ch)
+--------------------------------------------------------------------------+
| WINAMP 10-BAND SPECTRUM ANALYZER (16 windows x 4096 samples)            |
+--------------------------------------------------------------------------+
|   0dB |  .     .     .     .     .     .     .     .     .     .         |
|  -5dB |  .     .     .     .     .     .     .     .     .     .         |
| -10dB |  .     .     .     .     .     .     .     .     .     .         |
| -15dB | ===    .     .     .     .     .     .     .     .     .         |
| -20dB | ###   ===   ===   ===    .     .     .     .     .     .         |
| -25dB | ###   ###   ###   ###   ===   ===    .     .     .     .         |
| -30dB | ###   ###   ###   ###   ###   ###   ===   ===    .     .         |
| -35dB | ###   ###   ###   ###   ###   ###   ###   ###   ===   ===        |
| -40dB | ###   ###   ###   ###   ###   ###   ###   ###   ###   ###        |
| -45dB | ###   ###   ###   ###   ###   ###   ###   ###   ###   ###        |
| -50dB | ###   ###   ###   ###   ###   ###   ###   ###   ###   ###        |
| -55dB | ###   ###   ###   ###   ###   ###   ###   ###   ###   ###        |
+-------+------------------------------------------------------------------+
|  Hz   |  60   170   310   600    1k    3k    6k   12k   14k   16k        |
|  dB   |-17.5 -18.8 -21.1 -21.1 -22.6 -25.1 -29.6 -32.4 -33.9 -36.2       |
+--------------------------------------------------------------------------+
```

---

## Formal Verification Status & Honest Boundary

Rattle is designed for formally verified systems programming, so this repository states explicitly what is and is not verified today.

### What IS implemented today (v0.1)
- All pure audio DSP, WAV parsing/encoding, EQ, and Goertzel routines across `src/dsp.rt`, `src/wav.rt`, `src/eq.rt`, and `src/spectrum.rt` are written in plain Rattle and annotated with `#[total]` (in Rattle, `#[total]` is strictly stronger than `#[never_panics]`: it asserts no panics, termination, and no I/O). CLI I/O entrypoints are explicitly isolated with `#[unconfined]`.
- Explicit `requires` / `ensures` contracts are written directly on core primitives (25 `requires` and 19 `ensures` clauses across the 4 core modules), covering 16-bit PCM bounds, Q24/Q8 overflow freedom, soft-limiter output bounds, WAV slice bounds, header length invariants, and spectrum bar height bounds.
- Companion prover files — [`specs/Lib.antt`](specs/Lib.antt), [`proofs/Invariants.antt`](proofs/Invariants.antt), [`proofs/Lib.antt`](proofs/Lib.antt), and [`BUILD.bazel`](BUILD.bazel) — are structured to match Rattle's Bazel `rattle_binary` verification layout.

### What is NOT yet formally checked on this machine
- The binaries in v0.1 are built with the community precompiled package `oh-meh/rattle-unofficial-build` (release `3237c14-1`, built from `anthropics/rattle@3237c14`). That package distributes compiled stdlib `.rti`/`.rto` artifacts without `checked_logic` or stdlib `.contracts`/`.theorem` files, and `RattleCallTable` is generated during a full Bazel source build (`call_table.bzl` from `x86-model`).
- Consequently, v0.1 compiles via `rattle build --unproved -O3` (and `rattle build --unproved` for dev). **AnTT / Bazel `verdict` proof checking has NOT yet been executed against these `.rt` contracts and `.antt` specs/proofs.** Full Bazel `verdict` verification on a 32 GiB+ build host is tracked as the next milestone (v0.2).

---

## Quickstart & Reproduce Benchmarks

Requires the Rattle compiler (`RATTLE_BIN` / `RATTLE_LIB`, defaulting to `~/.local/rattle/bin/rattle` and `~/.local/rattle/lib`), `gcc`, `python3`, and optionally `ffmpeg` (for the benchmark baseline).

```bash
# 1. Build bench/measure and rattle-winamp (dev, -O3, stripped -O3)
./scripts/build.sh

# 2. Run built-in self-tests (5/5: fixed-point/limiter, WAV round-trip + JUNK/LIST chunks, EQ presets, Goertzel, custom-band render + frame spectrum)
./build/rattle-winamp-o3 selftest

# 3. Generate deterministic 10-second 44.1 kHz 16-bit stereo WAV fixture
python3 scripts/gen_fixture.py

# 4. Inspect WAV metadata and render 10-band Winamp ASCII spectrum
./build/rattle-winamp-o3 info bench/fixtures/test_10s.wav
./build/rattle-winamp-o3 spectrum bench/fixtures/test_10s.wav

# 5. Process WAV through 10-band EQ + master gain + soft limiter
./build/rattle-winamp-o3 process \
  bench/fixtures/test_10s.wav \
  bench/out/processed.wav \
  --preset rock --gain 1.5

# 5b. Render WAV with custom 10-band gains + JSON 25 fps Goertzel spectrum + DSP timing
./build/rattle-winamp-o3 render \
  bench/fixtures/test_10s.wav \
  bench/out/custom.wav \
  --bands 6,5,4,2,0,-1,-1.5,-1.5,-1,0 --gain 1.0 --fps 25

# 6. Run full reproducible benchmark suite (writes bench/results.json)
python3 scripts/bench.py

# 7. Launch the classic Winamp 2.x web player demo
./demo/run.sh
```

If your Rattle toolchain lives elsewhere, override the paths:

```bash
RATTLE_BIN=/path/to/rattle RATTLE_LIB=/path/to/rattle/lib ./scripts/build.sh
RATTLE_BIN=/path/to/rattle RATTLE_LIB=/path/to/rattle/lib python3 scripts/bench.py
```

---

## Roadmap

- **v0.1 (Done):** x86-64 Linux fixed-point DSP kernel + CLI (`WAV` 16-bit PCM, 10-band Q24 Winamp EQ + 7 presets, soft-knee limiter, 10-band Goertzel ASCII spectrum, `vfork`+`wait4` benchmark suite, contract & `.antt` layout).
- **v0.2 (Next):** Full Bazel `verdict` formal proof verification on a 32 GiB+ host (discharging every `requires`/`ensures` and loop measure in `specs/Lib.antt`, `proofs/Invariants.antt`, and `proofs/Lib.antt`), plus FLAC and MP3 decoding support.
- **v0.3 (Planned):** Native macOS desktop player with a thin Swift/AppKit + CoreAudio UI shell over the compiled Rattle DSP core, plus real-world RSS / startup / CPU comparisons against Electron-based players and Spotify Desktop.

---

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
