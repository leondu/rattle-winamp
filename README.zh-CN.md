# rattle-winamp

[English (README.md)](README.md) | [工程开发日志 (DEVLOG.md)](DEVLOG.md)

基于 Anthropic [Rattle](https://github.com/anthropics/rattle) 语言编写的轻量级 Winamp 风格音频处理内核。

> **在线体验（Live Demo）：** [**https://leondu.com/rattle-winamp/**](https://leondu.com/rattle-winamp/) —— 服务端实时运行真实编译的 **345 KiB** `rattle-winamp-o3` Linux 二进制：每次切换预设、拖动 EQ 滑块或上传本地 WAV，都会在服务器上实时调用 Rattle 执行处理（公网部署启用了 5 MB 上传上限、120 秒时长上限与单 IP 限流保护）。

[![Rattle-Winamp Demo](assets/winamp-demo.gif)](https://leondu.com/rattle-winamp/)

- **v0.1（当前版本）：** x86-64 Linux 平台定点 DSP 核心与命令行工具（初版 CLI stripped 静态二进制 `260.9 KiB`，扩展 `render` 与逐帧 Goertzel JSON 后为 `345.1 KiB`，冷启动 `0.216 ms`，空载峰值 RSS `1.19 MB`，44.1 kHz 立体声 WAV 10 段 EQ + 限幅器处理速度达到 `331.0x` 实时），并内置由真实 Rattle 二进制驱动的**经典 Winamp 2.x 网页播放器演示**。
- **后续方向：** 保持音频解析与 DSP 核心精简、静态编译并附带形式化契约；在此基础上逐步推进完整 Bazel `verdict` 形式化证明检查，并面向 macOS 封装薄壳原生 Swift/AppKit + CoreAudio 桌面播放器。

---

## 经典 Winamp 2.x 网页播放器演示

可直接在线体验 [**https://leondu.com/rattle-winamp/**](https://leondu.com/rattle-winamp/)（服务端实时运行真实 345 KiB `rattle-winamp-o3` 二进制，公网环境已配置 5 MB 上传上限、120 秒时长限制、单 IP 限流、并发上限与 5 秒子进程超时保护）；也可零第三方依赖（仅需 Python 3 标准库、完全离线、无 CDN）一键启动本地演示服务：

```bash
./demo/run.sh
```

`demo/run.sh` 会在缺少产物时自动调用 `./scripts/build.sh` 编译 Rattle 二进制，并运行 `demo/generate_tracks.py` 确定性合成 3 首无版权 44.1 kHz 16-bit 立体声演示曲目，自动挑选空闲端口（或使用环境变量 `PORT`）后输出访问地址（在 URL 后追加 `?demo=1` 可运行 14 秒自动展示，`?record=1` 可启用紧凑录屏边框）。

### Web 演示架构（100% 真实 Rattle 后端）

```
demo/index.html（经典 Winamp 2.x 界面：主窗口 + 10 段 EQ + 播放列表 + 遥测条）
       │  HTTP JSON / WAV（Web Audio 无缝切轨 + Goertzel 频谱画布）
       ▼
demo/server.py（Python 3 标准库 ThreadingHTTPServer）
       │  经由 bench/measure (vfork+wait4) 精确采集子进程峰值 RSS
       ▼
build/rattle-winamp-o3-stripped render <in.wav> <out.wav> --bands ... --gain ... --fps 25
       │  10 段 Q24 biquad EQ + Q15 前置增益 + 软限幅器 + 25 fps Q24 Goertzel 逐帧频谱
       ▼
输出处理后 WAV + 逐帧 10 段频谱数据 + 实时遥测（DSP 耗时、实时倍率、峰值 RSS、二进制体积）
```

每次拖动滑块、切换预设（`Flat`、`Rock`、`Bass Boost`、`Vocal`、`Classic`）、开关 EQ 或拖入本地 16-bit `.wav` 文件，后端都会真正调用编译好的 Rattle 二进制 `render` 子命令，绝不在前端造假：

- `GET /` — 单文件自包含的经典 Winamp 2.x 界面（`demo/index.html`）
- `GET /api/tracks` — 返回 3 首内置曲目信息、内核 EQ 预设曲线与实际 stripped 二进制体积
- `GET /api/track/<id>.wav` — 返回原始 WAV 音频（支持 HTTP `Range` 分片请求）
- `POST /api/upload` — 校验并暂存用户拖入或选取的本地 16-bit PCM `.wav`
- `POST /api/render` — 调用 `rattle-winamp render`，返回处理后音频地址 `audio_url`、25 fps 10 段 Goertzel 频谱帧 `frames` 及真实遥测 `telemetry`（`dsp_ms`、`eq_ms`、`spectrum_ms`、`realtime_x`、`peak_rss_mb`、`binary_size_kib`）
- `GET /api/rendered/<token>.wav` — 返回 Rattle 处理后的 WAV 文件（支持 HTTP `Range`）

可使用纯标准库冒烟测试脚本验证运行中的服务：

```bash
python3 demo/test_demo.py http://127.0.0.1:8765
```

---

## 架构概览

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
| RIFF/WAVE 16-bit |          | 经典 Winamp 10 段  |          | 10 段 Q24 Goertzel |
| PCM 解析、校验、  |          | Q24 biquad EQ     |          | 频谱分析（Hann 窗） |
| 编码与电平统计    |          | (7 预设) + 限幅器  |          | 与 ASCII 柱状渲染  |
+--------+---------+          +---------+---------+          +---------+----------+
         |                              |                              |
         +------------------------------+------------------------------+
                                        |
                                        v
                         +-----------------------------+
                         |         src/dsp.rt          |
                         | 纯 #[total] 定点原语：       |
                         | Q8/Q15/Q24 运算、饱和加、    |
                         | 软拐点限幅器、PCM 截断       |
                         +--------------+--------------+
                                        |
                         形式化规约与证明骨架 (Bazel / AnTT)
                  specs/Lib.antt  |  proofs/Invariants.antt  |  proofs/Lib.antt
```

### 模块说明

| 路径 | 行数 | 职责 |
| :--- | ---: | :--- |
| `src/dsp.rt` | 150 | 纯函数（`#[total]`）定点原语：`clamp_i16`、`clamp_i32`、`clamp_signal_q8`、`sat_add_i32`、`mul_q24`、`apply_gain_q15`、有理软拐点限幅器 `soft_limit_i16`、`db_to_q15`、`abs_i16_to_u16`。 |
| `src/wav.rt` | 349 | RIFF/WAVE 16-bit 单/双声道 PCM 解析器（支持按 RIFF 2 字节对齐规则安全跳过 `JUNK`/`LIST`/`INFO` 等非数据块）、头参数校验、标准 44 字节头 WAV 编码器与峰值/RMS dBFS 统计。 |
| `src/eq.rt` | 352 | 经典 Winamp 10 段图示均衡器（`60, 170, 310, 600, 1k, 3k, 6k, 12k, 14k, 16k Hz`）：第 0 段 RBJ 低架滤波、第 1–8 段峰值滤波、第 9 段高架滤波；在 Q8 内部信号通路上以 Direct Form I Q24 定点执行；内置 7 套预设（`flat`/`rock`/`bass`/`pop`/`vocal`/`club`/`jazz`）、Q15 总增益与软限幅器。 |
| `src/spectrum.rt` | 501 | 加 Hann 窗的 Q24 定点 Goertzel 10 段频谱分析器（包含终端 ASCII 渲染 `analyze_spectrum` 与面向 Web 演示的逐帧分析 `analyze_spectrum_frames`）。 |
| `src/main.rt` | 889 | CLI 入口（`version`、`selftest`、`info`、`spectrum`、`process`、`render`、`bench`）及 5 组内置自测。 |
| `demo/` | — | 经典 Winamp 2.x 网页播放器（`index.html`）、零依赖 HTTP 桥接服务（`server.py`）、3 首演示曲目合成器（`generate_tracks.py`）、一键启动脚本（`run.sh`）与冒烟测试（`test_demo.py`）。 |
| `specs/Lib.antt` | 63 | 数学规约定义（`pcm_min`/`pcm_max`、`in_signal_bounds`、`clamp_i16`、`valid_wav_params`、`u16_le`/`u32_le`、`bar_in_bounds`）。 |
| `proofs/Invariants.antt` | 40 | `wav`、`eq`、`spectrum` 循环的不变量与终止度量说明。 |
| `proofs/Lib.antt` | 55 | 默认证明策略配置（`auto`、`signed` 及列表引理）与各函数证明义务清单。 |
| `BUILD.bazel` | 7 | 面向完整 Bazel 验证的 `rattle_binary(name = "rattle_winamp", o3 = True, deps = ["@rattle//library/std"])` 构建定义。 |
| `bench/` 与 `scripts/` | — | `measure.c`（`vfork`+`wait4` 测量器）、`py_baseline.py`、`results.json`、`build.sh`、`gen_fixture.py`、`bench.py`。 |

Rattle + AnTT + Bazel 源码合计 **1,823 行**（其中 `src/*.rt` 占 `1,658` 行，`specs/`、`proofs/` 与 `BUILD.bazel` 占 `165` 行）。

---

## 实测基准数据

以下所有数据均直接取自 [`bench/results.json`](bench/results.json)（采集时间：`2026-12-20T04:23:36Z`）。

**测试环境与样本：**
- **硬件与系统：** `Intel(R) Xeon(R) Processor`（8 vCPU，x86_64），`Linux 6.12.94+`（`glibc 2.41`）
- **工具版本：** Rattle 预编译包 `3237c14-1`，`gcc 14.2.0`，`ffmpeg 7.1.5`，`Python 3.13.5`
- **测试音频：** `bench/fixtures/test_10s.wav` — `1,764,044` 字节（`10.0 s`，44.1 kHz，16-bit 立体声 PCM，共 441,000 帧 / 882,000 采样点）
- **处理负载：** 经典 Winamp `rock` 10 段均衡预设 + `+1.5 dB` 总增益 + 软限幅器

### 编译耗时与产物大小

| 指标 | 墙钟耗时 | 峰值 RSS | 产物体积 |
| :--- | ---: | ---: | ---: |
| `rattle build --unproved` (dev) | `37.61 ms` | `59.14 MB` (`60,556 KB`) | `286,824 B` (`280.1 KiB`) |
| `rattle build --unproved -O3` | `155.32 ms` | `133.16 MB` (`136,356 KB`) | `287,272 B` (`280.5 KiB`) |
| 对 `-O3` 二进制执行 `strip` | — | — | `267,192 B` (`260.9 KiB`，静态链接 ELF64 PIE) |

### 冷启动与音频处理性能

| 测试项 | 次数 | 中位墙钟耗时 | 实时倍率 | 中位峰值 RSS |
| :--- | ---: | ---: | ---: | ---: |
| 冷启动：`rattle-winamp-o3 version` | 5 | `0.302 ms` | — | `1.19 MB` (`1,220 KB`) |
| 冷启动：`rattle-winamp-o3-stripped version` | 5 | `0.216 ms` | — | `1.19 MB` (`1,220 KB`) |
| **10s WAV 全链路：** `rattle-winamp-o3 process` (`rock`, `+1.5 dB`) | 5 | **`30.21 ms`** | **`331.0x`** | **`5.29 MB`** (`5,420 KB`) |
| 10s WAV 全链路：`rattle-winamp-dev process` (`rock`, `+1.5 dB`) | 5 | `36.74 ms` | `272.2x` | `5.29 MB` (`5,412 KB`) |
| 10s WAV 全链路：`ffmpeg` 10 段 `equalizer` + `volume` + `alimiter` | 3 | `109.45 ms` | `91.4x` | `56.59 MB` (`57,944 KB`) |
| 10s WAV 全链路：`python3` 标准库 (`wave`+`struct`) 10 段 EQ + 限幅器 | 3 | `1003.29 ms` | `10.0x` | `115.05 MB` (`117,808 KB`) |
| **纯内存 100s DSP：** `rattle-winamp-o3 bench`（10 轮 x 10s 立体声） | 3 | **`210.34 ms`** | **`475.4x`** | **`3.54 MB`** (`3,628 KB`) |

10 秒 WAV 全链路（读盘 + 解码 + 10 段均衡 + 增益 + 限幅 + WAV 编码 + 写盘）横向对照：
- 对比 `ffmpeg 7.1.5`：墙钟耗时快 **3.62 倍**（`30.21 ms` vs `109.45 ms`），峰值 RSS 低 **10.7 倍**（`5.29 MB` vs `56.59 MB`）。需要说明的是，`ffmpeg` 是通用多媒体框架，进程启动需加载大量动态库并初始化通用滤镜图；`rattle-winamp` 是单一用途的静态链接二进制。
- 对比纯 Python 标准库（`bench/py_baseline.py`）：墙钟耗时快 **33.2 倍**（`30.21 ms` vs `1003.29 ms`），峰值 RSS 低 **21.7 倍**（`5.29 MB` vs `115.05 MB`）。

### 测量方法说明

所有耗时与峰值 RSS 均由 29 行 C 程序 [`bench/measure.c`](bench/measure.c) 采集，底层使用 `vfork()` + `execvp()` + `wait4()` + `CLOCK_MONOTONIC`。未采用 Python `subprocess` 配合 `os.wait4()`，是因为在 Linux 上 `fork()` 会把父进程 Python 约 11 MB 的 RSS 继承到子进程，而后续 `execve()` 不会重置 `ru_maxrss` 峰值记录，会导致静态小二进制的内存占用被严重高估。

---

## CLI 频谱输出示例

以下命令在本地运行 `./build/rattle-winamp-o3 spectrum bench/fixtures/test_10s.wav` 后的真实输出：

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

## 形式化验证状态与诚实边界

Rattle 的核心特性是形式化验证，因此这里明确区分「已经写好的内容」和「尚未在当前机器上跑通证明检查的部分」。

### 当前已实现（v0.1）
- `src/dsp.rt`、`src/wav.rt`、`src/eq.rt`、`src/spectrum.rt` 中的纯音频 DSP、WAV 解析/编码、均衡器与 Goertzel 频谱函数全部使用标准 Rattle 语法编写，并标注 `#[total]`（在 Rattle 语义中，`#[total]` 强于 `#[never_panics]`，同时要求无 panic、必然终止且无 I/O）；所有 CLI 读写与打印入口均以 `#[unconfined]` 显式隔离。
- 4 个核心模块共包含 25 条 `requires` 前置条件与 19 条 `ensures` 后置条件，覆盖 16-bit PCM 范围、Q24/Q8 乘法防溢出、软限幅器输出边界、WAV 切片越界检查、编码输出长度不变式及频谱柱高度上界。
- 仓库内已按 Rattle Bazel `rattle_binary` 布局编写 [`specs/Lib.antt`](specs/Lib.antt)、[`proofs/Invariants.antt`](proofs/Invariants.antt)、[`proofs/Lib.antt`](proofs/Lib.antt) 与 [`BUILD.bazel`](BUILD.bazel)。

### 当前机器尚未完成形式化检查的部分
- v0.1 在 15 GiB 内存云主机上使用社区预编译包 `oh-meh/rattle-unofficial-build`（release `3237c14-1`，对应上游 `anthropics/rattle@3237c14`）编译。该预编译包只包含编译好的标准库 `.rti`/`.rto`，不含 `checked_logic` 及标准库 `.contracts`/`.theorem`，而 `RattleCallTable` 需要在完整 Bazel 源码构建中由 `call_table.bzl` 基于 `x86-model` 生成。
- 因此，v0.1 二进制通过 `rattle build --unproved -O3`（及 dev 模式的 `rattle build --unproved`）编译产出，**上述 `.rt` 契约与 `.antt` 规约/证明文件尚未通过 AnTT / Bazel `verdict` 校验**。完整的 Bazel `verdict` 证明检查列为 v0.2 的下一阶段里程碑。

---

## 快速开始与复现基准测试

依赖：Rattle 编译器（默认路径 `~/.local/rattle/bin/rattle` 与 `~/.local/rattle/lib`，可通过环境变量覆盖）、`gcc`、`python3`，以及可选的 `ffmpeg`（用于基线对照）。

```bash
# 1. 编译 bench/measure 与 rattle-winamp（dev、-O3、stripped -O3）
./scripts/build.sh

# 2. 运行内置自测（5/5：定点原语与限幅器、WAV 编解码与 JUNK/LIST 跳过、EQ 预设、Goertzel 频谱、自定义 10 段渲染与逐帧频谱）
./build/rattle-winamp-o3 selftest

# 3. 生成确定性的 10 秒 44.1 kHz 16-bit 立体声测试 WAV
python3 scripts/gen_fixture.py

# 4. 查看音频信息并输出 10 段 Winamp ASCII 频谱
./build/rattle-winamp-o3 info bench/fixtures/test_10s.wav
./build/rattle-winamp-o3 spectrum bench/fixtures/test_10s.wav

# 5. 使用 10 段均衡器 + 总增益 + 软限幅器处理 WAV
./build/rattle-winamp-o3 process \
  bench/fixtures/test_10s.wav \
  bench/out/processed.wav \
  --preset rock --gain 1.5

# 5b. 使用自定义 10 段增益渲染 WAV 并输出 25 fps Goertzel JSON 频谱与 DSP 耗时
./build/rattle-winamp-o3 render \
  bench/fixtures/test_10s.wav \
  bench/out/custom.wav \
  --bands 6,5,4,2,0,-1,-1.5,-1.5,-1,0 --gain 1.0 --fps 25

# 6. 运行完整可复现基准测试（结果写入 bench/results.json）
python3 scripts/bench.py

# 7. 一键启动经典 Winamp 2.x 网页播放器演示
./demo/run.sh
```

若本机 Rattle 安装路径不同，可通过环境变量指定：

```bash
RATTLE_BIN=/path/to/rattle RATTLE_LIB=/path/to/rattle/lib ./scripts/build.sh
RATTLE_BIN=/path/to/rattle RATTLE_LIB=/path/to/rattle/lib python3 scripts/bench.py
```

---

## 路线图

- **v0.1（已完成）：** x86-64 Linux 定点 DSP 内核与 CLI（16-bit PCM WAV、10 段 Q24 Winamp EQ + 7 套预设、软拐点限幅器、10 段 Goertzel ASCII 频谱、`vfork`+`wait4` 基准套件、契约与 `.antt` 骨架）。
- **v0.2（下一步）：** 在 32 GiB+ 内存机器上跑通完整 Bazel `verdict` 形式化证明检查（验证 `specs/Lib.antt`、`proofs/Invariants.antt`、`proofs/Lib.antt` 中的全部证明义务），并增加 FLAC / MP3 解码支持。
- **v0.3（规划中）：** 面向 macOS 封装薄壳原生 Swift/AppKit + CoreAudio 桌面播放器，并与 Electron 桌面播放器及 Spotify 客户端进行实机内存与启动耗时对照。

---

## 许可证

采用 [Apache License 2.0](LICENSE) 开源许可。
