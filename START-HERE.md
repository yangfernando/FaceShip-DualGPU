# Windows 构建与上手指南

[English README](README.md) · [简体中文 README](README_CN.md) · [变更记录](RELEASE_NOTES.md) · [第三方依赖](THIRD_PARTY.md)

本指南说明如何在 Windows x64 上离线运行独立 Vulkan 双卡通信测试、拉取锁定版上游 FaceShip 源码、编译最新双卡路径追踪版本并启动游玩。

---

## 1. 环境与硬件要求

请将本仓库放在无空格、无非 ASCII 字符的短路径下（例如 `C:\faceship-mgpu`）：

| 项目 | 要求与实测版本 |
| --- | --- |
| **操作系统** | Windows 10 / 11 64 位（已登录的交互式桌面） |
| **显卡与驱动** | 两张支持 Vulkan Ray Query 与 `VK_EXT_external_memory_host` 的独立显卡（已实测双 RTX 5090，驱动 621.47，Vulkan 1.4.357） |
| **Rust 工具链** | `rustc` / `cargo`（已实测 1.100.1）+ MSVC C++ 桌面工具与 Windows SDK |
| **Python** | Python 3.10+（用于补丁组装、构建编排与自动化验收） |
| **本地游戏输入** | 仅运行独立通信基准（`vk-transfer`）与单元测试**无需游戏文件**；构建游戏本体需用户本机自备合法导出的美版 `SB4E01` 数据 |

---

## 2. 离线单元测试与独立 Vulkan 通信验证（无需游戏文件）

### 2.1 运行 Python 单元测试与发布校验

```powershell
python -B -X utf8 tools/release.py --check
python -B -X utf8 -m unittest discover -s tests -p "test_*.py" -v
```

### 2.2 编译并运行独立双卡 Vulkan 传输基准

`tools/vk-transfer` 与 `tools/pt-smoke` 不依赖任何游戏资产，可直接在任意双卡 Windows 机器上检验物理设备去重、`VK_EXT_external_memory_host` 导入与三槽分段回传吞吐：

```powershell
cargo build --release --manifest-path tools/vk-transfer/Cargo.toml
cargo build --release --manifest-path tools/pt-smoke/Cargo.toml
```

详细测试参数见 [tools/vk-transfer/README.md](tools/vk-transfer/README.md) 与 [tools/pt-smoke/README.md](tools/pt-smoke/README.md)。

---

## 3. 准备锁定版上游 FaceShip 与本地输入

本仓库锁定上游 **[FaceShip v1.1.4](https://github.com/tangerineturtle1/Faceship/tree/3aef36597dd2618f7b76915c980397f8a84993f1)**（提交 `3aef36597dd2618f7b76915c980397f8a84993f1`）。

1. 将锁定版本检出至 `upstream/` 并准备独立的原版构建树 `stock/`（保持 `upstream/` 干净）：

```powershell
git clone https://github.com/tangerineturtle1/Faceship.git upstream
git -C upstream checkout 3aef36597dd2618f7b76915c980397f8a84993f1
```

2. 按上游 FaceShip 说明，使用你本机合法导出的美版 `SB4E01` 数据放置于 `inputs/DATA`，并在 `stock/` 中完成首次原版代码生成与构建（确保 `stock/game/code/table/Cargo.toml` 生成完毕）。构建脚本会自动在 `build/` 下管理独立的 Cargo 缓存与生成源码树。

---

## 4. 构建最新双卡版本

在仓库根目录执行构建入口：

```powershell
python -B -X utf8 tools/build.py --test
```

构建脚本会自动核对上游提交哈希、重新编译 WGSL 着色器为 SPIR-V、运行 Rust 渲染/着色器/菜单单元测试，并生成构建清单与发布程序。

---

## 5. 启动游玩

```powershell
# 日常双卡游玩（默认 4K 内部全密度 / 1080p 窗口 / 4 路径 / 4 弹射）
.\PLAY.cmd

# 强制双卡（预检失败报错退出）
.\PLAY.cmd --require-dual

# 同版单卡对照
.\PLAY.cmd --single
```

- 游玩存档与图形设置均独立保存在 `runs/` 下，与原版完全隔离。
- 如需对比开关效果，可传入 `--no-scene --no-raster`、`--hybrid` 或 `--borderless`。
