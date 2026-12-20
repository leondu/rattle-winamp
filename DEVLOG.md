# rattle-winamp 工程开发日志（v0.1）

[English README](README.md) | [中文文档](README.zh-CN.md)

- **日期：** 2026-12-20（UTC+8，Asia/Shanghai）
- **仓库目录：** `/workspace/rattle-winamp`
- **目标：** 在一台普通 Linux 云虚拟机上，用 Anthropic 开源的 Rattle 语言从零搭出一个能跑、能测、数据可复现的轻量级 Winamp 音频内核 v0.1，并把踩过的坑和真实边界完整记下来。

---

## 1. 环境与选型约束：为什么不从源码完整 bootstrap

动手前先看机器规格：

- **架构 / CPU：** x86-64，8 vCPU `Intel(R) Xeon(R) Processor`（支持 AVX2）
- **内存：** 15 GiB RAM（可用约 12 GiB），**无 swap**
- **磁盘 / GPU：** 68 GiB 可用磁盘，无 GPU
- **系统软件：** `Linux 6.12.94+`（`glibc 2.41`）、`gcc 14.2.0`、`ffmpeg 7.1.5`、`Python 3.13.5`

Rattle 上游仓库（`anthropics/rattle`）如果从零执行完整的 Bazel 源码 bootstrap（包括 OCaml/AnTT、x86-model、LLVM 以及标准库证明构建），通常需要 32 GiB 以上内存和 4–6 小时。这台 15 GiB 且没有 swap 的机器直接从源码编译大概率中途 OOM。

因此选定务实路线：**直接安装社区预编译的 x86-64 Linux 工具链**，先把语言语义、代码产出、运行性能和工程闭环跑通，再把完整证明检查留给高配构建机。

---

## 2. 工具链安装与冒烟验证

从 `oh-meh/rattle-unofficial-build` 下载 release `3237c14-1`（基于 `anthropics/rattle@3237c14` 构建）：

- **安装包：** `rattle-3237c14-x86_64-linux.tar.gz`（`55.6 MB`）
- **SHA-256 校验值：** `4d1c2af7b9edb14b70ed5a2db8db6e2b75b8c9723425e0686201b0b14277f7ad`
- **安装路径：** `/home/box/.local/rattle/`（包含 `bin/rattle` 和 `lib/{core,os,access,heap,global,alloc,std}.{rti,rto}`）

先跑一个最小 Hello World 冒烟测试，确认编译器能正常工作：

- dev 编译耗时：`18.3 ms`
- `-O3` 编译耗时：`104.8 ms`
- 产出文件：`77 KB` 静态链接 ELF

从编译速度和二进制体积看，Rattle 的前端与后端非常轻快，没有拖泥带水的运行时依赖。

---

## 3. 踩坑 1：RSS 测量陷阱（为什么 77 KB 程序测出了 11 MB）

准备测 Hello World 的冷启动耗时和峰值内存时，遇到第一个坑：这台 VM 没有预装 `/usr/bin/time`（只有 shell 内置的 `time`，看不到 `maxrss`）。

第一反应是用 Python 写个小脚本，`subprocess` 启进程后调用 `os.wait4()` 读取 `ru_maxrss`。结果一跑出来就很不对劲：一个 `77 KB` 的静态二进制，峰值 RSS 竟然报约 **11 MB**。

排查后的根因很经典，但写 benchmark 时极容易踩：

- 在 Linux 上，Python 的 `subprocess` 默认走 `fork()` + `execve()`（或等价路径）。
- `fork()` 的瞬间，子进程会继承父进程 Python 解释器约 11 MB 的 RSS 账面高水位。
- 随后的 `execve()` 会替换地址空间，但**内核不会重置子进程的 `ru_maxrss`**。最终 `wait4()` 拿到的其实是父进程 Python 的历史高水位，而不是被测程序的真实内存占用。

解法很直接：手写一个 29 行的 C 测量器 [`bench/measure.c`](bench/measure.c)，用 `vfork()` + `execvp()` + `wait4()` + `CLOCK_MONOTONIC`：

```c
clock_gettime(CLOCK_MONOTONIC, &t0);
pid_t pid = vfork();
if (pid == 0) {
    execvp(argv[1], &argv[1]);
    _exit(127);
}
int status = 0;
struct rusage ru;
wait4(pid, &status, 0, &ru);
clock_gettime(CLOCK_MONOTONIC, &t1);
```

用 `gcc -O2` 编译出 `bench/measure` 再测同一个 Hello World，数字立刻恢复正常：

- **峰值 RSS：** `1.19–1.23 MB`（不再被 Python 的 ~11 MB 污染）
- **冷启动墙钟耗时：** `0.186 ms`

后面整套 `scripts/bench.py` 的所有编译、冷启动、WAV 处理与基线对比数据，全部统一走 `bench/measure` 采集。

---

## 4. 踩坑 2：形式化验证的真实边界

只编译能跑的代码还不够，Rattle 最受关注的是形式化验证链路。我们尝试把 `anthropics/rattle@3237c14` 用 sparse checkout 拉下来，想测一下能不能直接在本机调 `rattle logic` 对代码做证明检查。

实测下来卡在两处：

1. 直接执行 `rattle logic` 时，先撞上了指向 `antt/third_party` 和 `rattle/third_party` 的符号链接，sparse checkout 环境下这些第三方依赖并不存在。
2. 继续追构建规则发现，证明链路依赖的 `RattleCallTable` 并非静态源码文件，而是在 Bazel 构建期由 `call_table.bzl` 基于 `x86-model` 动态生成的；与此同时，`oh-meh/rattle-unofficial-build` 的预编译 tarball 为了精简分发体积，有意省略了 `checked_logic` 以及标准库的 `.contracts` / `.theorem` 产物。

结论非常明确：在这台 15 GiB 机器上、仅靠社区预编译包，**无法完成完整的 AnTT / Bazel `verdict` 证明校验**。

我们的处理原则是不隐瞒、不造假、也不放弃结构设计：

- 在 `src/*.rt` 中按正式 Rattle 语法写清所有纯函数的 `#[total]` 标注以及 25 条 `requires`、19 条 `ensures` 契约（覆盖 16-bit PCM 截断范围、Q24 乘法防溢出、软拐点限幅器无除零与输出界、WAV 切片越界保护与编码长度等）。
- 按 Rattle Bazel 规范补齐 [`specs/Lib.antt`](specs/Lib.antt)、[`proofs/Invariants.antt`](proofs/Invariants.antt)、[`proofs/Lib.antt`](proofs/Lib.antt) 和 [`BUILD.bazel`](BUILD.bazel)。
- 本机实际编译与压测明确使用 `rattle build --unproved -O3`（及 dev 模式的 `rattle build --unproved`），在文档中如实写明「已写契约与证明骨架，但尚未经过 Bazel `verdict` 检查」。

---

## 5. AI 辅助 Rattle 开发过程

Rattle 属于非常新的语言，公开语料极少，直接让大模型凭记忆写很容易混进 Rust 语法或写错契约记号。

实际开发时，我们先从上游提取了官方参考文档放在 `docs/rattle-ref/`（包括 `GUIDE.md`、`REFERENCE.md`、`SKILL-rattle.md`、`SKILL-antt.md`，对应上游的 `GUIDE.md`、`REFERENCE.md`、`skills/rattle/SKILL.md` 等），然后通过 **Antigravity CLI（`agy 1.6.1`）** 运行 **Gemini 4 Neon High**（`gemini-4-neon-high`），把这些官方文档作为上下文喂给模型，逐步完成内核编码、编译除错和自测。

最终落地代码量合计 **1,823 行**：

- `src/dsp.rt`（150 行）：Q8/Q15/Q24 定点原语、饱和加、有理软拐点限幅器（阈值 `28672`，约 `-1.16 dBFS`，超阈值部分用 `4095 * excess / (excess + 4095)` 平滑压限，永不硬削波/回绕）。
- `src/wav.rt`（349 行）：RIFF/WAVE 16-bit 单/双声道解析器（按 RIFF 偶数对齐规则安全跳过 `JUNK`/`LIST`/`INFO` 等块）、参数校验、标准 44 字节头写入与峰值/RMS 电平统计。
- `src/eq.rt`（352 行）：经典 Winamp 10 段频率（`60 / 170 / 310 / 600 / 1k / 3k / 6k / 12k / 14k / 16k Hz`），RBJ 低架/峰值/高架滤波器系数定量到 Q24，在 Q8 内部信号路径上以 Direct Form I 执行，内置 `flat / rock / bass / pop / vocal / club / jazz` 7 套预设。
- `src/spectrum.rt`（266 行）：加 Hann 窗的 Q24 定点 Goertzel 10 段频谱计算 + ASCII 终端渲染。
- `src/main.rt`（541 行）：CLI 子命令与内置 `selftest`。
- `specs/Lib.antt`（63 行）+ `proofs/Invariants.antt`（40 行）+ `proofs/Lib.antt`（55 行）+ `BUILD.bazel`（7 行）：共 165 行规约、循环不变量、证明策略与 Bazel 目标。

运行 `./build/rattle-winamp-o3 selftest`，4 项自测全部通过：

```text
[PASS] dsp_fixed_point_and_limiter
[PASS] wav_roundtrip_chunks_and_validation
[PASS] eq_presets_and_soft_limiter (rock60=-10.8dB rock600=-19.2dB vocal3k=-7.5dB hot_peak=32703)
[PASS] spectrum_goertzel_detection (60Hz=-4.3dB 1kHz=-4.3dB 12kHz=-4.3dB)
selftest summary: 4 passed, 0 failed
```

---

## 6. 实测基准数据与工程观察

通过 `python3 scripts/gen_fixture.py` 生成一段确定性的 10 秒 44.1 kHz 16-bit 立体声测试 WAV（`bench/fixtures/test_10s.wav`，`1,764,044` 字节，包含覆盖 10 个 Winamp 频段的和弦与 `200 Hz -> 16 kHz` 对数扫频），再用 `python3 scripts/bench.py` 跑完完整基准测试，结果保存在 [`bench/results.json`](bench/results.json)（采样时间 `2026-12-20T04:23:36Z`）。

### 6.1 编译、产物体积与冷启动

| 指标 | 实测数据 |
| :--- | :--- |
| dev 编译（`rattle build --unproved`） | `37.61 ms` 墙钟 / `59.14 MB` 峰值 RSS / `286,824 B`（`280.1 KiB`） |
| `-O3` 编译（`rattle build --unproved -O3`） | `155.32 ms` 墙钟 / `133.16 MB` 峰值 RSS / `287,272 B`（`280.5 KiB`） |
| `-O3` + `strip` 产物体积 | **`267,192 B`（`260.9 KiB`）**，静态链接 ELF64 PIE（`ldd` 输出 `statically linked`） |
| 冷启动：`rattle-winamp-o3 version`（5 次中位） | `0.302 ms` / `1.19 MB` RSS（`1,220 KB`） |
| 冷启动：`rattle-winamp-o3-stripped version`（5 次中位） | **`0.216 ms`** / **`1.19 MB` RSS**（`1,220 KB`） |

### 6.2 10 秒立体声 WAV 全链路对比（`rock` 10 段 EQ + `+1.5 dB` 增益 + 限幅器）

| 实现 | 运行次数 | 中位墙钟耗时 | 实时倍率 | 中位峰值 RSS | 备注 |
| :--- | ---: | ---: | ---: | ---: | :--- |
| **`rattle-winamp-o3`** | 5 | **`30.21 ms`** | **`331.0x`** | **`5.29 MB`** (`5,420 KB`) | 读盘 + 10 段 Q24 EQ + 限幅 + 频谱 + 写盘 |
| `rattle-winamp-dev` | 5 | `36.74 ms` | `272.2x` | `5.29 MB` (`5,412 KB`) | 未开 `-O3` |
| `ffmpeg 7.1.5` | 3 | `109.45 ms` | `91.4x` | `56.59 MB` (`57,944 KB`) | 10 段 `equalizer` + `volume=1.5dB` + `alimiter` |
| `python3 3.13.5` 标准库 | 3 | `1003.29 ms` | `10.0x` | `115.05 MB` (`117,808 KB`) | `bench/py_baseline.py`（`wave`+`struct` 纯 Python） |

### 6.3 纯内存 100 秒 DSP 吞吐（`bench` 10 轮 x 10s 立体声）

- 命令：`./build/rattle-winamp-o3 bench bench/fixtures/test_10s.wav 10 --preset rock --gain 1.5`
- 3 次运行中位值：**`210.34 ms`**（**`475.4x` 实时**），峰值 RSS **`3.54 MB`**（`3,628 KB`）。

### 6.4 真实 CLI 频谱输出

运行 `./build/rattle-winamp-o3 spectrum bench/fixtures/test_10s.wav`：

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

### 6.5 几点冷静的工程判断

1. **为什么比 `ffmpeg` 快 3.62 倍、内存低 10.7 倍（比纯 Python 快 33.2 倍、内存低 21.7 倍）：** 不是说 Rattle 的 LLVM 代码生成比 FFmpeg 的 C/汇编强多少，而是定位不同。对于 10 秒 WAV 这种短作业，`ffmpeg` 需要装载大量动态库、初始化容器探测和通用滤镜图，光固定启动与缓冲开销就吃掉了几十毫秒和 50+ MB RSS；纯 Python 则受解释器与逐采样点循环拖累；而 `rattle-winamp` 是单一职责的 260.9 KiB 静态二进制，没有动态链接器和框架包袱。
2. **内存占用与音频大小的关系：** 10 秒 44.1 kHz 立体声 WAV 文件本身是 `1.68 MB`（`1,764,044` 字节）。`process` 模式下同时持有输入字节缓冲、解码后的 `Vec<i16>`、输出 `Vec<i16>` 与编码后的 WAV 缓冲，峰值 RSS 落在 `5.29 MB`；`bench` 模式只解码一次并在内存里复写输出缓冲，峰值 RSS 只有 `3.54 MB`。整个开销几乎完全可被算清。
3. **关于 `dev` 与 `-O3`：** 即使不开 `-O3`，`rattle-winamp-dev` 也能跑出 `36.74 ms`（`272.2x` 实时），且编译只花 `37.61 ms`——日常改代码 + 跑 `selftest` 的反馈周期非常短。

---

## 7. 下一步计划

1. **v0.2（形式化验证闭环 + 格式扩展）：** 找一台 32 GiB+ 内存机器或 CI Runner，拉齐完整 `anthropics/rattle` Bazel 构建环境，对 `//:rattle_winamp` 执行真正的 `verdict` 证明检查，把 `src/*.rt` 中的所有 `requires`/`ensures` 以及 `specs/Lib.antt`、`proofs/Invariants.antt`、`proofs/Lib.antt` 真正跑绿；同时补齐 FLAC 和 MP3 解码。
2. **v0.3（macOS 原生桌面薄壳）：** 用 Swift/AppKit + CoreAudio 给这个 Rattle DSP 内核套一个极简的 Winamp 风格原生界面，和 Electron 音频播放器及 Spotify 桌面端在同一台 Mac 上做冷启动、空载内存和播放态 RSS 的实机对比。
