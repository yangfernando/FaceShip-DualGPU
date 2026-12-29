# P0 Vulkan 路径追踪管线兼容性检查

这个工具逐张尝试在本机两张 RTX 5090 上创建 FaceShip v1.1.4 的计算管线。它没有游戏依赖，不创建窗口或交换链，不向 GPU 提交命令。成功仅证明设备特性、布局和管线创建通过。它不能验证场景构建、光线查询运行结果、游戏画面或实际帧时间。

## 离线构建与 CPU 测试

在 `faceship-mgpu/` 下使用 PowerShell。以下命令使用本机 P0 上游构建已准备的 Cargo 缓存和独立 target。若依赖已在默认缓存中，可省略 CARGO_HOME 这一行。测试只检查本地 SPIR-V、解析器和布局数量，不加载 Vulkan。

~~~powershell
$env:CARGO_HOME = (Resolve-Path build/p0/cargo).Path
cargo test --manifest-path tools/pt-smoke/Cargo.toml --release --offline --locked -j 2
cargo build --manifest-path tools/pt-smoke/Cargo.toml --release --offline --locked -j 2
~~~

## 运行

在机器没有其他性能任务时单独执行。默认依次检查 01:00.0 与 03:00.0，按 PCI 和 UUID 去重。可加 `--pci 03:00.0` 仅检查其中一张。默认创建 `cs_bounce`，加 `--direct` 同时检查普通直接光管线。

~~~powershell
tools\pt-smoke\target\release\pt-smoke.exe --direct
~~~

工具从构建时的项目路径读取 [pathtrace.spv](../../upstream/crates/render/shaders/pathtrace.spv)，核对 SHA-256 并解析真实的 SPIR-V 计算入口。要求 [gpu.rs](../../upstream/crates/render/src/gpu.rs) 中的光追特性、扩展和资源限值，以及 Vulkan 1.3 的动态渲染、同步 2。按 [trace.rs](../../upstream/crates/render/src/trace.rs) 定义创建 28 个描述符绑定，其中 5 和 6 支持部分绑定，推送常量范围为 128 字节。`cs_bounce` 保持默认特化，普通 `cs_direct` 使用常量 ID 0x100、值 1。更新上游时需重新审查这些约束。

每张选定卡都通过时，退出码为 0、JSON 顶层 `ok` 为真，且所有管线的 `pipeline_created` 为真。`creation_ms` 是主机创建调用耗时，可能受驱动缓存影响。保留 stdout、stderr、退出码和可执行文件摘要以便复核。
