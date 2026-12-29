# P1 双卡 Vulkan 传输基准

独立 Rust 工具，在同一 Vulkan 实例内打开两个物理设备。默认每张卡使用一个支持计算的队列。开启并发对照时，目标卡额外使用一个计算队列。测试两张 RGBA16F 图像下半部分从源卡到目标卡的传输，使用计算着色器模拟数据。工具不建窗口或交换链。结果只能说明此传输路径和合成计算的开销，不能直接推导游戏帧率。

## 构建和复测

在此目录的 Windows PowerShell 中执行。构建需要 Rust 与 MSVC。首次构建会下载 Cargo.lock 所列依赖。Naga 负责将 [pattern.wgsl](src/pattern.wgsl) 和 [load.wgsl](src/load.wgsl) 编译进程序。以下命令使用独立复测目录，保留原始矩阵的 `target/release/vk-transfer.exe`、同族双队列版 `build/p1-overlap/release/vk-transfer.exe` 和独立计算族版 `build/p1-async/release/vk-transfer.exe`。后两个路径以项目根目录为起点。

~~~powershell
$env:CARGO_TARGET_DIR = [IO.Path]::GetFullPath((Join-Path $PWD '..\..\build\p1-retest'))
cargo build --locked --release
cargo test --locked --release
cargo clippy --locked --release --all-targets -- -D warnings
$exe = Join-Path $env:CARGO_TARGET_DIR 'release\vk-transfer.exe'
& $exe --list
& $exe --src 03:00.0 --dst 01:00.0 --width 1280 --height 720 --rate 1 --frames 8 --warmup 3 --mode copy --segments 1 --verify
& $exe --src 01:00.0 --dst 03:00.0 --width 1281 --height 721 --rate 2 --frames 8 --warmup 3 --mode import --segments 4 --verify --delay-ms 2
& $exe --src 03:00.0 --dst 01:00.0 --width 3840 --height 2160 --rate 1 --frames 1000 --warmup 10 --mode import --segments 4
~~~

按实际设备地址替换示例参数。每次只运行一组。先对相同参数做 `--verify` 正确性检查，再去掉该参数单独计时。运行失败请检查标准错误和 `$LASTEXITCODE`。负测示例如下，预期非零退出并报告 `bad_pixels` 和第一个错误坐标。

~~~powershell
& $exe --src 03:00.0 --dst 01:00.0 --frames 4 --warmup 0 --verify --inject-stale
~~~

### 设备与内存

- `--list` 仅列举带 PCI 信息的 Vulkan 设备。相同 PCI 与 UUID 合并成一项，`aliases` 为本次的原始枚举下标。两者不一致时中止。运行时要求显式指定两个不同的 PCI 地址，拒绝相同 UUID 或相同有效 LUID。正反向测试交换 `--src` 和 `--dst` 即可。工具不检测主屏归属。
- 两端各有一对独立图像，使用最优平铺和 GENERAL 布局。优先选择 CPU 不可见的 DEVICE_LOCAL 内存。实际图像标志见 `src_images` 和 `dst_images`。
- `copy` 为两端独立的持久映射主机缓冲。源卡写完后，主机对非一致内存执行 invalidate，复制有效字节，在需要时 flush 目标缓冲，然后提交目标卡读取。
- `import` 使用 VK_EXT_external_memory_host。每槽每段分配独立的主机内存块，大小覆盖两端内存需求，以两端较大的对齐值对齐。每卡各导入一次，两端各自查询对应指针的内存类型，要求 HOST_VISIBLE 和 HOST_COHERENT。拒绝不兼容、不可导入或要求专用分配的缓冲。主机等源卡完成后提交目标卡读取，省去 CPU 数据复制，仍要经过主机内存。两端设备释放导入对象后才释放主机内存。不支持此模式时直接失败，不静默切换。
- 按 [VkMemoryAllocateInfo 的主机指针导入规则](https://docs.vulkan.org/refpages/latest/refpages/source/VkMemoryAllocateInfo.html)处理内存分配，尤其是 VUID 01744、01745、02806。旧版若在主机指针导入时设置了 VkMemoryDedicatedAllocateInfo.buffer，即使驱动接受也应重测。

### 数据、同步和校验

1. 每帧计算追踪尺寸 `W = ceil(width / rate)`，`H = ceil(height / rate)`。支持 rate 1 和 2，宽高均为 1 到 8192。传输行区间是 `[floor(H/2), H)`，有效载荷为 `16 × W × ceil(H/2)` 字节。分为 1、2 或 4 个连续的非空区间。每段缓冲先存 around，再存 specular，均紧密排列。顶层 `ranges` 记录每段的起始行、行数、有效字节、两图偏移和内存标志。
2. 包含预热的全局序号为 `serial`，真实缓冲槽为 `serial % 3`。每槽有独立的分段缓冲，复用前检查槽中上次完成的序号。每个源像素用四个可由半精度精确表示的正数编码坐标、图层和完整帧序号。目标卡在校验模式先将两图全屏填成 -1。等待图像准备完成后才开始计时。
3. 主机依序提交所有源卡图像到缓冲的复制，每段有独立 Fence。依序等待各段，收到一段后立即执行该段的主机交接和目标卡上传提交。此时源卡可继续导出后续段。目标卡读完全部分段后才结束计时，随后才允许下一帧运行。每个 Fence 最多等待 10 秒，超时打印诊断并以退出码 3 终止，避免回收仍在使用的资源。
4. `--verify` 在目标卡逐像素检查两张图的上段哨兵和下段数据，统计出错坐标数，检查完整工作组计数。任一预热帧或正式帧不一致都会中止。`--inject-stale` 故意跳过一次首段导出，使同一槽中三帧前的内容进入目标卡。该选项需要开启校验并至少运行四帧（含预热）。`--delay-ms N` 每帧在第一段源卡完成后插入主机延迟，延迟计入总时长。

三槽按帧轮换，当前每帧都会等待目标卡全部完成。这验证了槽位回绕、陈旧数据检测及同帧分段重叠。另可用合成计算检查双队列提交的收益。尚未覆盖多帧同时在途、真实游戏着色与复制并发、热切换尺寸或设备移除恢复。

### 输出与计时边界

成功时标准输出为一个 JSON 对象，`results` 只含正式帧。`frame` 从 0 开始，`serial = warmup + frame`，`previous_serial` 是此槽上次完成的序号，初次使用为 null。`verified` 仅在开启内容校验且该帧通过时为 true。

全部时间取自主机单调时钟，单位为微秒。没有直接读取 GPU 时间戳，不能据此区分驱动提交、队列排队、硬件执行和主机唤醒各占多少时间。

| 字段 | 区间 |
|---|---|
| `total_us` | 首次源卡提交前至主机确认全部目标卡 Fence 完成。包含提交、等待、主机交接和可选延迟，排除命令录制、图案生成、目标清空、校验和 JSON 输出。 |
| `out_us` | 同一开始时刻至主机收到最后一段源卡完成。多段时包含较早分段的主机处理。 |
| `cpu_us` | copy 各段 invalidate、CPU 复制和 flush 的主机耗时之和。import 此项为 0，仍有主机提交与等待。 |
| `in_us` | 第一段目标卡提交前至主机确认全部目标卡 Fence 完成。多段时包含尚未交接分段的等待。 |

多段时区间存在重叠，不能简单相加。有效吞吐量按 `bytes / total_us / 1000` 得到十进制 GB/s，只计算一份有效载荷。计时模式的 `verified=false` 表示该轮没有逐像素校验。

## 目标卡计算并发对照

`--overlap N` 默认为 0，保留上面的单次传输和输出格式。取值 1–32768 时，每个追踪序号会测试独立传输、独立计算与两者同时提交三种条件。以下示例先做短校验，再对同一负载计时。

~~~powershell
& $exe --src 03:00.0 --dst 01:00.0 --width 3840 --height 2160 --rate 1 --mode import --segments 4 --overlap 4096 --warmup 1 --frames 4 --verify
& $exe --src 03:00.0 --dst 01:00.0 --width 3840 --height 2160 --rate 1 --mode import --segments 4 --overlap 4096 --warmup 10 --frames 1000
~~~

- 默认要求目标卡在同一队列族提供两条支持计算的队列。0 号队列执行原有传输，1 号队列执行合成计算。两者各有独立命令缓冲、Fence 和资源。若设备无法提供则返回错误。顶层 `queue_family`、`transfer_queue`、`compute_queue` 记录实际选择。异族对照见下节。
- 固定启动 16,384 个工作组，每组 64 个线程。每线程做 N 次有依赖的整数运算，每组把结果求和并写入独立 64 KiB 主机可见缓冲。负载大小与 rate 和分辨率无关，可改变 N 对照不同的计算时长。顶层 `compute_threads` 为 1,048,576，`overlap` 为 N。
- 偶数序号先独立传输和独立计算，再并发提交。奇数序号先并发提交，以减少固定顺序引入的偏差。两次传输分别重新绘制图案，使用相同序号、槽位及分段。两次计算也使用相同的序号和 N。各条件完成后才开始下一项，`concurrent_first` 表示本帧是否先测并发。
- 并发测量开始后先提交所有源卡导出，再立即提交目标卡计算。随后等待和交接各段，主机确认上传和计算都完成后停止计时。`--delay-ms` 同时作用于独立传输和并发传输，各加一次。`--verify` 对两轮传输分别检查全部像素，并在每次计算前写入错误哨兵，结束后按序号轮换抽查一个工作组的 64 线程求和结果，与 CPU 对照。计算抽查及哨兵写入不计时。

| 逐帧字段 | 含义 |
|---|---|
| `total_us` | 独立传输。原有的 `out_us`、`cpu_us`、`in_us` 仅对应此轮。 |
| `compute_us` | 独立合成计算提交前至主机收到计算完成信号。 |
| `concurrent_transfer_us` | 并发轮提交源卡任务前至主机收到全部目标上传完成信号，包含计算提交的主机开销。 |
| `combined_us` | 并发轮同一起点至主机确认传输和计算均完成。 |

按帧比较 `total_us + compute_us - combined_us` 可估算并发节省的时间。若为负数应原样记录。双队列提交不保证硬件并行执行。主机计时包含调度、驱动与 Fence 等待，合成负载也不具备游戏光追的访存特征。

### 独立计算队列族

在同一份程序中给 `--overlap N` 增加 `--async-compute`，仅改变目标卡合成计算所用的队列。传输仍使用族 0 的队列 0。程序选择另一个具有 COMPUTE 且不含 GRAPHICS 的队列族，使用其 0 号队列。找不到合适的队列族、原传输队列族不为 0 或 N 为 0 时返回错误。报告新增 `async_compute=true` 和 `compute_family`。比较两个队列时同时核对族编号和族内下标。

两组对照均从计算队列所属族的独立命令池分配合成计算命令，使用单独的 Fence、描述符集和求和缓冲。该缓冲只供合成计算队列及主机抽查使用。计算命令不访问传输图像或分段缓冲，无需在这两个队列族之间转移图像所有权。

~~~powershell
$params = @('--src','03:00.0','--dst','01:00.0','--width','3840','--height','2160','--rate','1','--mode','import','--segments','4','--overlap','4096')
& $exe @params --warmup 1 --frames 4 --verify
& $exe @params --warmup 1 --frames 4 --verify --async-compute
& $exe @params --warmup 10 --frames 1000
& $exe @params --warmup 10 --frames 1000 --async-compute
~~~

实测构建时同族双队列版的 `CARGO_TARGET_DIR` 使用项目内 `build/p1-overlap`，增加独立计算族后的版本使用 `build/p1-async`。对照队列族时建议在后者同一构建内切换参数，并固定 N、内部尺寸、分段数、预热与采样次数。
