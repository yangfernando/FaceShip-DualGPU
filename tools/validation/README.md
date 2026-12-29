# P1 传输矩阵

在 `faceship-mgpu/` 下使用 Python 3.10+ 和已编译的 `tools/vk-transfer/target/release/vk-transfer.exe`。可用 `--exe 路径` 显式指定程序。GPU 测试由同一台机器串行执行，运行期间不要启动游戏或第二个基准。

~~~powershell
python -B -m unittest discover -s tests -p test_transport.py -v
python -B tools/validation/transport.py plan --sizes odd --modes import --segments 4
python -B tools/validation/transport.py run p1-smoke-01 --sizes 720p --rates 1 --directions forward --frames 8
python -B tools/validation/transport.py check p1-smoke-01
python -B tools/validation/transport.py run p1-copy-01
python -B tools/validation/transport.py run p1-import-01 --modes import
python -B tools/validation/transport.py run p1-segments-01 --sizes 4k --segments 1 2 4 --modes copy import
~~~

第一条只运行 CPU 合成夹具。第二条只打印任务。每次 `run` 使用新编号并先执行 `--list`，任何错误默认停止，加 `--keep-going` 可在某项失败时继续其余组合，最终仍返回非零退出码。`check` 仅重新核对本地记录和汇总。

| 选项 | 默认值与含义 |
|---|---|
| `--sizes` | `720p 1080p odd 4k`，奇数尺寸为 1281×721 |
| `--directions` | `forward reverse`，正向 03:00.0 → 01:00.0，反向相反 |
| `--rates` | `1 2`，沿宽高向上取整，副卡负责从追踪高度向下取半处到末行 |
| `--modes` | `copy`，可另选 `import` |
| `--segments` | `1`，还可选 `2` 或 `4` |
| `--passes` | `verify timing`，逐帧完整内容校验和纯计时分进程执行 |
| `--frames`、`--warmup` | 每项记录 1000 帧，另预热 10 帧 |
| `--delay-ms`、`--timeout` | 默认不注入延迟，单次子进程最长 300 秒 |

`runs/<编号>/` 下的 `plan.json` 保存配置和二进制 SHA-256。逐项保留原始 JSON、进程状态、标准错误，另写 `report.json`、`summary.csv`、`summary.md`。离线检查从清单重建待测组合，核对原始输出摘要，重新计算统计量并比对三份汇总。

- 设备按 PCI、UUID、有效 LUID 与枚举别名去重。导入模式额外核对两端的支持标记和对齐值。
- 每端两张图都须为设备本地内存。逐段复算起始行、行数、每张图的偏移和总字节数。主机缓冲必须可见，当前导入实现另需一致内存。
- 逐帧核对预热后的序号、三槽轮换、上次槽位序号、验证标记和耗时。导入模式 CPU 复制耗时应为零，普通复制须大于零。单段总时间应覆盖三个阶段，多段允许重叠。

实际像素比对由 Vulkan 程序完成。离线检查只能核实保留记录的内部一致性，不能还原未记录的像素，也不能鉴别共同伪造的全部文件。

退出码 0 代表本次所选组合通过。只有全部尺寸、双向、两种 rate、校验和计时、每项至少 1000 帧且无延迟注入，`full_matrix_for_selected_modes_and_segments` 才为真，范围限于本次选定的路径和分段数。默认矩阵共 32 项。正式性能引用不含校验或人工延迟的纯计时记录。P50、P95、P99 用最近秩计算。有效吞吐量按双图有效总字节除以平均端到端时间换算，不能代表实际总线带宽。分段时出卡、CPU 和入卡耗时可能重叠，不相加估算总耗时。

## 补充实验 · 合成计算与传输并发

`overlap.py` 使用单独构建的 `build/p1-overlap/release/vk-transfer.exe`，可用 `--exe` 指定位置。固定 4K、正向、主机内存导入和 4 段。每个 rate 与每个强度都先校验再计时。仅使用计算结果抽样和两次传输内容校验均通过的同配置计时任务。运行失败时停止并保留现场。

~~~powershell
python -B -m unittest discover -s tests -p test_overlap.py -v
python -B tools/validation/overlap.py plan --overlap 1024 4096 8192
python -B tools/validation/overlap.py run p1-calibrate-01 --overlap 1024 4096 8192 --rates 1 --frames 8 --warmup 2
python -B tools/validation/overlap.py run p1-overlap-01 --overlap 1024 4096 8192 --frames 60 --warmup 10
python -B tools/validation/overlap.py check p1-overlap-01
~~~

`--overlap` 为每个线程的循环次数，取值 1–32768。固定 1,048,576 个线程。每个序号配对比较独立计算、独立传输和并发执行的耗时。脚本同时验证原传输矩阵的内容标记、行区间、槽位及阶段耗时，另核对计算强度、队列及并发时间范围。

`report.json` 以微秒列出独立、并发与差值的均值及 P50/P95/P99。`summary.md` 以毫秒列出均值及并发 P95。节省量按独立计算加独立传输再减并发耗时计算，增量按并发耗时减独立计算耗时计算。两个差值都保留负数。这个短测无法代替正式的传输矩阵，也不能预测游戏真实加速比。

### 独立计算队列族

默认使用目标卡同一队列族的 0 号传输队列和 1 号计算队列。加 `--async-compute` 时自动选用 `build/p1-async/release/vk-transfer.exe`，传输和计算分别使用不同队列族的 0 号队列。脚本要求记录明确标记异步模式，两种队列族编号不同，并且同一配置的校验与计时任务使用相同的队列族组合。旧版同族记录未提供异步字段，仍可使用原命令离线复核。

~~~powershell
python -B tools/validation/overlap.py run p1-async-001 --overlap 4096 16384 --frames 1000 --warmup 30 --async-compute
python -B tools/validation/overlap.py check p1-async-001
~~~

队列族分离仅验证提交方式。实际工作是否重叠仍需结合并发时间、独立时间和波动判断。
