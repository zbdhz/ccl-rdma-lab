# 第 9 章 从已跑通工作流到联合优化实验

本章提供三条可复现工作流，并用实际结果说明怎样解释参数变化。命令从 `ccl-rdma-lab` 根目录执行。下面的数字来自本机锁定版本在 2026-12-02 的运行；它们用来检验模型行为，尚未经过实机性能校准。

## 9.1 三条工作流各自验证什么

| 工作流 | 输入 | 观察结果 | 主要用途 |
|---|---|---|---|
| 标准冒烟 | 手写的两次 AllReduce，16 rank，2×8 拓扑 | 两次通信耗时、7,680 条完成记录、157,286,400 B | 检查构建、跨仓库接口和完成回调 |
| AICB 训练 | 单层 Megatron，TP=16、DP=1、PP=1 | 13 条训练记录、16 次实际集合通信、59,520 条完成记录 | 检查训练阶段、通信组及操作生成 |
| 联合参数对照 | 相同 AllReduce 负载，协议×CC，加链路变化 | 每组配置副本、协议选择、完成度和时间比较 | 学会控制变量、辨别各层影响 |

### 工作流一：重建和标准冒烟

已有可执行文件时直接运行冒烟。改过 C++ 原始源码后，先重建，具体目录关系见[第 10 章](10_modification_guide.md)。本机 Boost 头文件在项目旁的 `.deps` 中；新主机已安装系统 `libboost-dev` 时可以直接运行 `BUILD_JOBS=12 ./build.sh`。

```bash
mkdir -p logs
CPLUS_INCLUDE_PATH=/home/gtx/rdma/.deps/boost/usr/include \
  BUILD_JOBS=12 ./build.sh > logs/build.log 2>&1

env -u SIMAI_FORCE_PROTO -u AS_PROTO_AWARE \
  SIMAI_PROTO_AWARE=1 AS_PXN_ENABLE=0 SIMAI_PAT_ENABLE=0 ./run-smoke.sh
cat results/latest/summary.json
```

`run-smoke.sh` 自己设置 `AS_NVLS_ENABLE=0`，清除 `AS_SEND_LAT`，并启用详细流导出。上面的外层命令进一步固定协议自动选择及其他集合开关，减少当前终端环境对基线的影响。基线 1 MiB 和 4 MiB 均选择 Ring / LL，通信耗时分别约 255.894 µs 和 275.912 µs。[脚本](../../run-smoke.sh) · [验证逻辑](../../verify-results.py)

`-t 1` 表示一个仿真执行线程。脚本中的 `timeout 180` 才是宿主机上的 180 秒运行限制。当前网络配置的 `SIMULATOR_STOP_TIME` 尚未接通，见[配置边界](08_configuration.md#84-输出和观察功能)。

### 工作流二：AICB 生成到训练完成

按[第 6 章的完整命令](06_aicb.md#练习--从模型参数跑到完成记录)运行。核心交接只有一个文件：先用 Python 生成 `results/workload/*.txt`，再把该路径传给仿真器的 `-w`。保存生成参数、生成文件和 `generate.log`，这样后续改变 TP 或模型大小时能追溯字节数来源。

本例实际执行 1 次 AllGather 和 15 次 AllReduce。文件中虽然声明了权重梯度 ReduceScatter，DP=1 使该维度被跳过。检查负载时应同时记录“文件声明的操作”和“实际创建的集合调用”。仅数文本行数会漏掉一行有多个阶段通信、某个维度又被禁用的情况。

当前 `Sys::mock_nccl_grobal_group_init()`（函数名中的 `grobal` 为源码原拼写）和 `mock_nccl_comms_init()` 使用 `PP_size=1` 建组。AICB 接受某种并行参数，并不保证该参数在这条网络入口中具备完整执行语义。拓展 PP、EP、DP 或跨多个训练任务时，先核对组成员和通信维度，再扩大模型。[通信组构建](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1387) · [负载维度映射](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1074)

### 工作流三：运行五组联合参数对照

本教程附带一个只依赖 Python 3 标准库的脚本，它使用已构建的仿真器：

```bash
python3 docs/codebase-tutorial/examples/run-joint-comparison.py
```

脚本创建独立的 `results/joint-tutorial-*` 目录，依次运行 LL/DCQCN、LL128/DCQCN、LL/DCTCP、LL128/DCTCP 和 LL/DCQCN/50G。每次启动新进程并显式设置集合控制变量；拓扑、工作负载、配置和命令都保存在相应目录。每组调用现有验证器检查流量与完成情况，并核对详细流 CSV 中实际选择的协议。[可执行示例源码](examples/run-joint-comparison.py)

```text
results/joint-tutorial-<随机后缀>/
  manifest.json                  # 仓库提交、工作区状态、二进制 SHA256
  comparison.csv                 # 五组指标汇总
  ll-dcqcn/
    allreduce.txt topology.txt SimAI.conf
    invocation.json              # 命令与集合控制环境变量
    run.log verify.log summary.json
    ncclFlowModel_EndToEnd.csv
    ncclFlowModel_detailed_flows.csv
    fct.txt pfc.txt
  ll128-dcqcn/ ...
  ll-dctcp/ ...
  ll128-dctcp/ ...
  ll-dcqcn-50g/ ...
```

这个脚本用于固定的 16 rank、两次 Ring AllReduce。根目录验证器也专门检查该负载中的两个消息尺寸、rank 集合和字节数。改变操作、rank 数或算法后，需要依据新的流图更新验证依据。脚本另外修正了根验证器固定写为 100 的 `nic_gbps` 元数据，让 50G 结果的摘要与实际输入一致。

## 9.2 本机实测结果与解释

以下结果保存在本机 `results/joint-tutorial-4iivsrpr/`。每组均完成 7,680 条 QP，总载荷为 157,286,400 B，其中 960 条逻辑流跨服务器。P99 取两次操作的全部已完成 QP 的第 `ceil(0.99×N)` 个排序值，机内与跨机流混合统计。

| 协议 | CC_MODE | 跨机链路 | 1 MiB AllReduce / µs | 4 MiB AllReduce / µs | QP FCT P99 / ns | PFC 事件数 |
|---|---:|---:|---:|---:|---:|---:|
| LL | 1 DCQCN | 100G | 255.894 | 275.912 | 12,499 | 0 |
| LL128 | 1 DCQCN | 100G | 516.894 | 533.545 | 10,719 | 0 |
| LL | 8 DCTCP | 100G | 255.894 | 275.912 | 12,499 | 0 |
| LL128 | 8 DCTCP | 100G | 516.894 | 533.545 | 10,719 | 0 |
| LL | 1 DCQCN | 50G | 271.127 | 406.776 | 58,182 | 0 |

**结论一：模型中的协议启动开销足以影响总时间。** 当前 Ring / LL 的发送启动表为机内 7.2 µs、跨机 9.3 µs；Ring / LL128 为机内 15.9 µs、跨机 18.0 µs。每一步的依赖和注入时机因此变化。表里 LL128 的集合时间更长，而混合 QP P99 反而更短；这说明只看 QP FCT 会漏掉创建 QP 之前的等待。启动变慢也会改变并发与排队，具体队列贡献需要补充遥测才能确认。[启动表](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L129) · [FCT 起止](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339)

**结论二：这个负载不能据此排出 CC 算法优劣。** 两种模式的结果相同，且 PFC trace 为零。PFC 为零只说明没有记录到暂停事件；它不能证明 ECN 从未标记。当前 CNP、QP 速率和队列 monitor 尚未调度，无法从这张表单独判断 CC 调速是否发生过。研究 DCQCN 与 DCTCP 的差别，需要构造有共享瓶颈的负载并观察实际反馈。[monitor 接线现状](08_configuration.md#84-输出和观察功能)

**结论三：降到 50G 后，大消息更受影响。** 本组将拓扑里的所有 100G 链路改为 50G，包括 GPU 到 Leaf 和 Leaf 到 Spine，保留机内 2400G 链路。配置文件按端口速率选择 ECN 阈值，50G 自动用 200/800 KB，100G 用 400/1600 KB；路由得到的 BDP 也随速率变化。因此它检验的是当前配置规则下的网络速率变化。若要隔离纯序列化速率的影响，需进一步固定 ECN 和窗口策略并记录实际使用值。[当前速率映射](../../inputs/SimAI.conf) · [阈值安装](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L850)

**新人解释**　LL128 的例子可以想成每一步开工前等待更久，真正进网后却可能排队更少。整个任务的耗时包含两部分。联合优化要解释“哪部分减少、哪部分增加”，才能判断变化是否符合预期。

## 9.3 应该测什么，以及现在能测到什么

| 指标 | 当前来源 | 解释与限制 |
|---|---|---|
| 集合通信耗时 | EndToEnd CSV 中对应层、阶段的通信列 | 端到端主要指标，包含启动、依赖和网络等待 |
| 训练时间与暴露通信时间 | EndToEnd CSV 的累计阶段时间、日志 | 需要考虑计算重叠，同步通信耗时之和不直接等于迭代总耗时 |
| 字节数、channel、依赖 | detailed_flows CSV | 描述生成的模型；缓存复用时不代表每次运行实例 |
| QP FCT 分布 | `fct.txt` 的第 7 列 | 纳秒，从 QP 创建到最终 ACK；应分机内/跨机、消息尺寸、阶段分析 |
| PFC 事件 | `pfc.txt` | 每行包含时间、节点、节点类型、接口、事件类型；总暂停时长需要按链路/优先级语义配对或增补 trace |
| 排队、吞吐、QP 速率与 CNP | 已有 monitor 函数 | 当前未接通，先实现有界调度，再核对采样点和单位 |
| 每次调用的关键路径 | 需要新增运行实例与 flow/QP 联合 trace | 利用依赖图与实际就绪、提交、完成时刻恢复 |

[EndToEnd 列解释](05_results.md) · [PFC 写入字段](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L153) · [监控实现](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L171)

若定义 AllReduce 的“算法带宽”，请写清采用 `M/T`；若采用 Ring 的“总线带宽”归一化，可写为 `M/T × 2(P−1)/P`，其中 P 是组内 rank 数。这是报告指标的约定，不能用它直接替代某条 Leaf 上联的利用率。后者需要统计该接口的实际发送字节与测量窗口。

## 9.4 扩展成有意义的联合实验

先固定拓扑和负载，用单层参数对照确认变化生效。再做二维组合，例如“channel 数 × CC”或“发送粒度 × ECN 阈值”。设四个实验总时间分别为 `T(A0,N0)`、`T(A1,N0)`、`T(A0,N1)`、`T(A1,N1)`，观察：

```text
Δ = [T(A1,N1) − T(A0,N1)] − [T(A1,N0) − T(A0,N0)]
```

它衡量集合策略从 A0 改为 A1 的效果是否依赖网络策略。绝对时间越小越好；Δ 的符号和量级应结合基线解释。上述 LL/LL128×CC 的四组结果给出 Δ=0，说明这个场景尚未展现两因素交互。

研究拥塞时，可逐步增加同时注入到共同出口的流、调换跨 rail 的 Ring 顺序，或增加跨节点并行通信。先用流图和路由证明目标瓶颈确实被共享，再采集 ECN、速率、队列和 PFC。仅增加消息尺寸也可能受限于现有启动开销或窗口，未必形成想要的竞争。多任务并发还会触及 tag 唯一性和调度实现，见[第 10 章](10_modification_guide.md)。

每个实验保存输入、有效参数、提交、工作区修改和二进制哈希。若启用随机丢包、概率标记或随机路由，补充显式的 seed/run 管理并使用多个独立种子；当前示例脚本没有增加新的随机种子入口。确定性小冒烟主要用于回归，扩大负载后再做统计性能结论。

## 9.5 练习：把一次变化解释完整

运行五组对照，回答以下问题：

1. LL128 组的 `protocol` 是否为 1？五组 `algorithm` 是否均为 1？
2. 五组的消息尺寸、流数和总字节是否相同？50G 组哪些链路行发生变化？
3. 为什么 LL128 的 QP P99 更小，集合时间仍更大？哪个时间段没有进入 FCT？
4. `pfc.txt` 为空时，还缺少什么证据才能声称网络没有 ECN 反馈？

前三题可从输入副本、详细流和汇总直接核对。第四题需要真正接通 ECN/CNP 或调速事件记录。下一章把这些观察需求对应到可修改的函数与验收条件。

[上一章 · 配置与边界](08_configuration.md) · [下一章 · 修改模块与研究路线](10_modification_guide.md)
