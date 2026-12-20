#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
RATTLE_BIN="${RATTLE_BIN:-/home/box/.local/rattle/bin/rattle}"
RATTLE_LIB="${RATTLE_LIB:-/home/box/.local/rattle/lib}"
BUILD_DIR="$ROOT_DIR/build"

mkdir -p "$BUILD_DIR"

CRATE_ARGS=(
  "core=$RATTLE_LIB/core.rti"
  "os=$RATTLE_LIB/os.rti,core"
  "access=$RATTLE_LIB/access.rti,core"
  "heap=$RATTLE_LIB/heap.rti,core,os"
  "global=$RATTLE_LIB/global.rti,core,heap"
  "alloc=$RATTLE_LIB/alloc.rti,core,global"
  "std=$RATTLE_LIB/std.rti,core,os,access,heap,global,alloc"
  "rattle_winamp=$ROOT_DIR/src/main.rt,core,alloc,std"
)

echo "[build] Compiling bench/measure.c -> bench/measure"
gcc -O2 -Wall -Wextra "$ROOT_DIR/bench/measure.c" -o "$ROOT_DIR/bench/measure"

echo "[build] Compiling Rattle dev binary -> build/rattle-winamp-dev"
"$RATTLE_BIN" build --unproved \
  --crate-name rattle_winamp \
  --output "$BUILD_DIR/rattle-winamp-dev" \
  "${CRATE_ARGS[@]}"

echo "[build] Compiling Rattle -O3 binary -> build/rattle-winamp-o3"
"$RATTLE_BIN" build --unproved -O3 \
  --crate-name rattle_winamp \
  --output "$BUILD_DIR/rattle-winamp-o3" \
  "${CRATE_ARGS[@]}"

echo "[build] Stripping -O3 binary -> build/rattle-winamp-o3-stripped"
cp "$BUILD_DIR/rattle-winamp-o3" "$BUILD_DIR/rattle-winamp-o3-stripped"
strip "$BUILD_DIR/rattle-winamp-o3-stripped"

echo "[build] Done! Binary sizes:"
ls -lh "$BUILD_DIR/rattle-winamp-dev" "$BUILD_DIR/rattle-winamp-o3" "$BUILD_DIR/rattle-winamp-o3-stripped" "$ROOT_DIR/bench/measure"
