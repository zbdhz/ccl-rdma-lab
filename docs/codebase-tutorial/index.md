# ccl-rdma-lab 源码学习教程

这套教程面向熟悉编程、准备开展集合通信库与 RDMA 网络联合优化的读者。以当前 16 rank、两台服务器的基线为入口，解释训练操作如何成为带依赖的逻辑流、逻辑流如何进入 RDMA，以及网络完成事件如何继续推进训练。各章结合源码、具体字段与事件时序，并配有新人解释和可验证的练习。[实验说明](../../README.md)

本平台用 CPU 上的离散事件仿真刻画通信行为与时间。SimCCL 是集合通信行为模型，训练计算也按输入耗时推进。研究中既要验证通信量和依赖正确，也要说明启动延迟、协议和网络模型的假设。教程把“本机已跑通”“已找到源码路径”“需要新增实现”分别标明；源码结论对应下表的锁定版本，运行记录更新于 2026-12-02。

## 面向联合优化的快速阅读路线

先读 [第 7 章](07_runtime_and_data.md) 掌握对象、数据结构和回调，再读 [第 8 章](08_configuration.md) 判断哪些参数现在能生效。用 [第 9 章](09_experiments.md) 的脚本复现五组对照，最后按 [第 10 章](10_modification_guide.md) 定位研究所需的修改入口。遇到某次流传递不清楚时，回到 [flow 7 → flow 24 的逐函数走读](01a_flow_walkthrough.md)。

| 你需要回答的问题 | 对应章节 |
|---|---|
| 仓库如何拼在一起，运行时是否为多个进程？ | 本页系统地图、第 7 章 |
| 一次仿真怎样启动、推进、结束，模拟时间如何变化？ | 本页仿真流程与执行流、第 1、7 章 |
| 训练负载、拓扑和通信组长什么样？ | 第 2、4、6 章 |
| 接口具体传什么，流 ID、tag、QP 端口怎样关联？ | 第 1a、7 章 |
| channel、协议、CC、窗口和 ECN 能怎样配置？ | 第 8 章 |
| 哪些工作流已有结果，怎样设计联合对照？ | 第 1、6、9 章 |
| 修改算法、注入、多路径、CC 或动态策略该看哪里？ | 第 10 章 |

第一次接触系统可以按下面完整目录顺读。第 1–6 章建立基本概念，第 7–10 章深入内部机制和研究开发。

## 系统地图

```mermaid
flowchart TD
    LAB["ccl-rdma-lab 实验脚本与输入"]
    AICB["AICB 训练负载生成器"]
    SYS["SimAI ASTRA-sim 调度"]
    CCL["SimCCL v2.30 集合通信模型"]
    FRONT["SimAI ns-3 网络前端"]
    NET["ns-3 RDMA 网络后端"]
    LAB -->|"以参数传入负载和网络配置"| FRONT
    AICB -->|"生成工作负载文本"| SYS
    FRONT -->|"创建 Sys 并启动 Workload"| SYS
    SYS -->|"请求算法信息和流模型"| CCL
    CCL -->|"返回每 rank 的流与依赖"| SYS
    SYS -->|"发送请求并注册接收回调"| FRONT
    FRONT -->|"创建 RDMA 应用与 QP"| NET
    NET -->|"发出发送及 QP 完成事件"| FRONT
    FRONT -->|"匹配回调，解除发送和接收等待"| SYS
```

| 图上的交接 | 传递的内容 | 两端源码 |
|---|---|---|
| 实验脚本 → SimAI 前端 | `-w` 负载、`-n` 拓扑、`-c` 配置、`-t` 线程数 | [脚本调用](../../run-smoke.sh#L10) · [入口解析](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L227) |
| AICB → SimAI 调度 | 文本文件中的并行参数和逐行计算、通信描述。运行时用 `-w` 指向生成文件 | [AICB 写文件](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L841) · [SimAI 读文件](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1136) |
| SimAI 前端 → SimAI 调度 | 传入 rank、网络接口、GPU 和 NVSwitch 信息及负载路径，创建 `Sys` 并调用 `workload->fire()` | [前端启动](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L273) · [Workload::fire](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1552) |
| SimAI 调度 ↔ SimCCL | 按通信组、集合操作和字节数请求算法信息与流图。返回的流记录包含通信端点、channel、chunk 和依赖 | [Sys 请求模型](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1171) · [SimCCL 查找或生成流模型](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L287) · [SingleFlow](../../SimAI/SimCCL/src/mock/v2.30/MockNcclChannel.h#L25) |
| SimAI 调度 ↔ SimAI 前端 | 字节数、源或目的 rank、`flowTag` 和回调 | [流发送请求](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L584) · [网络发送和接收接口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L107) |
| SimAI 前端 → ns-3 | 源和目的 IP、端口、载荷字节数、窗口与 RTT，用于安装 `RdmaClient` 并创建队列对（QP） | [SendFlow](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L184) · [RdmaClient::StartApplication](../../SimAI/ns-3-alibabacloud/simulation/src/applications/model/rdma-client.cc#L126) |
| ns-3 → SimAI 前端 | `SendComplete` 与 `QpComplete` 事件，携带 QP 信息 | [驱动触发 trace](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-driver.cc#L80) · [前端绑定回调](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L938) |

## 仿真流程：把系统地图放到时间线上

上面的系统地图说明模块职责，下面沿一次运行说明它们何时协作。AICB 在仿真前生成负载文本；运行时，SimAI 调度、SimCCL mock、网络前端和 ns-3 共同编译在一个 `SimAI_simulator` 进程中，通过函数调用和事件回调交接。各 rank 是这个进程中的模拟对象。[构建集成](../../build.sh#L8) · [对象初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L260)

```mermaid
flowchart TD
    INPUT["① 实验仓库：准备负载、拓扑、网络配置<br/>负载可手写，也可由 AICB 生成"]
    INIT["② 网络前端：读参数、建网络与路由<br/>创建各 rank 的 Sys / Workload"]
    START["③ SimAI：Workload.fire 登记初始事件<br/>ns-3：Simulator.Run 开始推进模拟时间"]
    TRAIN["④ SimAI：执行训练阶段<br/>等待计算事件，再提交集合操作"]
    PLAN["⑤ SimCCL：选择算法和协议<br/>返回带端点、字节数和依赖的流图"]
    FLOW["⑥ SimAI NcclFlowModel：选择可发流<br/>经过处理延迟，登记接收并提交发送"]
    QP["⑦ 网络前端：保存 flowTag 与端口映射<br/>经过启动延迟，建立 RDMA QP"]
    NET["⑧ ns-3：分包、排队、逐跳转发、ACK<br/>ECN / CC / PFC 影响完成时间"]
    SEND["发送完成回调<br/>释放发送槽位"]
    RECV["QP 完成回调<br/>写 FCT，通知接收并释放后继依赖"]
    DONE["⑨ SimAI：本地 phase / stream 完成<br/>DataSet 通知 Layer，继续训练"]
    OUT["⑩ 负载完成：输出端到端统计并退出<br/>脚本验证结果，生成 summary.json"]
    INPUT --> INIT --> START --> TRAIN --> PLAN --> FLOW --> QP --> NET
    NET --> SEND
    NET --> RECV
    SEND -->|"有待发任务"| FLOW
    RECV -->|"有后继流"| FLOW
    SEND -->|"累计发送完成状态"| DONE
    RECV -->|"累计接收完成状态"| DONE
    DONE -->|"还有训练操作"| TRAIN
    DONE -->|"负载结束且已提交通信完成"| OUT
```

图中的两条完成回调是不同事件。发送完成释放发送侧槽位；QP 在最终 ACK 后完成，前端才据此通知接收侧并解除后继依赖。`NcclFlowModel` 要同时满足发送计数和接收计数归零，才能结束当前 phase。各 rank、channel 和 QP 的事件会交错发生，图中画出的是因果关系。[发送回调](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L387) · [QP 完成回调](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339) · [phase 完成判断](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L428)

### 从终端命令到结果目录

| 阶段 | 对应框架组件 | 实际发生的事与交付物 |
|---|---|---|
| 构建，通常只在首次或改代码后执行 | 实验仓库 + 三层 C++ 源码 | `./build.sh` 复制并编译源码，生成 `SimAI/bin/SimAI_simulator` |
| 准备一次实验 | 实验脚本；可选 AICB | 保存 `-w` 负载、`-n` 拓扑、`-c` 网络配置及环境变量；冒烟脚本创建独立运行目录 |
| 初始化，图中②③ | 网络前端 + ns-3 + SimAI | `main1()` 读配置、建网、安装路由及回调；`main()` 创建 Sys，调用 `Workload::fire()`，随后进入 `Simulator::Run()` |
| 运行，图中④至⑨ | SimAI ↔ SimCCL ↔ 前端 ↔ ns-3 | 训练操作按需生成或复用流图，依赖已满足的流进入网络；完成事件再推动后继流和训练阶段 |
| 输出与验证，图中⑩ | SimAI / ns-3 + 实验脚本 | 流图首次生成时写 detailed CSV，QP 完成时写 FCT，负载报告时写 EndToEnd CSV；冒烟脚本随后验证并更新 `results/latest` |

[运行脚本](../../run-smoke.sh) · [网络初始化 main1](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L414) · [启动事件循环](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L322) · [结果验证](../../verify-results.py)

**新人解释**　开始运行时准备的是训练任务清单和物理网络。执行到一次集合通信，SimCCL 才给出该操作的传输计划；网络跑完一部分后，回调决定下一部分何时能开始。因此网络变慢会沿依赖向上传递，最终体现在训练等待时间里。

## 执行流：拿一次 1 MiB AllReduce 对照框架

下面把流程图中的④至⑨展开。场景是冒烟负载第一条记录 `allreduce_1MiB`：16 个 GPU rank 组成 TP 组，每个 rank 有 1 MiB 输入，前向计算时间为 1,000 tick。当前一个 tick 对应 1 ns。[负载输入](../../inputs/allreduce.txt#L3) · [时间接口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L92)

| 执行顺序 | 调用或事件经过哪些模块 | 这一步传递或改变什么 |
|---|---|---|
| 1. 计算等待结束 | `Workload::call()` → `Layer::issue_forward_pass_comm()` | 到达前向通信阶段，操作为 AllReduce，字节数为 1,048,576；当前阶段需等待通信完成 |
| 2. 建立本地集合任务 | `Sys::generate_collective()` → `generate_collective_phase()` | 建立 DataSet、stream 和 phase，并按通信组请求 SimCCL 模型 |
| 3. 得到通信计划 | `MockNcclGroup::get_algo_proto_info()` / `getFlowModels()` → `NcclFlowModel` | 选择 Ring / LL，生成 8 个 channel；全组共有 3,840 条逻辑流，每条载荷 8,192 B，并带 parent / child 依赖 |
| 4. 提交一条可发流 | `NcclFlowModel::ready()` → `Sys` 网络接口 → `ASTRASimNetwork::sim_send()` → `SendFlow()` | 传递端点、字节数、tag、flowTag 和回调；例如 flow 7 从 rank 7 发往 rank 8 |
| 5. 在模拟网络中传输 | `RdmaClient` → `RdmaHw` → `QbbNetDevice` / 交换机 → ACK | 为该流建立 QP、分包和转发；跨机示例路径为 rank 7 → Leaf 25 → Spine 26 → Leaf 18 → rank 8 |
| 6. 回到集合依赖图 | `qp_finish()` → 接收匹配 → `Sys::handleEvent()` → `NcclFlowModel::run(PacketReceived)` | 通过端口找回 flowTag；flow 7 完成后，rank 8 上 flow 24 的入度从 1 变为 0，启动后继发送流程 |
| 7. 完成整个本地操作 | `NcclFlowModel::exit()` → stream 完成 → `DataSet::notify_stream_finished()` → `Layer` | 汇总本地收发及 stream 完成状态，记录通信时间、解除前向等待，再推进下一条训练记录 |

[训练阶段提交](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L793) · [建立集合任务](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1453) · [请求流模型](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1171) · [发送请求](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L518) · [接收事件与依赖释放](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L150) · [DataSet 完成通知](../../SimAI/astra-sim-alibabacloud/astra-sim/system/DataSet.cc#L25)

第 4–6 步会在多个 rank 和 channel 上反复发生，直到所有相关流完成。第二次 4 MiB AllReduce 沿同一流程执行，但单流载荷变为 32 KiB。两次操作合计 7,680 条 QP 完成记录；端到端 CSV 中两次通信耗时约为 255.894 µs 和 275.912 µs。详细变量值可沿[flow 7 → flow 24 的走读](01a_flow_walkthrough.md)核对。

## 模拟时间如何推进

运行中的计算、发送启动、链路传输、ACK 和控制定时器，都通过事件安排到模拟时间线上。SimAI 的 `Sys::try_register_event()` 先保存本 rank 的事件，再经网络接口 `sim_schedule()` 调用 ns-3 的 `Simulator::Schedule()`。网络自身的收发事件也由 ns-3 调度，因此上层训练与下层网络共享时间基准。[SimAI 登记事件](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1980) · [映射为 ns-3 事件](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L97)

对本教程使用的单线程运行，可以用下面的概念流程理解。它省略了调度器实现细节：

```text
登记初始事件
循环处理待发生事件：
    取出下一个到期事件，把模拟时钟推进到它的时间
    执行该事件对应的函数，更新对象状态
    函数可能立即调用其他模块，也可能登记未来事件
    继续处理，直到负载完成路径结束本次仿真
```

例如“计算 1 µs”会安排一个 1 µs 后的计算完成事件。多条链路可以在相互重叠的模拟时间区间传输数据，即使宿主机只用一个线程处理它们的事件。宿主机实际运行几秒与模型里的通信耗时是不同的量；`-t 1` 设置执行线程数，`timeout 180` 限制宿主机运行时长。当前基线由负载完成路径调用 `sim_finish()` 退出，`SIMULATOR_STOP_TIME` 的接线限制见[第 8 章](08_configuration.md#84-输出和观察功能)。[退出入口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L74)

把 flow 7 的实测数据放到时间线上：它在 10,310 ns 创建 QP，FCT 为 6,652 ns，因而在 16,962 ns 完成。该回调使 flow 24 进入后继发送流程；处理和启动延迟之后，后继 QP 才开始。这几个时间点都属于同一次仿真的时钟。[实测走读](01a_flow_walkthrough.md#5-对照实际-fct)

**新人解释**　可以把事件队列看作一张不断更新的日程表。完成一次发包，会登记对端收到包的时刻；收到 ACK，又会登记下一步通信。网络拥塞使日程里的后续时间推迟，上层计算也就更晚拿到所等的数据。当前系统已经具备这条时间反馈链；依据队列遥测主动更换集合算法的策略接口，需要按[第 10 章](10_modification_guide.md#105-优先补齐的观察接口与动态策略接口)另行扩展。

## 源码目录与构建

| 路径（从实验根目录起） | 职责 | 2026-12-18 交接版本 |
|---|---|---|
| `.` | 构建、实验输入、运行、验证 | [研究交接与版本定位](../paper/handoff-2026-12-18.md) |
| `SimAI/astra-sim-alibabacloud/astra-sim/` | SimAI 仓库里的调度、集合通信执行和网络适配源码 | SimAI `b5cdff0` |
| `SimAI/SimCCL/src/mock/v2.30/` | NCCL 行为模型和逻辑流生成 | SimCCL `fd7cd57` |
| `SimAI/ns-3-alibabacloud/simulation/` | 离散事件内核、链路、交换机与 RDMA | ns-3 `0c5e494` |
| `SimAI/aicb/` | 可选的 Python 工作负载生成器，已在本机部署 | AICB `23eec3c` |

`build.sh` 将 ns-3 复制到 `SimAI/astra-sim-alibabacloud/extern/network_backend/ns3-interface/`，把 SimAI 网络前端放进该副本的 `simulation/scratch/`，把 ASTRA-sim 和 SimCCL mock 放进 `simulation/src/applications/`。它构建 `AstraSimNetwork` 目标，`SimAI/bin/SimAI_simulator` 是指向构建产物的软链接。阅读和修改从表中的原始源码路径进入。[构建脚本](../../build.sh) · [版本锁](../../versions.json) · [SimAI 子模块配置](../../SimAI/.gitmodules) · [子模块开发指南](../submodule-development.md)

## 阅读顺序

1. [跑一次冒烟测试，沿 1 MiB AllReduce 跨仓库](01_smoke.md)
   - [源码走读 跟踪一条跨服务器流和它的后继](01a_flow_walkthrough.md)
2. [读懂负载文本、训练阶段和 SimAI 调度](02_workload.md)
3. [看 SimCCL 如何把集合通信拆成依赖流](03_simccl.md)
4. [沿拓扑跟踪 ns-3 的发包、拥塞控制和完成回调](04_rdma.md)
5. [读结果并核对通信量、时间和完成度](05_results.md)
6. [用 AICB 生成训练负载，再运行联合仿真](06_aicb.md)
7. [运行时对象、数据交接与反馈时序](07_runtime_and_data.md)
8. [配置入口、生效条件和当前功能边界](08_configuration.md)
9. [已跑通工作流、五组对照与联合优化实验设计](09_experiments.md)
10. [源码修改地图、观测接口与研究推进路线](10_modification_guide.md)

配套示例：[运行五组协议与网络对照](examples/run-joint-comparison.py)。它为每组保存输入、有效集合参数、版本和结果，使用本机已构建的仿真器。

## 新人解释

一个 **rank** 是一个参与通信的逻辑进程，这个实验里可把它对应到一个模拟 GPU。**集合通信**是整个通信组一起执行的操作。比如 AllReduce 求出跨 rank 的归约结果，再让组里的每个 rank 都得到完整结果。SimAI 按工作负载决定什么时候发起这个操作，SimCCL 决定每一步谁向谁发多少字节，ns-3 根据链路速率、队列和反馈推进模拟时间。读代码时可以依次问这三个问题。

在 [第一章](01_smoke.md) 中，从终端命令出发，选定一次 AllReduce，再用结果文件检查这三层有没有接上。
