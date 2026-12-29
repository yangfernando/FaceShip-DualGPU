# FaceShip-mGPU (Windows / Vulkan Dual-GPU Path Tracing)

**English** | [简体中文](README_CN.md)

[Quick Start & Build (CN)](START-HERE.md) · [Release Notes (CN)](RELEASE_NOTES.md) · [Third-Party Notices (CN)](THIRD_PARTY.md) · [License (GPL-3.0)](LICENSE)

A **Windows / Vulkan dual-GPU split-frame path tracing renderer** built on top of [FaceShip v1.1.4](https://github.com/tangerineturtle1/Faceship/tree/3aef36597dd2618f7b76915c980397f8a84993f1) (Rust + Vulkan Ray Query + WGSL).

No SLI, NVLink, or Vulkan device group is required. Two independent Vulkan GPUs collaborate inside a single process on **the same frame**: both GPUs dynamically split direct lighting and multi-bounce path tracing across horizontal screen regions, stream results asynchronously across shared host-imported memory (`VK_EXT_external_memory_host`), and hand off to the primary (display) GPU for full-frame merging, denoising, and presentation.

---

## Key Features

- **Same-Frame Vulkan Dual-GPU Parallelism**: Uses two independent `VkDevice` instances with PCI-bus / `deviceUUID` deduplication and LUID display verification. Splits both direct lighting and multi-bounce indirect/specular ray tracing (`cs_direct` / `cs_bounce`), keeping the denoiser, temporal history, transparency, and swapchain exclusively on the primary GPU.
- **Zero-Copy Host-Imported Segmented Transfer**: Imports a single host-memory ring buffer into both GPUs via `VK_EXT_external_memory_host` with 3-slot synchronization and **asynchronous multi-band streaming** (up to 16 dynamic bands per GPU), overlapping compute and transfer across PCIe 5.0.
- **Dual-Layer Adaptive Load Balancing**: Dynamically balances both the primary/worker screen split line and per-band work sizes using merge-point arrival deltas rather than uncalibrated cross-GPU clocks.
- **Same-Frame Scene Deduplication**: Reuses pure CPU scene classification and light/texture lookup caches computed by the worker within the same draw, cutting primary CPU scene-prep time by **38.5%–42.1%** with automatic validation fallback.
- **Optional Lossless Transport Compression**: Supports opt-in hybrid and sparse lossless cross-GPU codecs (`--hybrid`) that cut transfer payload by ~30% (off by default on PCIe 5.0 where raw throughput is faster).
- **Bit-Exact Verification & Fault Protection**:
  - **98 / 98 raw texture pairs** (direct, shadow modulation, specular, guide, motion, indirect, reflection) verified **byte-for-byte identical** across 14 audited frames with zero seam error;
  - Tested automatic single-GPU fallback on preflight failure and controlled drain/rejection on injected frame-number mismatch.

---

## Rendering Architecture

```mermaid
flowchart LR
    subgraph Primary["Primary GPU (Display · Upper Region)"]
        M1["Mirrored Scene & AS<br/>(Reuses Worker CPU Classification)"] --> M2["Upper Direct + Bounce Path Tracing<br/>(Dynamic Bands)"]
    end

    subgraph Worker["Worker GPU (Headless · Lower Region)"]
        W1["CPU Scene Classification + Local AS"] --> W2["Lower Direct + Bounce Path Tracing<br/>(Dynamic Bands)"]
        W2 --> W3["Segmented Export to<br/>VK_EXT_external_memory_host Ring"]
    end

    W3 -- "3-Slot Sync & Frame Guard" --> M3["Primary Async Import"]
    M2 --> M4["Full-Frame Merge"]
    M3 --> M4
    M4 --> M5["Primary Denoiser & Temporal History<br/>(Built-in or DLSS RR)"]
    M5 --> M6["Raster Composite & Present"]
```

---

## Benchmarks (Dual RTX 5090 · Native 4K)

> **Testbed**: Windows x64, Dual NVIDIA RTX 5090 (32 GB each, PCIe 5.0 ×8 + ×8, driver 621.47), Rust 1.100.1, Vulkan 1.4.357. Native **3840×2160** full-density tracing (`rate 1`), **4 paths/pixel**, **4 diffuse bounces**, built-in denoiser enabled; upscaling, DLSS RR, Frame Generation, and cross-GPU compression disabled. Speedup denominator is the **same build running single-GPU** on the exact same frozen frame.

### 1. Frozen-Scene Native 4K Throughput & GPU Frame Time (4 Representative Stages)

| Stage | Single-GPU FPS | Dual-GPU FPS | Speedup | Single GPU P50 / P95 (ms) | Dual Primary GPU P50 / P95 (ms) | Raw Data |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| **Sky (Stage 1)** | 49.67 | **92.11** | **1.854×** | 20.12 / 20.15 | **10.86 / 11.10** | [four-stage-4k.csv](reports/data/four-stage-4k.csv) |
| **Starship Hub** | 65.72 | **120.73** | **1.837×** | 15.20 / 15.25 | **8.20 / 8.65** | [four-stage-4k.csv](reports/data/four-stage-4k.csv) |
| **Water Cove** | 36.72 | **74.90** | **2.040×** | 27.43 / 28.03 | **13.28 / 13.74** | [scene-reuse-4k.csv](reports/data/scene-reuse-4k.csv) |
| **Lava** | 69.19 | **109.94** | **1.589×** | 14.44 / 14.48 | **8.99 / 9.80** | [scene-reuse-4k.csv](reports/data/scene-reuse-4k.csv) |

*Note: Same-frame splitting directly halves per-frame GPU time (primary GPU timestamps; full data in [latency-4k.csv](reports/data/latency-4k.csv)). On Water Cove, the dual-GPU pipeline also includes segmented direct lighting and opaque query optimizations, so the >2.0× figure reflects end-to-end pipeline speedup.*

### 2. Continuous Gameplay & Application Latency (180s Live)

In-app latency from game-thread frame handover to first present completion (excludes controller & display scanout; [raw CSV](reports/data/latency-4k.csv)):

| Stage (180s Live) | Present FPS | P50 (ms) | P95 (ms) | P99 (ms) |
| --- | ---: | ---: | ---: | ---: |
| **Starship Hub** | 79.88 | **9.22** | 13.59 | 18.21 |
| **Lava** | 115.41 | **18.36** | 24.99 | 28.69 |
| **Sky (Stage 1)** | 143.92 | **19.40** | 27.39 | 28.93 |
| **Water Cove** | 58.78 | **15.20** | 41.90 | 49.33 |

On the heaviest stage (Water Cove), cross-GPU merge wait tail is only **0.24 ms median** (`2.17 ms` P95); slow frames come primarily from heavy-load queueing and render time rather than PCIe transfer.

---

## Quick Start

> **Important**: This repository contains only our dual-GPU patches, standalone Vulkan benchmarks, validation scripts, tests, and data tables. It **does not** contain upstream FaceShip source code, game disc images (`.wbfs`/`.iso`), extracted `SB4E01` assets, generated game code, saves, or compiled binaries. Users must supply their own legally dumped US `SB4E01` disc data locally.

See [START-HERE.md](START-HERE.md) for the complete Windows Rust/Vulkan build steps and standalone Vulkan transfer testing (`tools/vk-transfer`).

### Launch Commands

After building, run from the repository root:

```powershell
# Default dual-GPU play (4K internal full density / 1080p window, 4 paths, 4 bounces)
.\PLAY.cmd

# Require strict dual-GPU startup (abort instead of falling back to single-GPU)
.\PLAY.cmd --require-dual

# Same-build single-GPU comparison
.\PLAY.cmd --single

# Opt-in hybrid lossless cross-GPU compression (~30% less PCIe payload)
.\PLAY.cmd --require-dual --hybrid

# Disable same-frame scene reuse & worker raster pruning for A/B comparison
.\PLAY.cmd --require-dual --no-scene --no-raster

# Borderless fullscreen on primary display
.\PLAY.cmd --borderless
```

**Runtime Options Summary**:
- `--scene` / `--no-scene`: Toggle same-frame CPU scene classification reuse (falls back to primary recomputation automatically on mismatch).
- `--raster` / `--no-raster`: Toggle worker-side redundant raster pruning.
- `--hybrid`: Enable hybrid lossless cross-GPU transport ([bandwidth data](reports/data/compression-4k.csv)).
- `--require-dual`: Disable automatic single-GPU fallback when preflight fails.

---

## Known Limitations & Next Steps

- **Water Cove 60 Hz Pacing**: 180-second live gameplay averages `57.29 Hz` logic clock (`58.78 FPS` total present); ongoing work targets worker bounce & merge tail latency (dispatch granularity, 2D tiling, parallel command recording).
- **Frame Generation**: Wired into the renderer but disabled by default pending foreground window focus fixes.
- **Hardware Scope**: Benchmarked on Windows x64 with dual RTX 5090 only; heterogeneous GPUs and multi-hour soak runs remain to be verified.

---

## Repository Structure

```text
faceship-mgpu/
├── PLAY.cmd                     # Default launcher for dual-GPU / single-GPU play
├── tools/
│   ├── build.py                 # Entry point to build and test the latest dual-GPU renderer
│   ├── vk-transfer/             # Standalone Vulkan dual-GPU cross-adapter transfer microbenchmark (Rust)
│   ├── pt-smoke/                # Standalone Vulkan ray-query pipeline smoke test (Rust)
│   ├── baseline/                # Single-GPU route runner, metrics & frame monitoring
│   ├── validation/              # Offline transfer, overlap & image validation scripts
│   └── release.py               # Explicit-allowlist clean GitHub snapshot & checksum packager
├── tests/                       # Automated Python test suite
└── reports/data/                # Archived 4K benchmark CSV datasets & async queue timeline SVG
```

---

## License & Legal Notice

This repository is licensed under the **[GNU General Public License v3.0](LICENSE)** to remain fully compatible with upstream [FaceShip](https://github.com/tangerineturtle1/Faceship). See [THIRD_PARTY.md](THIRD_PARTY.md) for pinned upstream revisions and strict non-distribution boundaries regarding copyrighted game assets.

---

## Development Credits

The code and documentation in this repository were developed with **Astra 6.3** and **Neon**.
