# 第 2 章 负载解析与 SimAI 调度

从冒烟负载的第一条记录开始，跟踪 `allreduce_1MiB` 怎样成为一项可调度的集合通信。[第 1 章](01_smoke.md) · [冒烟负载](../../inputs/allreduce.txt)

## 负载文件怎样映射到对象

入口 `main()` 先初始化 ns-3 网络，再给 GPU 和 NVSwitch 节点分别创建 `ASTRASimNetwork` 和 `Sys`。每个 `Sys` 构造自己的 `Workload`，读取同一个 `-w` 文件。之后入口逐个调用 `Workload::fire()`，最后启动 ns-3 事件循环。[AstraSimNetwork.cc 的 main](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/AstraSimNetwork.cc#L260) · [Sys.cc 的 Workload 构造](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L285)

首行的第一个词选择调度策略。冒烟负载和 AICB 训练样例都用 `HYBRID_TRANSFORMER_FWD_IN_BCKWD`。其余字段包括张量并行组大小 `model_parallel_NPU_group`、专家并行度 `ep`、流水线并行度 `pp`、虚拟流水线度 `vpp`、梯度累积次数 `ga`、rank 总数 `all_gpus` 和重计算相关字段。第二行给出记录条数。后续每条是一个 `Layer` 对象，可以表示模型子层、梯度归一化或辅助操作。[Workload.cc 的首行解析](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1136) · [记录解析和 Layer 构造](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1273)

```text
名称 依赖字段  前向计算 前向操作 前向字节  输入梯度计算 输入梯度操作 输入梯度字节  权重梯度计算 权重梯度操作 权重梯度字节  更新延迟
allreduce_1MiB -1 1000 ALLREDUCE 1048576 1 NONE 0 1 NONE 0 1
```

计算耗时和最后的更新延迟按模拟 tick 读取。当前配置一个 tick 对应 1 ns。此行在前向阶段等待 1,000 tick 的模拟计算时间，再发起每 rank 1,048,576 B 的 AllReduce。输入梯度和权重梯度的通信操作均为 `NONE`。最后一列在解析器里叫 `wg_update_time`，构造函数将它也赋给 `fwd_update_time` 和 `input_grad_update_time`。[Common.hh 的时间基准](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Common.hh#L17) · [Layer.cc 的延迟初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L70)

## 并行组如何决定哪些通信会执行

| 并行方式 | 代表什么 | 当前样例 |
| --- | --- | --- |
| TP，张量并行 | 多个 rank 协作处理同一层的张量分片 | TP=16，覆盖两台服务器 |
| DP，数据并行 | 模型副本处理不同数据，再同步梯度 | DP=1，没有跨副本梯度通信 |
| PP，流水线并行 | 不同 stage 分担模型的不同层 | PP=1，只有一个 stage |
| EP，专家并行 | 不同 rank 放置不同的 MoE 专家 | EP=1，样例为稠密模型 |

解析器将前向和输入梯度中无后缀的 `ALLREDUCE`、`ALLGATHER`、`REDUCESCATTER` 映射到 TP，将权重梯度中的同名操作映射到 DP。调度器会根据策略给三种阶段分别设置参与维度。当前代码的 Mock NCCL 通信组初始化将 `PP_size` 设为 1，并据此计算 DP 组大小。本次 16 个 rank 全在同一个 TP 组中，权重梯度的 DP 维度没有启用。阅读其他 PP 配置时，应继续核对对应前端和通信组的实现。[Workload.cc 的参与维度](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1116) · [通信标签解析](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L1320) · [Sys.cc 的通信组初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1387)

AICB 的小型 Megatron 样例有 1 层 Transformer，隐藏维度 256，序列长度 32，全局 batch 和 micro-batch 都为 1。生成器使用固定计算时长，写出 13 条记录。首条 `grad_norm` 的前向栏声明 368 KiB AllGather，权重梯度栏声明 736 KiB ReduceScatter。运行时只有 AllGather 生成流，ReduceScatter 在 `Layer::issue_weight_grad_comm()` 的维度检查处跳过。最终详细流表包含 1 次 AllGather 和 15 次 AllReduce。[AICB 生成入口](../../SimAI/aicb/workload_generator/SimAI_training_workload_generator.py#L937) · [权重梯度维度检查](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L1544)

## 状态机如何提交和等待集合通信

`Workload::fire()` 进入 `Workload::call()`，由策略分派到 `iterate_hybrid_parallel_Transformer_fwd_in_bckwd()`。状态机沿记录从前向后执行前向，从后向前执行输入梯度和权重梯度。计算耗时以 `Workload_Wait` 事件推进。前向和输入梯度用阻塞屏障等待通信，权重梯度以 FIFO 优先级提交非阻塞通信。前向里大于 0 且小于 4,096 B 的消息会提升到 4,096 B。当前两个样例都没有启用重计算 checkpoint。遍历完一轮后，`check_for_sim_end()` 等待已提交 stream 完成再报告。[状态机分派](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L89) · [前向与梯度状态机](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L793) · [结束检查](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Workload.cc#L211)

以第一条冒烟记录为例，`Layer::issue_forward_pass_comm()` 调用 `Sys::generate_all_reduce()`，进入 `generate_collective()`。`Sys` 建立追踪整次通信的 `DataSet`，为可用的逻辑维度创建 `CollectivePhase`，再把对应的 `StreamBaseline` 加入就绪队列。每个 stream 按序执行自己的 phase，`StreamBaseline::init()` 用 `StreamInit` 启动当前 phase 的 `NcclFlowModel`。所有 stream 完成时，`DataSet` 通知原来的 `Layer`，阻塞中的阶段随后可以继续推进。[Layer.cc 的前向通信](../../SimAI/astra-sim-alibabacloud/astra-sim/workload/Layer.cc#L1052) · [Sys.cc 的集合通信生成](../../SimAI/astra-sim-alibabacloud/astra-sim/system/Sys.cc#L1453) · [StreamBaseline.cc 的初始化](../../SimAI/astra-sim-alibabacloud/astra-sim/system/StreamBaseline.cc#L24) · [DataSet.cc 的完成通知](../../SimAI/astra-sim-alibabacloud/astra-sim/system/DataSet.cc#L25)

## 新人解释

先看一条记录里的前向三列，就能知道前向计算等多久、发起哪种通信、交换多少数据。再用同样的方式读输入梯度和权重梯度。SimAI 根据并行组找到参与的 rank，再根据屏障判断何时能执行下一项。要定位哪项通信让前向等待，可以从该记录对应的 `Layer` 跟到它的 `DataSet` 和 `StreamBaseline`。

## 练习 从日志定位负载阶段

在仓库根目录运行下面两条命令，找出第一条负载记录在哪个阶段发起通信，以及运行日志在哪一步确认它完成。

```bash
sed -n '1,3p' inputs/allreduce.txt
rg -n 'allreduce_1MiB|Total streams finished' results/latest/run.log
```

**答案**　`allreduce_1MiB` 只在前向发起 1 MiB AllReduce。日志先出现 `all-reduce forward pass collective issued`，随后出现 `fwd pass comm collective for layer: allreduce_1MiB is finished`。两条 AllReduce 记录都执行完后，冒烟日志报告 `Total streams finished: 2`。

本机已有 AICB 样例，可检查同一套解析器如何处理单 rank 的 DP 组。

```bash
sed -n '1,3p' results/aicb-3C6wr0/results/workload/*.txt
rg -n 'grad_norm|Total streams finished' results/aicb-3C6wr0/run.log
```

**答案**　首条记录同时声明前向 AllGather 和权重梯度 ReduceScatter。日志显示前向发起并完成，权重梯度出现 `all dims disabled`。这轮训练仿真完成 16 个 SimAI stream。

`StreamBaseline::init()` 发出的 `StreamInit` 进入 `NcclFlowModel`。下一章沿这条路径追踪某个 rank 何时向 ring 邻居发出数据。[第 3 章](03_simccl.md)
