# 实验复现与数据核查

[返回实验报告](README.md)

以下命令均从 `/home/gtx/rdma/ccl-rdma-lab` 执行。只想验证报告数字时，执行第 1 节即可。要重新运行仿真，再执行第 2 至 4 节。

## 1. 用随文数据复算

[汇总脚本](summarize.py) 仅依赖 Python 3.9 及以上版本的标准库。它读取两份逐次结果，检查所有场景、消息大小、方案与种子是否齐全，重算全部 44 行统计量并与随文汇总表逐字段对照。主指标、配对胜次数和降幅从逐次记录计算。标准输出为 CSV，配对结果写到标准错误。

```bash
cd /home/gtx/rdma/ccl-rdma-lab
python3 docs/paper/summarize.py > /tmp/ccl-ecn-means.csv
diff -u docs/paper/data/means.csv /tmp/ccl-ecn-means.csv
```

`diff` 没有输出即表示一致。报告对应的原始日志仍在本机 `logs/` 时，还可从 30 个批次的 `summary.json` 独立汇总。这个入口会检查各批次均为 `PASS`、各模式的输入文件一致、所有批次使用同一份模拟器二进制。

```bash
python3 docs/paper/summarize.py --logs logs > /tmp/ccl-ecn-from-runs.csv
diff -u docs/paper/data/means.csv /tmp/ccl-ecn-from-runs.csv
```

| 随文文件 | 记录粒度 | 本次数量 |
|---|---|---:|
| [alltoall.csv](data/alltoall.csv) | 场景 × 算法 × 种子 | 160 行 |
| [allreduce.csv](data/allreduce.csv) | 算法 × 种子 × 消息大小 | 60 行，来自 30 次仿真 |
| [means.csv](data/means.csv) | 场景 × 消息大小 × 算法 | 44 行 |
| [qp-example.csv](data/qp-example.csv) | 带有路径标签的 ACK 及其决策，取自额外诊断运行 | 12 行，未纳入性能汇总 |

原始运行目录保存在逐次结果的 `run_dir` 字段中，按项目根目录解析。根目录的 `results/` 和 `logs/` 由 Git 忽略，以上随文数据可以独立复算表格。原始运行目录中的逐包日志没有复制到本文目录。

## 2. 确认代码和构建环境

本页记录 2026-12-13 的首轮实验。下列提交号是当时各仓库的基础版本，联合控制策略及其集成改动当时还在工作区。仅检出这些基础提交无法重建当时的联合控制版本。后续实验增加了后台流收尾和计数器等功能。继续开发时请使用[2026-12-18 交接版本](handoff-2026-12-18.md)和对应的[版本清单](../../versions.json)。精确复核首轮数字请使用第 1 节的随文数据。

| 仓库 | 基础提交 | 重点检查 |
|---|---|---|
| ccl-rdma-lab | `81dfca6` | 三个实验入口、[指标解析](../../rdma_metrics.py)和[联合策略测试](../../tests/eecn-joint-policy.cc) |
| SimAI | `c291296` | [common.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L123) 的模式映射及计数器 |
| ns-3-alibabacloud | `a281947` | [联合策略](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/eecn-joint-policy.h)、RdmaHw、QP 状态、构建文件 |
| SimCCL | `fd7cd57` | v2.30 行为模型 |

本次 30 个批次记录的 `SimAI/bin/SimAI_simulator` 的 SHA-256 为 `7def1a667d6969c79dc598e14b567b79adf73761b03c2cef0d832f670ff0e073`。该值用来核实本轮运行是否使用同一二进制。跨机器重新编译时，工具链和调试路径也会影响文件摘要。

本机采用本地 Boost 头文件。若系统已安装 `libboost-dev`，可以省去设置 `CPLUS_INCLUDE_PATH` 的一行。构建细节见 [build.sh](../../build.sh)。

```bash
cd /home/gtx/rdma/ccl-rdma-lab
(
  set -e
  unset LD_LIBRARY_PATH
  export CPLUS_INCLUDE_PATH=/home/gtx/rdma/.deps/boost/usr/include
  mkdir -p logs
  BUILD_JOBS=16 ./build.sh > logs/paper-build.log 2>&1
  sha256sum SimAI/bin/SimAI_simulator
  ./run-smoke.sh
)
```

默认冒烟用例使用另一套 16 卡 AllReduce 输入，作用是检查构建与基础通信。它的 1 MiB 和 4 MiB 结果不计入本文比较。三个策略单元测试可单独运行。

```bash
(
  set -e
  policy_tmp=$(mktemp -d)
  for test in window ewma joint; do
    g++ -std=c++17 -Wall -Wextra -Werror \
      -I SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model \
      "tests/eecn-$test-policy.cc" -o "$policy_tmp/$test"
    "$policy_tmp/$test"
  done
)
```

## 3. 先复现一组，再看反馈过程

[固定热点入口](../../run-scenario-a.py) 运行下列命令后会打印 `Results:` 和 `Comparison:`。前者给出本次批次目录，后者给出各方案的指标表。加上 `--diagnostics` 会输出逐 ACK 的决策记录，额外占用磁盘。只检查完成时间时可以去掉这个参数。

```bash
env -u LD_LIBRARY_PATH python3 run-scenario-a.py \
  --ablation --eecn --ewma --joint --seed 6 \
  --size-mib 16 --window-us 256 --bg-per-leaf 32 --warmup-us 1000 \
  --diagnostics
```

建议按以下顺序检查一次运行。

1. 查看批次目录下的 `summary.json`，确认 `status` 为 `PASS`。再对照 `comparison.csv` 中的 `random-rr`、`eecn-joint-lb` 和 `eecn-joint` 三行。
2. 进入某个方案目录，比对 `ncclFlowModel_detailed_flows.csv` 的通信计划与 `fct.txt` 的实际完成记录。区分前台和后台流，再核对 `ncclFlowModel_EndToEnd.csv` 的算子记录。
3. 在联合组用 `src、dst、sport` 选定一个 QP。在 `eecn-ack.csv` 中筛选 `valid_path=1`，按 `time_ns、src、dst、sport、path` 对照 `eecn-joint.csv`。前者的 `valid_path` 表示 ACK 带有效多路径标签，后者的 `valid_paths` 表示满足采样门槛的路径数量。
4. 查看 `eecn-route.csv` 中后续报文的实际路径。`switch_id` 和 `port_id` 仅供离线检查，未输入选路控制器。`decrease_scale` 是一次反馈的建议值，实际降速要看整个 DCQCN 周期。

正文示例取自 `results/joint-diag-v2-fixed-pwz9axx5/eecn-joint/`，保留 QP `(10, 15, 10000)` 截至 `1117122 ns` 的带标签反馈。它与固定热点种子 6 的主实验使用相同拓扑、业务、后台流和网络配置。重新运行时，具体时刻及最先触发的 QP 可能不同。

## 4. 完整复现六组场景

下面的 Bash 代码为新批次创建独立日志目录，保留原实验记录。两类热点由 [run-scenario-a.py](../../run-scenario-a.py) 生成，异速 Ring 和三组对称网络分别由 [run-dcqcn-lb-comparison.py](../../run-dcqcn-lb-comparison.py) 和 [run-a2a-rail-experiment.py](../../run-a2a-rail-experiment.py) 生成。完成后自动调用汇总脚本。

```bash
cd /home/gtx/rdma/ccl-rdma-lab
(
  set -euo pipefail
  unset LD_LIBRARY_PATH SIMAI_EECN_WINDOW_US SIMAI_EECN_TRACE
  mkdir -p logs
  batch_logs=$(mktemp -d logs/paper-XXXXXXXX)
  echo "$batch_logs"
  for seed in 6 7 8 9 10; do
    python3 run-scenario-a.py --ablation --eecn --ewma --joint --seed "$seed" \
      --size-mib 16 --window-us 256 --bg-per-leaf 32 --warmup-us 1000 \
      > "$batch_logs/joint-v2-fixed-$seed.log"
    python3 run-scenario-a.py --ablation --eecn --ewma --joint --seed "$seed" \
      --size-mib 16 --window-us 256 --bg-per-leaf 16 --bg-packets 1000 \
      --warmup-us 300 --second-hot-start-us 650 \
      > "$batch_logs/joint-v2-overlap-$seed.log"
    python3 run-dcqcn-lb-comparison.py --eecn --ewma --joint --hot-path \
      --seed "$seed" > "$batch_logs/joint-v2-ring-$seed.log"
    python3 run-a2a-rail-experiment.py --eecn --ewma --joint \
      --seed "$seed" > "$batch_logs/joint-v2-clean-$seed.log"
    python3 run-a2a-rail-experiment.py --eecn --ewma --joint --uplink-gbps 50 \
      --seed "$seed" > "$batch_logs/joint-v2-broad-$seed.log"
    python3 run-a2a-rail-experiment.py --eecn --ewma --joint --uplink-gbps 50 \
      --hot-uplink --seed "$seed" > "$batch_logs/joint-v2-tight-$seed.log"
  done
  python3 docs/paper/summarize.py --logs "$batch_logs" > "$batch_logs/means.csv"
  echo "$batch_logs/means.csv"
)
```

`--joint` 同时开启仅选路和联合控制两个方案。`--eecn` 为历史命令行选项，添加按样本分批的对照。`--window-us 256` 调整固定窗口方案，联合控制的半衰期、有效期和冷却时间在策略头文件中单独定义。`--hot-uplink` 改写指定速率档位的阈值，因此最后一个场景的全部 50 Gbps 上行都采用低阈值。

## 5. 统计口径和复查要点

| 原始字段或配置 | 解释 |
|---|---|
| `foreground_qp_span_us` | AllToAll 全部前台 QP 的最晚完成与最早启动时刻之差 |
| `alltoall_us`、`allreduce_us` | SimAI 端到端 CSV 对应算子的第 9 列，汇总为 `mean_rank0_us` |
| `cross_p99_fct_us`、`inter_server_p99_fct_us` | 各次运行内的跨机前台 P99，再求均值。AllToAll 入口先保留至 0.1 µs |
| `mean_us`、`sd_us` | 主指标跨 5 个轮询起点的算术平均与样本标准差，标准差分母为 4 |
| `foreground_goodput_gbps` | 全部前台有效载荷字节数 × 8 / 前台完成跨度（ns），含机内传输 |
| `run_cross_tx_bytes`、`run_cross_extra_bytes` | 跨机前台发送载荷与超出完成载荷的字节数。每次额外比例为 `100 × extra / (tx − extra)`，再跨运行取均值 |
| `run_scaled_decreases`、`run_decrease_checks` | 实际减轻降速的周期数、收到拥塞反馈并执行降速检查的周期数。汇总列 `scaled`、`checks` 为计数之和 |
| `SIMAI_RDMA_RR_SEED` | 调整轮询起点。ECMP 不依赖这一轮询起点，各次结果可能相同 |
| `CC_MODE=1`、`L2_ACK_INTERVAL=1`、`L2_BACK_TO_ZERO=0` | 此实验入口要求的 DCQCN 和 ACK 配置，见 [common.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L133) |
| `RATE_DECREASE_INTERVAL=4`、`MIN_RATE=100Mb/s`、`RP_TIMER=900` | 降速检查间隔 4 µs、最低速率 100 Mbps、恢复定时器 900 µs，见 [SimAI.conf](../../inputs/SimAI.conf) |

Ring 每个方案和种子只启动一次模拟器。按 `run_dir` 去重后再加总 `run_*` 字段。配对胜次使用严格小于，若两组结果完全相同则胜次为零，同时降幅为零。复现实验优先比较各组分布、计数和业务完成情况，避免将小于运行波动的差异解释为稳定收益。
