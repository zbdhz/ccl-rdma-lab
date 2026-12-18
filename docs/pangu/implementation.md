# 从一条记录读懂执行流

打开 [token_driver.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/token_driver.h)、[token_schedule.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/token_schedule.h) 和 [token_fault.h](../../SimAI/astra-sim-alibabacloud/astra-sim/network_frontend/ns3/token_fault.h)。三个文件在同一个翻译单元中编译。build.sh 负责将源文件复制到 scratch。请只编辑原文件。

## 一、追踪 G1

1. beginRound 逐轮读取 routes.csv。以 seed、round、layer、origin、token_idx 标识 Token。初版 layer 固定为 0，expert 与 exec_rank 相同。四个槽位的权重依次是 1、2、4、8。G1 的专家响应都取 1，常规负载则取 1 加上专家、来源、序号、轮次之和模 7。
2. rank 0 的目标为 0、1、4、5。每台服务器有 4 卡。收端 PXN 将远端两卡归为一组，代理取远端同槽位的 rank 4。直通则分别发给 4 和 5。混合按远端服务器上的唯一执行卡数做选择，达到两卡就用代理。
3. scan 在跨机部分形成一份 7208 B 的副本。机内走 local，发送和接收资源都空闲才开始，传输时间向上取整，传播另加 50 ns。自身命中没有 QP。
4. pump 按每源窗口和每逻辑 QP 额度筛选，等待 WQE 开销结束再确认绑定。submit 申请唯一 sport。每个有向 rank 对达到 65000 前会拒绝继续分配，避免键冲突。按原配置使用 pairBdp 和 pairRtt，优先级 3。
5. 目的 RDMA 更新连续前缀后调用 prefix。已覆盖的记录通过 visible 进入机内分发。rank 4 为自己交付一份，并在本机给 5 送一份。等待所有专家输入后冻结 Dispatch，按每卡一个专家、每非空专家固定开销加命中数计费，最慢专家决定 FFN 屏障。
6. combineStart 逐组发起机内汇合。最后一个输入抵达后才进入归约池。代理得到 4 + 8 = 12，Flag 置位后立即排队回传 7176 B。原卡得到 1 + 2 = 3，与远端部分和按掩码无交叠地合并，最终值为 15。
7. finish 冻结最后结果时刻，ack 回收接收状态，drain 检查两端 QP 表与调度队列。下一轮继承同一通信对的请求序号。results.csv 记录结果，stages.csv 记录阶段，resources.csv 记录排空时刻。两者差值可解释尾部 ACK 开销。

对新人最重要的一点是把三个时间区分开。发完最后一包表示发送额度可以归还。接收连续字节到达一条记录的末尾后，才允许使用该 Token。ACK 让发端知道这一块可以回收。G2 两条记录共 14480 B，前一条只需要第一个 9000 B 包就能交付。设置 visibility 为 chunk 可改为整块可见。

## 二、修改调度而不改变业务

|入口|当前选择|修改后检查|
|---|---|---|
|scan|D0 按输入连续段聚合，目的队列分到 8 个有限通道，稳定种子决定平局。D1 对最早远端距离稳定排序，按服务器循环遍历，按目的收集并收费|routes 哈希、有效字节、实际首包次序和窗口 W|
|reduce|C0 为 4 本地加 28 跨机。C1 为 32 核共享，先选已就绪的跨机组，再按就绪时刻和 Token ID。FIFO 和 strict 用于消融|service.csv 中的核号、任务时长、同核重叠和每 rank 总核时|
|planeFor|M0/M1 固定逻辑散列，M2 按块序号，M3 叠加请求序号。只有实际首次提交才推进请求序号。每面一个逻辑槽|首轮 M2/M3 必须一致，后续观察 planes.csv 和每条 chunks.csv|
|route|在合法下一跳中选择同平面 Spine。DIP 取目的 rank 在 Leaf 内偏移模 Spine 数。逻辑 ECMP 使用源、目的、方向、平面和独立种子|同目的 DIP 的 spine 列一致，同 Leaf 为 -1。实际 NIC 来自安装后检查|
|transition|控制事件按 epoch 更新健康集合。故障范围按源、目的、面过滤。已有 attempt 排空，待提交块重新选择，无健康面时等待|recovery.csv 逐事件检查，timeout 看 pending.csv。仅支持一个故障范围，物理中断和重放待实现|

扫描成本按非空实际目的队列每个输入位置一次计，通道完成本目的扫描后才释放块。D1 每副本收取 gather 成本，含原本连续的记录。该近似适合检查开销敏感性。Combine 在实际提交时从就绪队列中合并同目的同模式记录，未额外等待凑满块。

## 三、诊断顺序

先看 validation.json、run.log 和资源排空行。失败输入按 manifest.json 重现。再看每块 ready、post、first_tx、last_tx、rx、ack 和实际物理端口。接下来用 token_events.csv 的 input、partial、reduce、flag、merge、final 还原语义依赖。大规模只保留 origin 0 的前两个 Token 事件与 rank 0 的发送和服务区间，完整结果与 Chunk 仍全量验证。最后用 queues.csv 和 windows.csv 定位队列过载与网络尾部。多跳入队量不能相加作为业务有效吞吐。
