# 第 8 章 配置入口、生效条件和当前功能边界

配置实验先确定修改的是负载、集合通信模型还是网络。下面按本仓库锁定的提交梳理入口。表中“已运行”表示有本机端到端结果，“源码路径”表示已找到实现，实际场景仍需要专门验证。所有文件路径都从实验根目录计算。

## 8.1 五种配置入口

| 入口 | 修改位置 | 能影响什么 | 运行时如何读取 |
|---|---|---|---|
| 仿真命令 | `SimAI_simulator -t -w -n -c` | 线程数、工作负载、物理拓扑、网络参数 | `user_param_prase()` |
| 训练与集合操作 | `-w` 指向的文本或 AICB 参数 | 并行组、计算耗时、操作顺序、通信大小 | `Workload::initialize_workload()` |
| 物理网络 | `-n` 指向的拓扑文件 | rank、服务器、交换机、链路速率、时延和误码 | `SetupNetwork()` |
| RDMA 和交换机参数 | `-c` 指向的配置文件 | CC、ECN、缓冲、窗口、ACK、输出路径 | `ReadConf()` → ns-3 属性 |
| 集合模型和启动延迟 | 进程环境变量 | NVLS / PAT / PXN 条件、协议、发送延迟、详细流导出 | SimCCL 与 `SendFlow()` 内部读取 |

[命令解析](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L227) · [负载入口](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1136) · [网络配置入口](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L460)

**新人解释**　改消息大小会改变要运多少数据，改 Ring 或 channel 会改变谁先发给谁，改链路和 CC 会改变网络如何完成这些发送。用两个不同层面的参数做组合实验，才能检查它们是否相互影响。

## 8.2 集合通信操作与算法

| 功能 | 当前入口与条件 | 本机验证情况 |
|---|---|---|
| AllReduce | 负载 `ALLREDUCE`，A100/A800 的 TP 默认 Ring | 1 MiB、4 MiB 冒烟及 AICB 已运行 |
| AllGather | 负载 `ALLGATHER`，当前 2×8 TP 走 Ring | AICB 的 368 KiB 已运行 |
| ReduceScatter | 负载 `REDUCESCATTER`，阶段决定默认通信组 | 有源码路径。AICB 样例的 DP=1 导致该项跳过 |
| AllToAll | 负载 `ALLTOALL`，mock 对每个异 rank 对生成直接流 | 有源码路径，后端 CSV 的 `algorithm=RING` 标签不足以说明实际流图是环 |
| EP / DP_EP 操作 | 操作名的 `_EP`、`_DP_EP` 后缀和对应组参数 | 有解析与组路径，当前稠密 TP 样例未覆盖 |
| Tree AllReduce | `genAllReduceTreeFlowModels()` 和 Sys Tree 分支 | 选择器当前未选择 Tree。注释提到的 `SIMAI_FORCE_ALGO` 缺少环境变量读取实现 |
| NVLS AllReduce | TP、H100/H800/H20 分支、至少 8 rank、启用 NVLS、达到大小门槛 | 生成器当前在 `gp_info.nNodes == 1` 时生成流，多机 NVLS 需要补齐或验证实现 |
| PAT | AllGather/ReduceScatter、组跨多节点且 `nRanks == nNodes` | 有源码路径。当前 TP=16、节点数 2 不满足条件 |
| Broadcast | SimCCL 有生成函数 | 当前 Workload 文本操作解析没有 Broadcast 分支，直接填写名称不会接通整条路径 |
| 复合 `ALLREDUCEALLTOALL` | 解析器里有相关分支 | 前面 `ALLREDUCE` 前缀判断会先匹配，需要修正解析并补验证后使用 |

[负载操作分派](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1316) · [流图操作分派](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L346) · [AllToAll 生成](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L475) · [算法选择](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2281) · [NVLS 生成条件](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1119)

物理拓扑的 GPU 名称当前解析 `A100`、`A800`、`H100`、`H800`，其他值落到 `NONE`。虽然公共枚举和 SimCCL 选择器包含 `H20`，当前 ns-3 入口还需要补上字符串映射。改 GPU 类型会影响模型选择，而已有链路速率仍由拓扑逐行提供。[GPU 类型解析](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L701)

### 环境变量

| 名称 | 当前含义与缺省行为 | 使用时要核对的结果 |
|---|---|---|
| `AS_NVLS_ENABLE` | 值为 `1` 才启用 NVLS 候选，缺省关闭 | `algorithm`、`conn_type` 和实际端点 |
| `AS_NVLS_MIN_BYTES` | 缺省 2,097,152 B，H 系列 TP 的 NVLS 大小门槛 | 同时满足组规模、设备与单节点生成条件 |
| `AS_NVLS_CHUNK_COUNT` | 缺省 4，小于 1 回退为 4 | NVLS 分片数、载荷和依赖 |
| `AS_PXN_ENABLE` | AllReduce/ReduceScatter 路径用字符串比较判断 `1` | 代理端点和流图。AllGather 处使用指针与字符串常量比较，需要修正后再依赖该开关 |
| `SIMAI_PAT_ENABLE` | `0` 关闭、`1` 在拓扑合格时强制、`2` 自动，缺省 2 | `algorithm=6`，并核对组拓扑 |
| `SIMAI_PAT_MIN_BYTES` / `MAX_BYTES` | 缺省 524,288 / 1,048,576 B，自动模式范围两端均包含 | 边界消息尺寸的算法选择 |
| `SIMAI_FORCE_PROTO` | `LL`、`LL128`、`Simple`。PAT 始终使用 Simple | CSV 的 `protocol`。无效字符串回到自动规则 |
| `SIMAI_PROTO_AWARE` | 缺省启用。未强制协议且算法非 PAT 时，`0` 将协议设为 UNDEF。兼容 `AS_PROTO_AWARE` | Ring 自动选择 ≤4 MiB 为 LL，≤16 MiB 为 LL128，更大为 Simple |
| `AS_SEND_LAT` | 覆盖整条流的发送启动延迟，单位 ns | `SendFlow()` 的启动时刻。冒烟脚本会清除它 |
| `SIMAI_DUMP_DETAILED_FLOWS` | 缺省启用，`0` 关闭。兼容 `AS_DUMP_DETAILED_FLOWS` | 详细流 CSV 是否生成 |
| `AS_LOG_LEVEL` | 0/1/2/3 对应 DEBUG/INFO/WARNING/ERROR，缺省 INFO | 同时核对日志路径可写 |
| `AS_LOG_NAME` | 在尚未设置日志名时作为后备值 | 当前主入口先调用 `set_log_name("SimAI.log")`，路径固定到 `/etc/astra-sim/` |

[模型变量](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L2281) · [PXN 的 AllGather 判断](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1701) · [NVLS 分片](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L1127) · [流导出开关](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L328) · [启动延迟](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L129) · [日志类](../../SimAI/SimCCL/src/mock/v2.30/MockNcclLog.h#L30)

多处变量在首次调用的 `static` 初始化中读取，算法和流图又有缓存，因此每个参数组合使用一个新仿真进程。协议在此版本通过 `ncclFlowTag` 进入前端启动延迟表。它对应的 GPU kernel、协议编码和实际内存读写仍是模型抽象，调协议的实验结论应说明这一建模范围。[协议字段赋值](../../SimAI/astra-sim-alibabacloud/astra-sim/system/collective/NcclFlowModel.cc#L590) · [延迟表消费](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/entry.h#L154)

### channel 与上层调度

当前 Ring channel 由 `gen_local_ring()` 旋转本地 rank 顺序生成，再由 `generateringchannels()` 拼接跨节点环。标准 TP 组每节点 8 rank，因而生成 8 条 channel。若研究 channel 数或跨 rail 排布，需要修改这两个函数和调用处使用的 channel 数。`ncclInfo.nChannels` 当前初始化为 0，实际 Ring 执行器接收的是 `get_rings().size()`。[本地环与跨节点环](../../SimAI/SimCCL/src/mock/v2.30/MockNcclGroup.cc#L168) · [执行器 channel 数](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1193)

`Sys::parse_var()` 支持 `preferred-dataset-splits`、`active-chunks-per-dimension`、FIFO/LIFO、维度调度和共享总线等配置语法。当前入口向 `Sys` 传空系统配置路径，构造函数直接设置默认值，并未调用 `initialize_sys()` 读取系统文件。把这些键写入 `SimAI.conf` 不会配置上层调度。接通时应增加清晰的入口参数，调用系统配置解析，再验证它与 NcclFlowModel 的分片和 tag 规则兼容。[Sys 默认值](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L149) · [系统配置语法](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L708) · [前端构造参数](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L295)

## 8.3 网络、RDMA 和交换机参数

配置里的速率字符串由 ns-3 `DataRate` 解析。`KMIN_MAP` / `KMAX_MAP` / `PMAX_MAP` 的第一个数是后面键值对数量，速率键是 bit/s。100 Gbps 的键是 `100000000000`。ECN 的 K 值在 `ConfigEcn()` 中乘 1,000 变为字节，`BUFFER_SIZE` 乘 `1024×1024` 变为字节，二者采用不同的换算。[属性传入](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L895) · [ECN 门槛换算](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-mmu.cc#L111)

| 参数组 | 当前值或例子 | 作用位置与约束 |
|---|---|---|
| 拓扑逐行速率、时延 | 100 Gbps / 500 ns，机内 2400 Gbps / 25 ns | 真正设置 `QbbNetDevice` / `QbbChannel`。配置文件的 `DATA_RATE`、`LINK_DELAY` 虽被读取，该路径使用拓扑行里的局部变量 |
| `PACKET_PAYLOAD_SIZE` | 9000 B | `RdmaHw::GetNxtPacket()` 的载荷上限。网卡发送回调还含固定 9000 条件，改 MTU 需要一起审查 |
| `ERROR_RATE_PER_LINK`、拓扑误码列 | 0 | 按包丢失。拓扑值大于 0 时覆盖该链路，否则使用全局值 |
| `ENABLE_QCN` | 1 | 设置网卡 QcnEnabled 和普通交换机 EcnEnabled |
| `KMIN_MAP` / `KMAX_MAP` / `PMAX_MAP` | 100G 对应 400 / 1600 / 0.2 | 普通交换机出口队列 ECN。每种普通交换机端口速率都要有映射 |
| `BUFFER_SIZE` | 32 MiB | 交换机 MMU 缓冲总量 |
| `USE_DYNAMIC_PFC_THRESHOLD` | 1 | 写入网卡 `m_dynamicth`，当前 MMU 动态门槛由 `GetPfcThreshold()` 自行计算，该成员未用于切换门槛分支 |
| `PAUSE_TIME` | 缺省 5 µs | PFC 暂停帧携带的暂停时长 |
| `HAS_WIN` | 1 | QP 使用窗口，设为 0 时传入零窗口值，QP 将其视为不受窗口限制 |
| `GLOBAL_T` | 文件为 0，实际被设成 1 | `ReadConf()` 读取后执行 `global_t = 1`。因此当前传入全局 `maxBdp` / `maxRtt` |
| `VAR_WIN` | 1 | QP 有效窗口随当前速率与最大速率的比值变化 |
| `RATE_BOUND` | 1 | `PktSent()` 按 QP 当前速率更新下一次可发时间 |
| `ACK_HIGH_PRIO` | 0 | 端点 RDMA egress ACK 队列使用优先级 3，改为 1 则使用 0。普通交换机的 `AckHighPrio` 属性需另查接线，前端未同步设置它 |
| `L2_ACK_INTERVAL` | 1 | 按接收序号字节进度触发 ACK，当前相当于每个数据包都会达到门槛 |
| `L2_CHUNK_SIZE` / `L2_BACK_TO_ZERO` | 4000 B / 0 | ACK 的分块边界及丢包后按块回退；与 SimCCL chunk 是不同层的量 |
| `NIC_TOTAL_PAUSE_TIME` | 可解析 | 写入 RdmaHw 属性，当前成员缺少实际使用路径 |
| `LINK_DOWN` | `0 0 0` | 非零时刻安排在 `2秒 + 指定微秒` 后，普通短负载通常先结束 |

[网络配置解析](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L460) · [拓扑逐行安装](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L767) · [窗口](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-queue-pair.cc#L162) · [发送节拍](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L728) · [PFC](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/switch-mmu.cc#L76) · [ACK 序号判断](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L585) · [链路中断时刻](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L1029)

**新人解释**　窗口限制“已经发出而尚未确认的字节数”，速率限制“下一个包最早什么时候发”。两者都可能让网卡等待。PFC 还会暂停指定优先级。如果只看集合通信完成时间，很难辨别在等哪一种约束，需要同时看发送速率、窗口、暂停和队列。

### 拥塞控制模式

| `CC_MODE` | 后端分支 | 主要相关配置 | 当前验证 |
|---:|---|---|---|
| 1 | Mellanox 风格 DCQCN | 下表的 alpha、降速与恢复参数 | 冒烟、AICB、协议组合均已运行 |
| 3 | HPCC | `U_TARGET`、`MI_THRESH`、`FAST_REACT`、`MULTI_RATE`、`SAMPLE_FEEDBACK`、`INT_MULTI` | 有源码路径 |
| 7 | TIMELY | RTT 时间戳；具体阈值和增减参数定义在 RdmaHw 属性里 | 有源码路径，前端配置未暴露全部属性 |
| 8 | DCTCP | `DCTCP_RATE_AI` 及 ECN | 同一 AllReduce 负载已运行 |
| 10 | HPCC-PINT | `PINT_LOG_BASE`、`PINT_PROB` 及 HPCC 相关配置 | 有源码路径 |

[模式对应的遥测格式](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L676) · [ACK 模式分派](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L514) · [属性默认值](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L22)

| DCQCN 参数 | 基线值 | 含义 |
|---|---:|---|
| `ALPHA_RESUME_INTERVAL` | 1 µs | 更新拥塞 alpha 的定时器周期 |
| `EWMA_GAIN` | 0.00390625 | alpha 的指数加权增益 |
| `RATE_DECREASE_INTERVAL` | 4 µs | 检查降速的定时周期 |
| `CLAMP_TARGET_RATE` | 0 | 是否在拥塞反馈时限制目标速率 |
| `RP_TIMER` | 900 µs | 速率恢复定时器周期 |
| `FAST_RECOVERY_TIMES` | 1 | 快速恢复阶段次数 |
| `RATE_AI` / `RATE_HAI` | 50 / 100 Mb/s | 加性增长及更积极增长的步长 |
| `MIN_RATE` | 100 Mb/s | 降速后的最小速率 |
| `DCTCP_RATE_AI` | 1000 Mb/s | DCTCP 分支的加性增长步长 |

[DCQCN 定时与恢复](../../SimAI/ns-3-alibabacloud/simulation/src/point-to-point/model/rdma-hw.cc#L800)

## 8.4 输出和观察功能

| 配置 | 当前行为 |
|---|---|
| `FLOW_FILE` / `TRACE_FILE` | 前端打开文件并读取条数。实验用零条静态流，发送由集合通信运行时创建 |
| `FCT_OUTPUT_FILE` / `PFC_OUTPUT_FILE` | QP 完成行与 PFC trace 的写出文件 |
| `TRACE_OUTPUT_FILE` / `ENABLE_TRACE` | packet trace 路径与开关，选中的节点还由 `TRACE_FILE` 指定 |
| `QLEN_MON_FILE`、`BW_MON_FILE`、`RATE_MON_FILE`、`CNP_MON_FILE` | 有路径解析和 monitor 实现，但当前入口没有调用 `schedule_monitor()` |
| `MON_START`、`MON_END` | monitor 起始单位为 µs，`MON_END` 只被读入，循环函数未按它停止 |
| `QP_MON_INTERVAL`、`QLEN_MON_INTERVAL`、`BW_MON_INTERVAL` | 监控重新调度使用 µs，接通监控后需要结合短流持续时间选采样周期 |
| `SIMULATOR_STOP_TIME` | 只被读入；当前入口在 `Run()` 之后调用固定 `Stop()`，需要修正调度位置才能作为模拟时间上限 |

[监控定义](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L171) · [输出配置](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L552) · [事件循环](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L322)

`ReadConf()` 按空白分词读取，缺少对未知键的报错分支。要增加参数，需同时完成读取、赋值、实际消费和观察结果四步。修改一个当前不生效的键也可能正常退出，因此验收要看运行中选到的协议、窗口或控制分支。[ReadConf 实现](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/common.h#L460)

下一章用已接通的参数做可复现对照，保存每组输入和运行证据。[第 9 章](09_experiments.md)
