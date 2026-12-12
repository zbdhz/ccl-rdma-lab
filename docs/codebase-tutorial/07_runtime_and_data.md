# 第 7 章 运行时对象、数据交接与反馈时序

本章把一次集合通信拆成可以在代码里逐项核对的对象和事件。读完后应能回答四个问题。一次调用是谁发起的，跨模块传了什么，哪一个事件解除等待，以及网络拥塞怎样改变下一步通信的开始时间。

## 7.1 一个进程如何容纳多层仿真

AICB 是仿真开始前运行的 Python 程序，它通过负载文本交付模型的计算与通信描述。启动 `SimAI_simulator` 后，ASTRA-sim 调度、SimCCL mock 和 ns-3 网络模型共同参与同一个 C++ 进程的执行。它们使用函数调用、内存中的对象和回调协作。`-t` 设置 ns-3 MTP 的线程数，当前工作流统一使用 1。每个模拟 rank 在进程里有自己的 `Sys` 和网络接口对象。[AICB 导出](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L841) · [编译集成](../../build.sh#L8) · [入口创建对象](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L260)

```text
运行前
  AICB Python ── 工作负载文本 ──┐
  拓扑文本 / 网络配置 ───────────┤
                              ▼
同一个 SimAI_simulator 进程
  Sys[rank] → Workload → Layer → DataSet → StreamBaseline → CollectivePhase
                              集合通信调用                    │
                                                            ▼
  MockNcclGroup ← MockNcclComm ← Sys       → NcclFlowModel[rank]
  组、算法、流图     rank 在组内的视角          依赖、发送槽位、接收计数
                                                            │
                              AstraNetworkAPI → ASTRASimNetwork
                                                            │
                                       RdmaClient → RdmaDriver → RdmaHw
                                                            │
                                QP → QbbNetDevice → 链路和交换机
                                                            │
                                   发送 / ACK 完成 → 上层事件回调
```

`Sys` 是每个 rank 的调度上下文，保存事件队列、通信组视图、待运行 stream 和网络接口。`GlobalGroup` 按当前并行参数建通信组，`MockNcclComm` 让一个 rank 能以 TP、DP 或 EP 身份向它查询。`DataSet` 聚合一次本地集合通信的 stream 完成状态。这里的 stream 是 ASTRA-sim 调度对象，channel 是 SimCCL 流模型的逻辑通道，二者有不同的计数和生命周期。[Sys 初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L119) · [通信组初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1387) · [DataSet](../../SimAI/astra-sim-alibabacloud/astra-sim/system/DataSet.cc#L12)

当前入口还给两个 NVSwitch 创建 `Sys` 和前端对象，因此能看到 18 个调度对象；训练参与者仍是 16 个 GPU rank。常规 Leaf/Spine 只有网络对象。不要用 `Sys` 对象总数推算训练并行度。[对象创建循环](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L273)

**新人解释**　可以先在调试器里盯住一个 rank。它的 `Workload` 决定下一条训练操作，它的 `NcclFlowModel` 决定当前哪条流可发送，它的网卡模型决定此刻能发哪个包。其他 rank 也有同样的对象，ns-3 的模拟时钟把这些对象的行为排到同一条时间线上。

## 7.2 一次完整操作的提交与完成

1. `Workload::call()` 根据当前阶段进入相应调度策略。计算等待通过定时事件结束，随后调用 `Layer::issue_forward_pass_comm()` 等入口。
2. `Layer` 选操作和参与维度，调用 `Sys::generate_collective()`。`DataSet` 记录这次操作，`StreamBaseline` 保存要执行的 `CollectivePhase`。当前 `preferred_dataset_splits=1`，每个活跃维度的处理还受拓扑和策略影响。
3. `Sys::generate_collective_phase()` 请求 `ncclInfo` 和流图，创建 `NcclFlowModel`。这里完成了算法选择和通信计划的生成。
4. stream 启动后，`NcclFlowModel::run(StreamInit)` 选择没有前置依赖的流，登记接收并启动发送流程。后继流要等接收事件解除依赖。
5. 各 channel 的发送计数和接收计数都清零后，`NcclFlowModel::exit()` 让 `Sys` 推进到下一 phase。整个 stream 结束时，`DataSet::notify_stream_finished()` 累计完成数。
6. `DataSet` 的完成通知回到 `Layer::call()`，记录通信耗时、解除阶段等待，`Workload` 才能继续需要这些数据的计算或通信。

[Workload 调度](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L793) · [生成集合通信](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1453) · [流阶段构造](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1171) · [阶段完成判定](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L428) · [stream 收尾](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1749) · [Layer 回调](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L92)

**新人解释**　“集合通信完成”包含多个局部完成事件。某个包发出、某条 QP 完成、某条流解除依赖、某个 channel 发完，都可能发生在不同时间。上层计算等待的是它所属的整个操作完成，因此修改某一层的完成判定会改变整轮训练的时间。

## 7.3 跨模块数据契约

| 交接 | 数据形式 | 关键字段与含义 | 接收位置 |
|---|---|---|---|
| AICB → Workload | 文本，第一行策略和并行参数，第二行记录数，后续每行 12 个字段 | 名称、依赖字段、三个阶段各自的计算 tick / 操作 / 字节、末列更新延迟 | `Workload::initialize_workload()` |
| Sys → SimCCL | 同进程函数参数 | `GroupType`、rank、`ComType`、`data_size`、layer、执行阶段 | `MockNcclGroup::getFlowModels()` |
| SimCCL → Sys | `shared_ptr<void>`，使用方转回 `FlowModels` | 一个 `(channel_id, flow_id) → SingleFlow` 映射的 rank 视图 | `Sys::generate_collective_phase()` |
| NcclFlowModel → 网络前端 | `sim_request` 加函数指针和 `void*` 回调参数 | `reqCount`、目的 rank、tag、`ncclFlowTag` | `ASTRASimNetwork::sim_send()` / `sim_recv()` |
| 前端 → RdmaClient | helper 参数和 ns-3 属性 | IP、端口、优先级 3、载荷字节数、窗口字节数、RTT | `RdmaClient::StartApplication()` |
| RdmaHw → 网络设备 | `ns3::Packet` | 载荷长度、序号、UDP/IP/PPP 头及按 CC 模式使用的遥测头 | `QbbNetDevice`、`QbbChannel`、`SwitchNode` |
| RdmaHw → 前端 | driver trace，参数为 `Ptr<RdmaQueuePair>` | QP 源和目的地址、端口、总字节、起始时刻 | `send_finish()`、`qp_finish()` |

[负载解析](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1283) · [流模型接口](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L287) · [FlowModels 类型](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.h) · [网络 API](../../SimAI/astra-sim-alibabacloud/astra-sim/system/AstraNetworkAPI.hh#L29) · [QP 建立](../../SimAI/ns-3-alibabacloud/simulation/src/applications/model/rdma-client.cc#L126) · [组包](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L687)

`NcclFlowModel` 调用网络接口时传入 `Sys::dummy_data`，按 `UINT8` 与 `reqCount` 描述通信字节。模型计算的归约、训练计算和 GPU 处理以事件与耗时表示。修改通信算法时，需要验证字节守恒、参与 rank 和因果依赖；数值归约结果需要另行设计有实际数据的验证环境。[ready() 请求构造](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L568)

### SingleFlow 的三种关系

`src`、`dest` 表示这一条发送的端点。`prev` 是当前 rank 在接收登记中关注的上游 rank 列表，类型为 `vector<int>`。`parent_flow_id` / `child_flow_id` 表示有向依赖图中的前置和后继流。修改 Ring 顺序或增加代理节点时，需要同时保证端点、接收登记和依赖图的一致性。[字段定义](../../SimAI/SimCCL/src/mock/v2.30/MockNcclChannel.h#L25) · [接收登记使用 prev](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L532)

`NcclFlowModel` 把流图复制进本 rank 的 `_flow_models`。发送计数 `_stream_count[channel]` 统计待完成发送，`free_packets[(channel, peer)]` 统计待完成接收，`indegree_mapping[flow_id]` 统计本 rank 待发送流尚未满足的依赖。`pQps->peer_qps` 和 `peer_wating_tasks` 管理逻辑发送槽位及排队任务。它们与 ns-3 中保存序号、ACK 和速率的 `RdmaQueuePair` 分处两层。[流执行器构造](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L38) · [入度初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L127) · [逻辑槽位](../../SimAI/SimCCL/src/mock/v2.30/MockNcclQps.h)

### 数据大小的语义要沿代码核对

本例 Ring AllReduce 对输入 `M` 生成 `M / ranks / channels` 大小的每条流，总载荷为 `2 × (ranks−1) × M`。当前 mock 的 Ring AllGather 和 ReduceScatter 也用 `M / ranks / channels` 拆流，总载荷为 `(ranks−1) × M`。AllToAll 给每个异端点对 `M / ranks` 字节。这里记录的是当前实现的公式。将 NCCL 实卡 API 的 `count` 接到这些入口时，要先明确传来的是本地输入尺寸、总输出尺寸还是聚合后的尺寸，特别要核对 AllGather 的接口换算。[AllReduce](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1330) · [AllGather](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1670) · [ReduceScatter](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L610) · [AllToAll](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L475)

**新人解释**　先写出“这一列的 1 MiB 是谁拥有的多少数据”，再算通信量。几种集合操作的输入输出大小关系不同，字段名字相同仍需要看具体公式。小尺寸或非整除尺寸还需要检查整数除法是否丢掉了余数。

### 容易混淆的字段与单位

| 名称 | 在本模型中的具体含义 | 不应混用的量 |
|---|---|---|
| `data_size` | 当前生成器收到的集合操作字节数，语义按操作核对 | 单条流、单个包的大小 |
| `flow_size` / `reqCount` | 当前逻辑发送的载荷字节，后者按 UINT8 计数 | `PACKET_PAYLOAD_SIZE` 的分包上限 |
| `chunk_id` / `chunk_count` | 当前 Ring 生成器按环步骤推进编号，基线为 0–29 / 30 | 原始张量的元素下标、RDMA 的 L2 chunk |
| channel | 集合流图中的逻辑通道，基线 8 条 | 物理 rail、交换机队列、ns-3 `QbbChannel` 链路对象 |
| `MyPacket` | SimAI 保存整条逻辑流及其调度信息的对象 | 网络后端按 MTU 生成的 `ns3::Packet` |
| ASTRA tick / 网络时间 | 当前前端一个 tick 对应 1 ns，FCT 为 ns | EndToEnd CSV 的 µs、宿主机墙钟秒数 |
| 速率与存储量 | 链路速率为 bit/s；流、窗口和缓冲最终按 B 计 | `100Gbps` 与 `100GB/s` |

[Ring 步骤编号](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1330) · [MyPacket 构建](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L450) · [网络组包](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L687) · [时间接口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L92)

## 7.4 流如何跨过网络后端，再找到原来的调用者

`ncclFlowTag` 携带 channel、chunk、flow ID、发送方、接收方、载荷大小、后继列表、算法和协议。它由 `ready()` 填好，网络前端将它保存在宿主机内存中的映射表里。ns-3 包内保存的是网络头和序号。QP 完成时，前端通过地址及端口找回对应的 `flowTag`。[元数据定义](../../SimAI/astra-sim-alibabacloud/astra-sim/system/AstraNetworkAPI.hh#L29) · [保存 flowTag](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L115)

| 匹配键 | 保存位置 | 用途与删除时机 |
|---|---|---|
| `(tag, src, dst)` | `sentHash` | 发送回调的函数和参数，通知发送完成时清理 |
| `(tag, src, dst)` | `expeRecvHash` | 尚未满足的接收请求，按到达字节扣减或满足后删除 |
| `(tag, src, dst)` | `recvHash` | 先到达的字节，后续登记接收时消费 |
| `(receiver, sender, tag)` | `receiver_pending_queue` | 接收登记较晚时保留的 flowTag |
| `(sport, src, dst)` | `sender_src_port_map` | 把 QP 关联回逻辑流，`qp_finish()` 取出后删除 |

[发送和接收登记](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L107) · [数据到达匹配](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L206) · [发送回调清理](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L279) · [QP 关联清理](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L339)

当前发送 tag 公式为 `layer_num × chunk_count × m_channels + channel_id × chunk_count + chunk_id`。flow 7 对应 tag 0，flow 24 对应 tag 1。接收登记在部分非 Ring 分支还有 `+1` 偏移，需要与生成器一起检查。增加同层并发调用、多次迭代重叠或动态 channel 数时，需要审核 tag 的唯一性范围，并在必要时加入调用实例 ID。仅凭 flow ID 无法从 FCT 恢复每次调用，因为 FCT 当前只导出网络端点和时间。[发送 tag](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L578) · [接收 tag](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L548) · [具体走读](01a_flow_walkthrough.md)

## 7.5 两类完成事件形成的时序

```mermaid
sequenceDiagram
    participant S as 发送 rank 的 NcclFlowModel
    participant F as SimAI 网络前端
    participant N as ns-3 QP 和链路
    participant R as 接收 rank 的 NcclFlowModel
    S->>F: sim_send 字节数及 flowTag
    F->>N: 启动延迟后创建 QP
    N-->>F: SendComplete
    F-->>S: PacketSentFinshed
    Note over S: 扣发送计数并推进槽位队列
    N-->>F: 最终 ACK 触发 QpComplete
    Note over F: 写 FCT 并恢复 flowTag
    F-->>R: PacketReceived
    Note over R: 扣接收计数和后继入度
    R->>F: 后继流就绪后提交新发送
```

依赖释放后还有 `PacketBundle` / `MemBus` 的处理与调度事件，然后才进入 `ready()`。当前共享总线模型关闭，常用路径采用固定 10 tick 或 `communication_delay` 延迟。`Sys::try_register_event()` 把事件按绝对 tick 放入本 rank 队列，并通过 `sim_schedule()` 在 ns-3 安排唤醒。由此，计算等待、内存处理延迟、发送启动延迟和网络传输都处在同一个模拟时钟上。[PacketBundle](../../SimAI/astra-sim-alibabacloud/astra-sim/system/PacketBundle.cc) · [MemBus 的事件](../../SimAI/astra-sim-alibabacloud/astra-sim/system/MemBus.cc#L38) · [注册事件](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1980) · [映射为 ns-3 纳秒事件](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L97)

**新人解释**　拥塞会推迟某个 QP 的完成，这条流的后继就更晚解除依赖，下游 rank 因而更晚开始发送，最终影响集合通信和训练迭代。这种时间反馈已存在。若想让集合通信库主动读取网络队列并改算法，还需要实现传递队列信息、决策时机和策略更新的接口。

## 7.6 联合优化时必须区分的反馈层次

| 反馈 | 当前机制 | 对应研究切入点 |
|---|---|---|
| ECN / ACK → QP 速率 | `ReceiveAck()`、相应 CC 算法和 `ChangeRate()` 调整该 QP | RDMA 拥塞控制、速率与窗口协同 |
| 网络完成 → 后继流时机 | `qp_finish()` → `PacketReceived` → 减入度 | 通信调度、分片粒度、重叠 |
| 网络遥测 → 集合算法选择 | 当前 `get_algo_proto_info()` 的输入主要为组、操作、大小、GPU 类型及环境变量 | 增加遥测摘要、决策周期和可重现的策略接口 |

`getFlowModels()` 以组类型、组 ID、layer、阶段、操作、大小为缓存键。`get_algo_proto_info()` 的缓存键使用组类型、操作、大小，覆盖的上下文更少。新增拓扑相关或动态策略时，要同时修改缓存键或失效机制。多次执行可能复用一张流图，详细 CSV 在首次生成时导出一次；要测量每次调用的进度，需要增加运行实例维度的 trace。[流图缓存](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L287) · [算法缓存](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2281)

继续阅读配置章节，判断哪些行为现在能直接改参数，哪些需要修改上述接口。[第 8 章](08_configuration.md)
