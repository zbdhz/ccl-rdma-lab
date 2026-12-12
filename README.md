# ccl-rdma-lab：SimAI + SimCCL + ns-3 软件仿真实验

这是纯 CPU 离散事件仿真：A100、GPU、NIC 均为模型，不需要 CUDA、物理 GPU 或 RDMA 网卡。

## 获取并构建

```bash
git clone https://github.com/zbdhz/ccl-rdma-lab.git
cd ccl-rdma-lab
git submodule update --init SimAI
git -C SimAI submodule update --init SimCCL ns-3-alibabacloud
mkdir -p logs
./build.sh > logs/build.log 2>&1
./run-smoke.sh
```

已验证环境：Ubuntu 22.04、GCC/G++ 11.4、CMake 3.22.1、Python 3、GNU make、Boost 开发头文件。
脚本优先使用 `/usr/bin/cmake`；上游 ns-3 建议不使用 Ninja。
选择性初始化子模块即可，不需要 AICB 或 CLEM。

## 运行

```bash
cd /path/to/ccl-rdma-lab
./run-smoke.sh
```

每次在 `results/smoke-时间-随机串/` 下生成独立结果，并保存当次输入配置。单次设置 180 秒宿主机超时。

### 八卡 AllReduce 选路对照

在包含 `ecn-quadrant-cc-lb` 网络后端改动和配套 SimAI 前端改动的工作区执行 `./build.sh`，然后运行：

```bash
python3 run-dcqcn-lb-comparison.py --seed 1
```

[实验输入](inputs/dcqcn-lb-8gpu) 使用两台各四卡服务器和四条等跳数跨机路径，容量为 100/200/200/200 Gbps。两个实验均使用 DCQCN 和相同的乱序接收设置，执行每 rank 4 MiB 和 16 MiB 的 Ring AllReduce。`ecmp` 组按流哈希固定出口，`random-rr` 组按种子和流四元组计算起点，再按数据包序号轮询出口。

脚本验证每组 QP 完成数与各 rank 的收发字节数，在 `results/dcqcn-lb-8gpu-*` 保存输入、日志、AllReduce 耗时和跨服务器 P99 FCT（`comparison.csv`），以及各上联包数、字节数和 ECN 标记计数（`paths.csv`）。

### EECN 窗口策略

使用 `SIMAI_RDMA_LB=eecn-window` 启用插件。在现有八卡用例中可用下面的命令对照 ECMP、随机起点逐包轮询和 EECN。热点用例将两端 100 Gbps 交换机端口的 ECN 阈值设为 20/40 kB。

```bash
python3 run-dcqcn-lb-comparison.py --eecn --hot-path --seed 1
```

原有 `eecn-window` 按每条路径的 3 个 ACK 样本更新权重。消融实验另外提供 `eecn-spatial` 和 `eecn-spatiotemporal`。两者使用同一观察窗口和最低样本数，后者额外根据相邻有效窗口的标记率变化调整降权，三组均使用普通 DCQCN。

`SIMAI_RDMA_LB=eecn-ewma` 启用独立的逐包选路策略。发送端按 QP 和逻辑路径对 ACK 回传的普通 CE 标记做 128 µs 半衰期的指数衰减估计，决策至少需要 3 个衰减后的等效样本。路径标记率达到 20% 且存在近期标记率不超过 10% 的备选路径时，降低其发送配额。冷却时间为 64 µs，标记率降至 10% 或以下时逐步恢复配额。加权轮询在完整一轮内固定配额，每条路径保留至少一个包的配额用于采样。QP 的限速由 DCQCN 控制。

在 `run-scenario-a.py --ablation` 的命令中加 `--ewma`，即可加入这一组。`comparison.csv` 中的 `foreground_qp_span_us` 从首个前台 QP 启动计到最后一个完成，`cross_p99_fct_us` 统计跨服务器 QP 的尾延迟。

```bash
python3 run-scenario-a.py --ablation --ewma --seed 1 --size-mib 16 --window-us 256 --bg-per-leaf 32 --warmup-us 1000
python3 run-scenario-a.py --ablation --ewma --seed 1 --size-mib 16 --window-us 256 --bg-per-leaf 16 --bg-packets 1000 --warmup-us 300 --second-hot-start-us 650
python3 run-dcqcn-lb-comparison.py --eecn --ewma --hot-path --seed 1
```

```bash
python3 run-scenario-a.py --ablation --seed 1 --bg-per-leaf 32 --warmup-us 1000
python3 run-scenario-a.py --ablation --seed 1 --bg-per-leaf 32 --warmup-us 1000 --window-us 64
python3 run-scenario-a.py --ablation --seed 1 --bg-per-leaf 16 --bg-packets 1000 --warmup-us 300 --second-hot-start-us 650
```

场景 A 的 `--bg-packets` 每单位对应 1,000 B 后台载荷。第三个命令在 650 µs 向另一条路径追加后台流，两批流可能重叠。脚本核对前景 QP 的端点与载荷，并输出整个前景 QP 活跃区间的完成载荷吞吐。路径索引通过 ns-3 PacketTag 随 ACK 返回，报文上的 CNP 位提供标记观测。

可用 16 MiB 负载追踪一条 QP 从反馈到实际出口的变化。

```bash
python3 run-scenario-a.py --ablation --diagnostics --seed 1 \
  --size-mib 16 --bg-per-leaf 32 --warmup-us 1000 --window-us 64
```

每个运行目录的 `eecn-ack.csv`、`eecn-window.csv` 和 `eecn-route.csv` 可按 `src,dst,sport` 关联。窗口时间由 `epoch × window_us` 得到，网络事件时间为纳秒。以 256 µs 窗口复跑时可关闭逐包诊断，使用各组的 `comparison.csv` 和 `run.log` 比较耗时、有效吞吐和权重更新次数。

下面的测试覆盖单路径热点、标记率升降、样本不足和全路径偏热时的选路判据。

```bash
g++ -std=c++17 -I SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model \
  tests/eecn-window-policy.cc -o /tmp/eecn-window-policy-test
/tmp/eecn-window-policy-test
```

## 测试条件

- 2 台虚拟服务器，每台 8 个 A100 模型，共 16 rank，组成一个集合通信组。
- Rail-optimized 拓扑：8 个接入交换机、1 个上层交换机、每服务器 1 个 NVSwitch。
- NIC 和交换机间链路 100 Gbps、每链路传播时延 500 ns；GPU 到 NVSwitch 链路 2400 Gbps、25 ns。
- AllReduce：每 rank 1 MiB 和 4 MiB 两种消息大小。
- SimCCL v2.30 行为模型；禁用 NVLS，保留跨节点 Ring 通信。
- RDMA 后端：CC_MODE=1（DCQCN / Mellanox 风格），开启 ECN 与动态 PFC 阈值，载荷 MTU 9000 B，无随机丢包。
- 仿真单线程，模拟时间上限 1 秒；无 GPU kernel 执行或数据数值正确性验证。

## 文件

- `inputs/allreduce.txt`：通信负载。
- `inputs/topology.txt`：网络拓扑。
- `inputs/SimAI.conf`：网络和拥塞控制参数；文件路径相对运行目录。
- `results/*/ncclFlowModel_EndToEnd.csv`：端到端统计。
- `results/*/ncclFlowModel_detailed_flows.csv`：SimCCL 拆解出的流。
- `results/*/fct.txt`：ns-3 RDMA 完成记录。
- `results/*/run.log`、`SimAI.log`：运行日志。
- `logs/build.log`：首次编译日志。
- `versions.json`：GitHub 源码版本锁定记录。

## 构建

```bash
cd /path/to/ccl-rdma-lab
mkdir -p logs
./build.sh > logs/build.log 2>&1
```

使用 Ubuntu 22.04 的 GCC 11.4 和 `/usr/bin/cmake` 3.22.1，默认 2 个编译任务。通过 `BUILD_JOBS` 可调整并发。
构建脚本按照上游的源码集成方式复制 ASTRA-sim 前端和 SimCCL mock 到 ns-3 后端，
只配置必要模块及其自动依赖，构建 AstraSimNetwork 目标，启用 MTP，禁用额外 examples/tests。
不调用上游向 `/etc/astra-sim` 创建目录的包装脚本。整个实验放在本目录。

Git 子模块指针锁定实际源码版本，`versions.json` 同时记录 Fork 地址、实际 commit 和上游基线。
当前仓库的 `SimAI` 指向 `zbdhz/SimAI` 的 `local-rdma` 分支中的固定提交。
ns-3 当前实验版本发布在 `zbdhz/ns-3-alibabacloud` 的 `ecn-quadrant-cc-lb` 分支，原基线保存在 `simai-lab-baseline`。复现实验时用 `git submodule update --init` 检出父仓库锁定的提交。
原有许可证与版权声明保留在各源码仓库中。

本次是软件集成冒烟测试，性能数字是模型输出，尚未经过实机校准。

## 本地修复与验证

原部署机器保留首次未修改上游的运行结果；运行产物和编译日志不纳入 Git。
发现上游 `entry.h` 的发送延迟表采用纳秒，却又乘以 1000 后传入 `Time(...)`；
当前 ns-3 默认分辨率为纳秒且未切换到皮秒，因而启动延迟被放大 1000 倍。
本地改为显式 `NanoSeconds(send_lat)` 并移除多余倍乘。
补丁：`patches/0001-explicit-send-latency-nanoseconds.patch`。修复已提交到锁定的 SimAI 版本，正常克隆后不要重复应用。补丁仅供审阅或移植到未修复的上游版本。

`run-smoke.sh` 清除外部 AS_SEND_LAT 覆盖，使用修复后的默认延迟表。
`verify-results.py` 核对全部流完成、跨服务器流存在、16 个 rank 的收发字节数、
Ring AllReduce 理论通信量，以及冒烟案例时延单位是否异常。
验证通过后生成 `summary.json` 并更新 `results/latest` 链接。
CSV 中时间字段为微秒；FCT 文本的起止/持续时间字段为当前分辨率的纳秒。
无通信的 backward 字段可能出现 `-nan` 带宽（上游对零通信求商），不代表本测试的 forward AllReduce 失败。

## 已完成的测试结果

从个人 Fork 全新克隆、从零编译并运行的验证见 [独立测试报告](docs/fork-verification.md)。

状态：**PASS**。已验证基线见 [`docs/validated-smoke-summary.json`](docs/validated-smoke-summary.json)；本机最近一次成功运行结果写入 `results/latest/summary.json`。

| AllReduce 每 rank 消息大小 | 模型通信耗时 |
|---|---:|
| 1 MiB | 255.894 µs |
| 4 MiB | 275.912 µs |

7,680 条流全部完成，其中 960 条跨服务器；总通信量 157,286,400 B。
每个 rank 发送和接收各 9,830,400 B，符合两次 Ring AllReduce 的理论通信量。
本地工程含构建产物约 820 MiB。没有额外安装系统软件包。

## 开发和同步

详细操作见 [多层子模块开发指南](docs/submodule-development.md)，包含修改目录、分支、构建和逐层推送示例。

仓库关系：`ccl-rdma-lab → SimAI → SimCCL / ns-3-alibabacloud`。
修改子模块前先创建开发分支（例如 `git switch -c my-rdma-change`）。
先在最内层仓库提交并推送，再在父仓库提交子模块指针，最后更新实验仓库的 SimAI 指针。
修改依赖后同步更新 `versions.json`，并重新运行冒烟测试。

例如修改 RDMA 后端后，在 SimAI 中执行 `git add ns-3-alibabacloud` 并提交；
然后回到实验目录执行 `git add SimAI` 并提交。每层都需要单独 push。
如要同步上游，请在各仓库中使用 `upstream` 远程；Git 远程配置是本机设置，不会随 clone 传播。
