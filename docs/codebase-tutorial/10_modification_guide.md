# 第 10 章 面向联合优化的源码修改地图

本章按照研究目标定位模块。每个入口同时说明它负责的状态、应保持的数据契约，以及怎样证明修改生效。以下扩展方案属于后续开发建议；当前已实现和已运行的能力以[第 8 章](08_configuration.md)与[第 9 章](09_experiments.md)为准。

## 10.1 从研究问题找到代码

| 研究目标 | 首先打开的模块 / 函数 | 修改影响的对象 | 最小验收证据 |
|---|---|---|---|
| 算法与协议选择 | `MockNcclGroup::get_algo_proto_info()`、`getFlowModels()` | `ncclInfo`、流图和选择缓存 | 选中值、流图、完成状态与总字节 |
| Ring 排布、channel 数、跨 rail 通信 | `gen_local_ring()`、`generateringchannels()` | channel 上的 rank 顺序和流端点 | 每条 channel 的环及每条物理上联的负载 |
| 分片、消息聚合、依赖图 | 各 `gen*FlowModels()`、`SingleFlow` | `flow_size`、chunk、parent/child | 字节守恒、依赖有效、尾块正确、所有完成事件到达 |
| 流注入、优先级、发送并发 | `NcclFlowModel::run()` / `insert_packets()` / `ready()` | 依赖入度、逻辑发送槽位、待发队列 | 就绪与提交时刻、槽位占用、无漏发和重复通知 |
| 计算与通信重叠 | `Workload`、`Layer`、`Sys` stream 调度 | 阶段阻塞状态、DataSet、stream 队列 | 上下游依赖不变，训练时间和暴露通信时间变化 |
| 一条逻辑流映射多个 QP | `SendFlow()`、`send_finish()`、`qp_finish()` | 分片 QP、端口、聚合完成计数 | 总字节正确，每条逻辑流只通知一次接收和一次发送完成 |
| RDMA CC、窗口与调速 | `RdmaHw::ReceiveAck()`、各 CC 方法、`RdmaQueuePair` | ACK、alpha、rate、窗口、下一次发包时刻 | 反馈发生、速率更新、FCT 和集合时间可解释 |
| 网卡调度和队列优先级 | `RdmaEgressQueue::GetNextQindex()`、`QbbNetDevice` | ACK 队列、QP 轮询、暂停、窗口与速率资格 | 各类等待时间、公平性、没有永久饥饿 |
| 路由、多路径与交换机调度 | `CalculateRoute()`、`SwitchNode::GetOutDev()`、`SwitchMmu` | 下一跳、哈希、端口队列、ECN/PFC | 路径分布、包序、ACK/NACK、热点与吞吐 |
| 网络感知集合策略 | 遥测入口 + 上层决策接口 + SimCCL 缓存 | 观测快照、策略版本、下一次集合计划 | 决策只用当时已知信息，关闭策略可恢复基线 |

源码入口：

- [MockNcclGroup.cc](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc) 与 [SingleFlow](../../SimAI/SimCCL/src/mock/v2.30/MockNcclChannel.h#L25)。
- [NcclFlowModel.cc](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc)、[Workload.cc](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc)、[Layer.cc](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc)、[Sys.cc](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc)。
- [网络桥接 entry.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h)、[建网 common.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h)。
- [rdma-hw.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc)、[rdma-queue-pair.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-queue-pair.cc)、[qbb-net-device.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc)、[switch-node.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-node.cc)、[switch-mmu.cc](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-mmu.cc)。

**新人解释**　想改“谁和谁通信”先看 SimCCL；想改“已经允许的流什么时候提交”先看 NcclFlowModel；想改“网卡现在该发哪个包”先看 RDMA/Qbb。一次研究可能涉及两层，但先明确每一层的责任，能减少把同一项延迟或限速计算两遍的风险。

## 10.2 修改流图：从算法选择到 channel 和依赖

选择器先确定算法、协议，再生成对应流图。新增 Tree 选择、可配置 channel 或拓扑感知 Ring 时，可以按以下顺序阅读和修改：

1. `get_algo_proto_info()`：给新策略定义明确的输入、适用条件和回退行为。当前并没有可用的 `SIMAI_FORCE_ALGO` 环境入口。
2. `getFlowModels()`：让算法选择进入正确的生成函数，并将影响结果的参数纳入缓存。动态策略至少需要考虑通信组、拓扑或策略版本。
3. `gen_local_ring()` / `generateringchannels()` 或新生成器：产生端点顺序、channel、chunk 和有向依赖。
4. `Sys::generate_collective_phase()`：核对实际 channel 数和算法、协议是否传给执行器。只修改 `ncclInfo.nChannels` 不能改变当前使用的环数量。
5. `NcclFlowModel`：检查本 rank 收发视图、初始接收登记、依赖解除及结束计数是否适用于新图。

[选择器](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2281) · [生成和缓存](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L287) · [环构造](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L168) · [交给执行器](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1171)

把一条流看作 `F=(channel, flow_id, src, dst, bytes, parents, children)`。生成后先验证 parent 和 child 引用存在、没有依赖环、端点属于预期通信组、依赖解除发生在后继拥有者处。当前入度表以 flow ID 为键，生成器要维持其所需的唯一性；不能随意让不同 channel 复用同一 ID。还需维护 `prev` 接收端点列表，因为接收登记使用该字段。[入度表](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L127) · [接收处理](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L150)

基线 P=16、C=8 的 Ring AllReduce 每条流为 `M/(P×C)`，全图有 `C×P×2(P−1)=3840` 条流。增加 channel 时，流数、单流大小、并发和启动次数都会变化。把 M 改成不能被 P×C 整除的值时，要设计余数分配并检查总字节；当前整数除法与前端把零字节改为 1 的处理会影响极小分片。图结构能顺利结束仍不足以证明通信量正确。[Ring 分片](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1330) · [零字节处理](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L180)

**建议练习**　先只改变环上的 rank 顺序，保持 rank 数、channel 数、操作和消息大小不变。验证流量仍守恒，随后画出跨机边及对应 Leaf/Spine 路径。确认拓扑负载发生预期变化后，再尝试改变 channel 或分片。

## 10.3 修改调度：依赖允许、发送槽位和网络可发是三个条件

当前执行链中有三套不同的限制：

| 层次 | 维护的状态 | 何时继续 |
|---|---|---|
| 集合依赖 | `indegree_mapping[flow_id]` | 收到所有前置流的完成通知后入度为 0 |
| 逻辑发送槽位 | `peer_qps[(channel,src,dst)]`、`peer_wating_tasks` | 前一发送的 `PacketSentFinshed` 释放槽位 |
| RDMA 网卡 | QP 剩余字节、窗口、`m_nextAvail`、PFC 状态 | 有字节、未暂停、窗口可用且达到下一次可发时间 |

[入度释放](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L214) · [发送槽位释放](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L276) · [网卡资格检查](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L95)

当前 `run(PacketReceived)` 扣接收计数并释放后继依赖；`run(PacketSentFinshed)` 扣发送计数并处理等待的任务。`insert_packets()` 经过 PacketBundle / MemBus 事件才进入 `ready()`。新的调度器可以在依赖已满足的流中排序，但要保留这些状态转换，每条流只进入一次发送和一次完成路径。

若要加“关键路径优先”，需要先定义优先级如何计算，再决定它只影响逻辑待发队列，还是要传递到网络优先级。当前 `SendFlow()` 把 RDMA 优先级固定为 `pg=3`。在 `SingleFlow` 中新增 priority 字段后，还需让执行器、`ncclFlowTag`、前端、QP、ACK/PFC 语义和日志都识别它。[固定优先级](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L127)

重叠多个集合调用还会影响 tag 和匹配表。当前 tag 由 layer、channel、chunk 组合得到，缺少独立的调用实例 ID。引入并发前，先让发送表、接收表和 QP 映射能区分同一层的两次调用；否则表项覆盖可能表现为超时或错误解除依赖。[匹配表与生命周期](07_runtime_and_data.md#74-流如何跨过网络后端再找到原来的调用者)

**新人解释**　一条流可能已经拿到输入数据，但前一条发送还占着槽位；它也可能已提交给网卡，却因窗口或 PFC 暂停而不能发。记录“已就绪、已提交、已建 QP、已完成”四个时刻，可以逐段找出等待发生在哪一层。

## 10.4 修改 RDMA：反馈、速率、窗口和路径

先顺读 `RdmaHw::AddQueuePair()` → `GetNxtPacket()` → `ReceiveUdp()` → `ReceiveAck()` → `QpComplete()`，确认数据包和 ACK 的生命周期。新 CC 分支通常需要初始化每 QP 状态、解析反馈、更新控制状态、安排后续事件，并在 QP 完成时取消定时器。

DCQCN 路径中，首个 CNP 设置 alpha 并启动更新、降速定时器；`CheckRateDecreaseMlx()` 使用 alpha 降速，`RateIncEventTimerMlx()` 推进恢复阶段。其他模式在 `ReceiveAck()` 分派到 HPCC、TIMELY、DCTCP 或 PINT 处理。代码既有直接赋值 `m_rate` 的分支，也有调用 `ChangeRate()` 的分支。设计新控制器时，应审查速率更新是否同时正确影响 `m_nextAvail` 和网卡唤醒，不能只确认速率字段改变。[QP 创建](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L272) · [ACK 分派](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L514) · [下一次发包时刻](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L728) · [DCQCN](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L814)

窗口和速率可能同时限制发送。窗口根据未确认字节判断，`VAR_WIN` 让窗口按当前速率缩放；PFC 则作用于端口优先级。对照实验应至少记录“反馈次数、rate、窗口或在途量、暂停时间”，才能解释控制器到底受哪一项约束。[窗口](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-queue-pair.cc#L155) · [网卡可发条件](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L116)

研究多路径时，当前端点与交换机根据目的地址查候选出口，再按 QP 或包头字段选择。相同五元组倾向固定出口。增加多 QP 可能改变哈希分布，但 `_QPS_PER_CONNECTION_` 同时改变拆分和聚合完成逻辑，需要处理不足一个 QP 的剩余字节和端口空间。若改成逐包路径选择，还要验证乱序对 `ReceiverCheckSeq()`、NACK 和回退重传的影响。[端点选网卡](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L243) · [交换机选出口](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-node.cc#L63) · [序号检查](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L585) · [QP 拆分](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L107)

修改 MTU 或分片时要专门覆盖“单包、多包、恰好为 MTU 整数倍、极小尾包”四类输入。当前 `QbbNetDevice` 用固定包总长条件安排发送回调，而上层完成计数依赖该回调。网络包到达并不自动保证上层 stream 能退出。[发送回调条件](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/qbb-net-device.cc#L612)

## 10.5 优先补齐的观察接口与动态策略接口

### 第一阶段：让每段时间可以关联

建议先增加运行实例 trace。下面是建议字段，当前 CSV 尚未包含这些完整信息：

```text
time_ns,event,collective_instance_id,layer,phase,group_id,
channel,flow_id,src,dst,sport,dport,bytes,algorithm,protocol
```

在 `Sys::generate_collective()` 分配调用实例，在流生成或执行时记录继承关系，在 `SendFlow()` 写入 flow→QP 的端口映射，在 `send_finish()` / `qp_finish()` 记录完成，在 `DataSet` 完成时记集合结束。加入实例 ID 后，同一张缓存流图可以被执行多次，同时保留每次运行的独立轨迹。若每次实例内仍有多个 stream/phase，再补 stream/phase 标识。[集合创建](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1453) · [端口映射](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L115) · [DataSet 完成](../../SimAI/astra-sim-alibabacloud/astra-sim/system/DataSet.cc#L25)

队列、带宽、QP 速率 monitor 需要在网络对象就绪后、`Simulator::Run()` 前安排首个事件，并让循环按明确的结束时刻停止。采样周期应短于希望观察的变化尺度。本例单条 QP 常只有数微秒，配置中的 QP 采样间隔是 100 µs，单靠周期快照会漏掉短流；完成事件、ECN 标记或调速事件 trace 通常也需要保留。[现有 monitor](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L171) · [事件循环入口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L322)

### 第二阶段：先在集合调用边界决策

较容易验证的第一版网络感知策略，是在下一次集合调用开始前读取过去的遥测摘要，然后选择该调用的算法、channel 或注入策略。建议新增以下职责清晰的接口：

```text
NetworkObservation
  观测时刻、观测窗口、可见链路/端点、负载、排队、ECN/PFC 摘要
       ↓
CollectivePolicy::select(group, op, bytes, topology, observation)
       ↓
Decision
  算法、协议、channel 计划、注入限制、策略版本
       ↓
带策略版本的流图缓存 → NcclFlowModel 执行 → 新的观测
```

这些名称是设计建议。当前 `AstraNetworkAPI` 主要提供发送、接收和时间接口，没有这样一套通用遥测与策略 API。第一版可以由网络适配层提供只读快照，明确快照时间与反馈延迟；选择结果进入 SimCCL 前，需要处理选择缓存和流图缓存的一致性。[现有网络 API](../../SimAI/astra-sim-alibabacloud/astra-sim/system/AstraNetworkAPI.hh#L123) · [缓存范围](07_runtime_and_data.md#76-联合优化时必须区分的反馈层次)

研究算法使用的观测必须对应实际可取得的信息。仿真器能访问全局队列，但如果目标系统只允许端点 ACK 反馈，就应限制策略的可见范围。先完成调用间决策，再考虑调用中调整；后者需要定义如何处理已提交 QP、未发分片、旧依赖和旧 tag，复杂度明显增加。

**新人解释**　第一版相当于上一次通信结束后，依据刚才的网络状况为下一次排计划。这样不需要在一条流传到一半时更换它的身份和依赖，容易验证每次决策的原因。

## 10.6 编辑、重建和验收的闭环

修改原始仓库中的源码，执行根目录 `build.sh` 将改动复制到集成构建目录。直接修改 `extern/network_backend/ns3-interface/` 下的复制文件会在下次构建时被源目录覆盖。定位崩溃时，调试器可能显示复制后的路径，可以按下面关系回到原文件。

| 调试器或构建中的路径后缀 | 应修改的原始位置 |
|---|---|
| `simulation/scratch/AstraSimNetwork.cc` 和前端头文件 | `SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/` |
| `simulation/src/applications/astra-sim/` | `SimAI/astra-sim-alibabacloud/astra-sim/` |
| `simulation/src/applications/SimCCL/mock/` | `SimAI/SimCCL/src/mock/v2.30/` |
| `simulation/src/point-to-point/model/` | `SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/` |

[构建复制](../../build.sh#L8) · [子模块开发与提交指针](../submodule-development.md)

完成一次功能修改后，按影响范围选择验收：先做能触发新行为的最小输入，再跑标准冒烟确认跨仓库交接仍然完整。涉及操作或组语义时增加 AICB/相应组的案例，涉及网络控制时增加有拥塞反馈的案例。无需要求所有改动都维持原来的绝对时间，但每个时间变化应能对应到明确机制。

| 症状 | 优先查哪里 | 需要拿到的证据 |
|---|---|---|
| 正常退出但改参数无效果 | 读取、赋值、实际消费；环境覆盖；缓存 | 有效参数和选中的算法/协议/CC 分支 |
| FCT 行数少于实际提交 QP | 路由、窗口、ACK/NACK、PFC、发送与完成计数 | 最后未完成 QP 的序号、状态和 trace |
| QP 已完成但 stream 不结束 | `free_packets`、`_stream_count`、tag 匹配、后继入度 | 未清零项及其对应 flow ID |
| 生成流图为空 | 算法条件、组规模、维度禁用、NVLS 单节点分支 | 组成员、算法和生成器返回值 |
| 耗时相差 1000 倍 | tick/ns/µs 换算、启动表、统计列 | 接口单位与实际事件时间 |
| 小消息或新 MTU 卡住 | 零字节分片、尾包、固定发送回调条件 | 生成载荷、分包长度、回调次数 |
| 改了源码却像没变化 | 原文件和构建副本、软链、构建日志 | 实际二进制路径、哈希和有效参数 |

## 10.7 推荐的研究推进顺序

1. 用第 9 章的对照脚本建立可复现基线，能解释 LL/LL128 和 50G 的变化。
2. 补充调用实例、flow→QP 和就绪/提交/完成 trace，让关键路径可观察。
3. 接通有界监控，构造可证实的共享瓶颈，确认 CC 确实收到反馈并调速。
4. 在固定网络上改变集合调度，再在固定流图上改变网络控制，分别建立因果解释。
5. 做二维组合，最后引入调用边界上的网络感知策略。

每一步都保留源码提交、输入和结果。这样后续即使优化改变了算法、流数或并发，也能回答“改变发生在哪个模块、影响了哪些数据、通过什么事件传到最终耗时”。

[上一章 · 工作流与实验](09_experiments.md) · [返回系统地图与目录](index.md)
