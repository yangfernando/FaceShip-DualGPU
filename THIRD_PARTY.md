# 第三方依赖、上游版本锁与合规声明

[English README](README.md) · [简体中文 README](README_CN.md) · [构建指南](START-HERE.md) · [GPL-3.0 许可证](LICENSE)

本仓库仅分发双 GPU 调度、Vulkan 跨卡传输、补丁构建脚本、独立基准工具、单元测试与实测汇总数据，采用与上游一致的 **[GNU General Public License v3.0](LICENSE)** 开源，**不随仓库分发任何上游源码副本、游戏光盘镜像、解包资源、生成游戏代码或编译二进制**。

---

## 锁定上游与工具依赖

| 组件 | 锁定版本 / 来源 | 许可协议 | 本机用途 |
| --- | --- | --- | --- |
| **FaceShip** | [v1.1.4 · `3aef36597dd2`](https://github.com/tangerineturtle1/Faceship/tree/3aef36597dd2618f7b76915c980397f8a84993f1) | GNU GPL v3.0 | 锁定基线（Rust + Vulkan Ray Query + WGSL 渲染器与构建链） |
| **Rust / Cargo 工具链** | 本机安装（实测 `1.100.1`） | MIT / Apache-2.0 | 编译 `vk-transfer`、`pt-smoke`、着色器与实验版渲染器 |
| **Vulkan Runtime / SDK** | NVIDIA Vulkan `1.4.357` | Apache-2.0 / 厂商驱动许可 | 双 `VkDevice` 初始化与 `VK_EXT_external_memory_host` 跨卡导入 |
| **Python / MSVC / Windows SDK** | Python 3.10+、Visual Studio C++ 桌面工具 | PSF / Microsoft | 补丁生成、离线测试、图像对比与原生链接 |

---

## 严禁提交或分发的本地文件

构建游戏本体需用户在本机自行提供合法导出的美版 `SB4E01` 数据。以下本地文件均已通过 `.gitignore` 和发布白名单（[tools/release-files.txt](tools/release-files.txt)）严格排除，**请勿**在提交、Issue、PR 或附件中上传：

- 任天堂 Wii 光盘镜像与提取资产（`*.wbfs`、`*.iso`、`*.rvz`、`*.dol`、`*.arc`、`inputs/`、`WIIUSA1108/`、`game/code/`）；
- 游戏存档、缓存、截图与原始纹理读回（`nand*/`、`saves/`、`*.sav`、`*.ppm`、`*.rgba16f`、`runs/`）；
- 上游检出目录、本机清理清单与全部编译产物（`upstream/`、`stock/`、`build/`、`target/`、`*.exe`、`*.dll`、`*.pdb`、`reports/cleanup-assets.csv`、`reports/cleanup-inventory.csv`）。
