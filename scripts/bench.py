#!/usr/bin/env python3
"""Reproducible benchmark suite for rattle-winamp v0.1 using bench/measure (vfork+wait4)."""

import datetime
import json
import os
import platform
import re
import statistics
import subprocess
import sys

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RATTLE_BIN = os.environ.get("RATTLE_BIN", os.path.expanduser("~/.local/rattle/bin/rattle"))
RATTLE_LIB = os.environ.get("RATTLE_LIB", os.path.expanduser("~/.local/rattle/lib"))

MEASURE_BIN = os.path.join(ROOT_DIR, "bench", "measure")
FIXTURE_WAV = os.path.join(ROOT_DIR, "bench", "fixtures", "test_10s.wav")
OUT_DIR = os.path.join(ROOT_DIR, "bench", "out")
RESULTS_JSON = os.path.join(ROOT_DIR, "bench", "results.json")

DEV_BIN = os.path.join(ROOT_DIR, "build", "rattle-winamp-dev")
O3_BIN = os.path.join(ROOT_DIR, "build", "rattle-winamp-o3")
STRIPPED_BIN = os.path.join(ROOT_DIR, "build", "rattle-winamp-o3-stripped")
PY_BASELINE = os.path.join(ROOT_DIR, "bench", "py_baseline.py")

MEASURE_RE = re.compile(
    r"\[measure\] exit=(\d+) wall=([\d.]+)ms user=([\d.]+)ms sys=([\d.]+)ms max_rss=(\d+)KB"
)

AUDIO_DURATION_SECS = 10.0

CRATE_ARGS = [
    f"core={RATTLE_LIB}/core.rti",
    f"os={RATTLE_LIB}/os.rti,core",
    f"access={RATTLE_LIB}/access.rti,core",
    f"heap={RATTLE_LIB}/heap.rti,core,os",
    f"global={RATTLE_LIB}/global.rti,core,heap",
    f"alloc={RATTLE_LIB}/alloc.rti,core,global",
    f"std={RATTLE_LIB}/std.rti,core,os,access,heap,global,alloc",
    f"rattle_winamp={ROOT_DIR}/src/main.rt,core,alloc,std",
]

# Classic Winamp "rock" 10-band EQ + +1.5 dB gain + soft limiter filtergraph for ffmpeg baseline
FFMPEG_EQ_FILTER = (
    "equalizer=f=60:t=q:w=1.41:g=4.8,"
    "equalizer=f=170:t=q:w=1.41:g=2.8,"
    "equalizer=f=310:t=q:w=1.41:g=-3.4,"
    "equalizer=f=600:t=q:w=1.41:g=-4.8,"
    "equalizer=f=1000:t=q:w=1.41:g=-2.2,"
    "equalizer=f=3000:t=q:w=1.41:g=2.4,"
    "equalizer=f=6000:t=q:w=1.41:g=5.4,"
    "equalizer=f=12000:t=q:w=1.41:g=6.8,"
    "equalizer=f=14000:t=q:w=1.41:g=6.8,"
    "equalizer=f=16000:t=q:w=1.41:g=6.8,"
    "volume=1.5dB,"
    "alimiter=limit=0.98:attack=5:release=50"
)


def run_measured(cmd):
    """Run `cmd` under bench/measure and return parsed timing/RSS metrics."""
    proc = subprocess.run(
        [MEASURE_BIN] + cmd,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    m = None
    for line in proc.stderr.splitlines():
        mm = MEASURE_RE.search(line)
        if mm:
            m = mm
    if proc.returncode != 0 or m is None:
        print(f"ERROR running command: {' '.join(cmd)}", file=sys.stderr)
        print("STDOUT:", proc.stdout, file=sys.stderr)
        print("STDERR:", proc.stderr, file=sys.stderr)
        raise RuntimeError(f"Command failed with exit code {proc.returncode}")

    return {
        "exit": int(m.group(1)),
        "wall_ms": float(m.group(2)),
        "user_ms": float(m.group(3)),
        "sys_ms": float(m.group(4)),
        "max_rss_kb": int(m.group(5)),
        "max_rss_mb": round(int(m.group(5)) / 1024.0, 2),
    }


def bench_runs(label, cmd, n_runs, audio_secs=None):
    runs = []
    for _ in range(n_runs):
        runs.append(run_measured(cmd))
    med_wall = statistics.median([r["wall_ms"] for r in runs])
    med_rss_kb = int(statistics.median([r["max_rss_kb"] for r in runs]))
    med_user = statistics.median([r["user_ms"] for r in runs])
    med_sys = statistics.median([r["sys_ms"] for r in runs])
    summary = {
        "label": label,
        "runs": n_runs,
        "median_wall_ms": round(med_wall, 3),
        "median_user_ms": round(med_user, 3),
        "median_sys_ms": round(med_sys, 3),
        "median_max_rss_kb": med_rss_kb,
        "median_max_rss_mb": round(med_rss_kb / 1024.0, 2),
        "raw_runs": runs,
    }
    if audio_secs is not None and med_wall > 0:
        summary["realtime_multiplier"] = round((audio_secs * 1000.0) / med_wall, 1)
    return summary


def get_cpu_model():
    try:
        with open("/proc/cpuinfo", "r", encoding="utf-8") as f:
            for line in f:
                if line.startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def get_tool_version(cmd):
    try:
        out = subprocess.check_output(cmd, stderr=subprocess.STDOUT, text=True)
        return out.splitlines()[0].strip()
    except Exception:
        return "unknown"


def main() -> int:
    os.makedirs(OUT_DIR, exist_ok=True)
    os.makedirs(os.path.join(ROOT_DIR, "build"), exist_ok=True)

    if not os.path.exists(MEASURE_BIN):
        raise SystemExit("bench/measure not found; run scripts/build.sh first")
    if not os.path.exists(FIXTURE_WAV):
        raise SystemExit("bench/fixtures/test_10s.wav not found; run scripts/gen_fixture.py first")

    print("[bench] Measuring Rattle compile time & peak RSS (dev and -O3)...")
    compile_dev = run_measured(
        [RATTLE_BIN, "build", "--unproved", "--crate-name", "rattle_winamp", "--output", DEV_BIN]
        + CRATE_ARGS
    )
    compile_o3 = run_measured(
        [RATTLE_BIN, "build", "--unproved", "-O3", "--crate-name", "rattle_winamp", "--output", O3_BIN]
        + CRATE_ARGS
    )
    subprocess.run(["cp", O3_BIN, STRIPPED_BIN], check=True)
    subprocess.run(["strip", STRIPPED_BIN], check=True)

    binary_sizes = {
        "dev_bytes": os.path.getsize(DEV_BIN),
        "o3_bytes": os.path.getsize(O3_BIN),
        "o3_stripped_bytes": os.path.getsize(STRIPPED_BIN),
    }

    print("[bench] Measuring cold start (version, median of 5 runs)...")
    cold_start_o3 = bench_runs("rattle-winamp-o3 version", [O3_BIN, "version"], 5)
    cold_start_stripped = bench_runs("rattle-winamp-o3-stripped version", [STRIPPED_BIN, "version"], 5)

    rattle_o3_out = os.path.join(OUT_DIR, "rattle_o3.wav")
    rattle_dev_out = os.path.join(OUT_DIR, "rattle_dev.wav")
    ffmpeg_out = os.path.join(OUT_DIR, "ffmpeg_eq.wav")
    py_out = os.path.join(OUT_DIR, "python_eq.wav")

    print("[bench] Measuring 10s WAV full pipeline: rattle-winamp-o3 (median of 5 runs)...")
    pipeline_rattle_o3 = bench_runs(
        "rattle-winamp-o3 process (rock, +1.5dB)",
        [O3_BIN, "process", FIXTURE_WAV, rattle_o3_out, "--preset", "rock", "--gain", "1.5"],
        5,
        audio_secs=AUDIO_DURATION_SECS,
    )

    print("[bench] Measuring 10s WAV full pipeline: rattle-winamp-dev (median of 5 runs)...")
    pipeline_rattle_dev = bench_runs(
        "rattle-winamp-dev process (rock, +1.5dB)",
        [DEV_BIN, "process", FIXTURE_WAV, rattle_dev_out, "--preset", "rock", "--gain", "1.5"],
        5,
        audio_secs=AUDIO_DURATION_SECS,
    )

    print("[bench] Measuring in-memory DSP throughput: rattle-winamp-o3 bench 10 iters (100s audio)...")
    inmem_rattle_o3 = bench_runs(
        "rattle-winamp-o3 bench 10x (100s audio)",
        [O3_BIN, "bench", FIXTURE_WAV, "10", "--preset", "rock", "--gain", "1.5"],
        3,
        audio_secs=AUDIO_DURATION_SECS * 10.0,
    )

    print("[bench] Measuring fair baseline (a): ffmpeg 10-band EQ + limiter (median of 3 runs)...")
    baseline_ffmpeg = bench_runs(
        "ffmpeg 10-band equalizer + alimiter",
        [
            "ffmpeg", "-y", "-loglevel", "error",
            "-i", FIXTURE_WAV,
            "-af", FFMPEG_EQ_FILTER,
            "-c:a", "pcm_s16le",
            ffmpeg_out,
        ],
        3,
        audio_secs=AUDIO_DURATION_SECS,
    )

    print("[bench] Measuring fair baseline (b): Pure Python wave+struct 10-band EQ + limiter (median of 3 runs)...")
    baseline_python = bench_runs(
        "python3 stdlib (wave+struct) 10-band EQ + limiter",
        ["python3", PY_BASELINE, FIXTURE_WAV, py_out, "rock", "1.5"],
        3,
        audio_secs=AUDIO_DURATION_SECS,
    )

    results = {
        "timestamp_utc": datetime.datetime.now(datetime.timezone.utc).isoformat(),
        "environment": {
            "os": platform.platform(),
            "arch": platform.machine(),
            "cpu": get_cpu_model(),
            "cpu_count": os.cpu_count(),
            "python_version": platform.python_version(),
            "ffmpeg_version": get_tool_version(["ffmpeg", "-version"]),
            "gcc_version": get_tool_version(["gcc", "--version"]),
            "fixture_wav": os.path.relpath(FIXTURE_WAV, ROOT_DIR),
            "fixture_bytes": os.path.getsize(FIXTURE_WAV),
            "audio_duration_secs": AUDIO_DURATION_SECS,
        },
        "compile": {
            "dev": compile_dev,
            "o3": compile_o3,
        },
        "binary_sizes": binary_sizes,
        "cold_start": {
            "o3": cold_start_o3,
            "o3_stripped": cold_start_stripped,
        },
        "pipeline_10s_wav": {
            "rattle_o3": pipeline_rattle_o3,
            "rattle_dev": pipeline_rattle_dev,
            "ffmpeg": baseline_ffmpeg,
            "python_stdlib": baseline_python,
        },
        "in_memory_dsp_100s": {
            "rattle_o3": inmem_rattle_o3,
        },
    }

    with open(RESULTS_JSON, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2)
        f.write("\n")

    # Print formatted summary table
    print("\n" + "=" * 86)
    print("RATTLE-WINAMP v0.1 BENCHMARK SUMMARY (measured via bench/measure vfork+wait4)")
    print("=" * 86)
    print(f"Host:    {results['environment']['cpu']} ({results['environment']['cpu_count']} cores), {results['environment']['arch']}")
    print(f"Fixture: {results['environment']['fixture_wav']} ({results['environment']['fixture_bytes']:,} bytes, 10.0s 44.1kHz stereo PCM)")
    print("-" * 86)
    print(f"{'Metric':<44} {'Wall (ms)':>11} {'RT Mult':>10} {'Peak RSS':>15}")
    print("-" * 86)
    print(f"{'Compile (rattle build --unproved dev)':<44} {compile_dev['wall_ms']:>11.2f} {'-':>10} {compile_dev['max_rss_mb']:>12.2f} MB")
    print(f"{'Compile (rattle build --unproved -O3)':<44} {compile_o3['wall_ms']:>11.2f} {'-':>10} {compile_o3['max_rss_mb']:>12.2f} MB")
    print("-" * 86)
    print(f"{'Cold start: rattle-winamp-o3 version (5x)':<44} {cold_start_o3['median_wall_ms']:>11.3f} {'-':>10} {cold_start_o3['median_max_rss_mb']:>12.2f} MB")
    print(f"{'Cold start: stripped -O3 version (5x)':<44} {cold_start_stripped['median_wall_ms']:>11.3f} {'-':>10} {cold_start_stripped['median_max_rss_mb']:>12.2f} MB")
    print("-" * 86)
    for row in [pipeline_rattle_o3, pipeline_rattle_dev, baseline_ffmpeg, baseline_python]:
        rt_str = f"{row['realtime_multiplier']:.1f}x"
        print(f"{row['label']:<44} {row['median_wall_ms']:>11.2f} {rt_str:>10} {row['median_max_rss_mb']:>12.2f} MB")
    print("-" * 86)
    inmem_rt = f"{inmem_rattle_o3['realtime_multiplier']:.1f}x"
    print(f"{inmem_rattle_o3['label']:<44} {inmem_rattle_o3['median_wall_ms']:>11.2f} {inmem_rt:>10} {inmem_rattle_o3['median_max_rss_mb']:>12.2f} MB")
    print("-" * 86)
    print(
        f"Binary sizes: dev={binary_sizes['dev_bytes']:,} B ({binary_sizes['dev_bytes']/1024:.1f} KiB) | "
        f"-O3={binary_sizes['o3_bytes']:,} B ({binary_sizes['o3_bytes']/1024:.1f} KiB) | "
        f"stripped -O3={binary_sizes['o3_stripped_bytes']:,} B ({binary_sizes['o3_stripped_bytes']/1024:.1f} KiB)"
    )

    o3_ms = pipeline_rattle_o3["median_wall_ms"]
    ff_ms = baseline_ffmpeg["median_wall_ms"]
    py_ms = baseline_python["median_wall_ms"]
    print(f"Speedup vs ffmpeg: {ff_ms / o3_ms:.2f}x | Speedup vs Pure Python: {py_ms / o3_ms:.1f}x")
    print(f"Saved JSON results to: {RESULTS_JSON}")
    print("=" * 86)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
