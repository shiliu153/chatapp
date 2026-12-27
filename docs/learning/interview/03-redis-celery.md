# Redis、Celery 与一致性 · 面试题

[返回题库](README.md) · Q101–Q150 · 先口述，再展开答案核对。

## Redis 数据结构与访问

对照阅读 [chatapp/config/cache_utils.py](../../../chatapp/config/cache_utils.py) · [chatapp/config/settings.py](../../../chatapp/config/settings.py)

### Q101 Redis 为什么适合保存短期状态？

<details>
<summary>参考答案</summary>

数据主要在内存中访问，支持按键过期和原子操作。热点状态读写快，但要考虑内存上限和故障恢复。

</details>

### Q102 用字符串存计数有什么好处？

<details>
<summary>参考答案</summary>

Redis 可直接对整数形式的值执行 INCR，省掉客户端先读再写的竞态。序列化后的字节也要符合整数格式。

</details>

### Q103 哈希和整段 JSON 保存资料怎么选？

<details>
<summary>参考答案</summary>

哈希方便独立更新字段，整段 JSON 便于整体替换和一次读取。选择取决于更新粒度和一致性要求。

</details>

### Q104 用集合维护在线用户能直接得到最近活跃顺序吗？

<details>
<summary>参考答案</summary>

集合适合成员判断，无法表达时间顺序。可考虑用有序集合记录账号和最后活跃时间。

</details>

### Q105 怎样用有序集合估算最近一段时间的活跃人数？

<details>
<summary>参考答案</summary>

每次活动用时间戳作为分数更新同一账号，查询窗口内成员数量，定期移除过期成员。多端需要先定义去重口径。

</details>

### Q106 Redis 单条操作原子，连续多条也原子吗？

<details>
<summary>参考答案</summary>

其他客户端可能在两条命令之间插入操作。需要整体判断并修改时，可使用条件命令或短 Lua 脚本。

</details>

### Q107 Pipeline 和事务分别解决什么问题？

<details>
<summary>参考答案</summary>

Pipeline 批量发送命令以减少网络往返。事务让排队命令集中执行，运行时错误通常不会回滚前面已执行的命令。

</details>

### Q108 RDB 与 AOF 的恢复思路有什么差别？

<details>
<summary>参考答案</summary>

RDB 保存某一时刻的数据快照，AOF 记录写操作供恢复时重放。丢失窗口取决于快照频率和刷盘策略。

</details>

### Q109 过期和内存淘汰是同一回事吗？

<details>
<summary>参考答案</summary>

过期由键的有效期决定，淘汰由内存压力和策略决定。带 TTL 的键也可能提前消失。

</details>

### Q110 为什么要警惕大键？

<details>
<summary>参考答案</summary>

读取、序列化和删除大值可能占用执行时间和网络带宽。候选池限制长度并只缓存 ID 可以控制单键大小。

</details>

## 候选池缓存

对照阅读 [chatapp/discovery/services.py](../../../chatapp/discovery/services.py) · [chatapp/discovery/cache_keys.py](../../../chatapp/discovery/cache_keys.py) · [chatapp/config/cache_utils.py](../../../chatapp/config/cache_utils.py)

### Q111 Cache Aside 的一次读怎样完成？

<details>
<summary>参考答案</summary>

先查缓存，命中就复用，未命中则查询数据库并写回缓存。业务代码负责决定何时失效。

</details>

### Q112 候选池缓存键为什么带用户 ID？

<details>
<summary>参考答案</summary>

不同账号的偏好、滑卡历史和拉黑关系不同。只按地区和年龄复用会把一个人的排除结果套给另一个人。

</details>

### Q113 池大小为何也进入键？

<details>
<summary>参考答案</summary>

小池命中后不能满足大池请求。把规模作为键的一部分可避免不同查询范围误用同一份结果。

</details>

### Q114 临时筛选如何避免污染默认候选？

<details>
<summary>参考答案</summary>

非空筛选附加条件指纹，空筛选保留默认键。等价条件最好规范化，减少同义键造成的浪费。

</details>

### Q115 滑卡和照片过审为何用不同范围的版本？

<details>
<summary>参考答案</summary>

滑卡主要改变本人的候选范围，照片过审可能改变许多人的结果。用户版本缩小影响，全局版本处理公共变化。

</details>

### Q116 只删缓存为什么还可能读到旧数据？

<details>
<summary>参考答案</summary>

并发读在写入前取到旧值，却在删除后才回填。后续读取再次命中旧结果，直到过期或下一次失效。

</details>

### Q117 版本化键怎样隔离迟到回填？

<details>
<summary>参考答案</summary>

旧读仍写到旧版本的键。新请求读到已推进的版本后会选择新键，旧值依靠过期回收。

</details>

### Q118 版本失效就能保证强一致吗？

<details>
<summary>参考答案</summary>

数据库提交、版本更新和读取并非同一原子操作。更新失败、读副本延迟或已在途的读取仍可能返回旧数据。

</details>

### Q119 版本号冷启动为何先 add 再 incr？

<details>
<summary>参考答案</summary>

add 只在键缺失时初始化，避免并发 set 覆盖已经累加的值。后续各次增量交给原子操作。

</details>

### Q120 全局版本频繁变化有什么代价？

<details>
<summary>参考答案</summary>

大量用户同时失去原有命中，数据库回源变多。先统计失效来源，再评估按可见范围拆分版本。

</details>

## 异常与降级

对照阅读 [chatapp/config/cache_utils.py](../../../chatapp/config/cache_utils.py) · [chatapp/discovery/test_cache_consistency.py](../../../chatapp/discovery/test_cache_consistency.py)

### Q121 缓存穿透和击穿如何区分？

<details>
<summary>参考答案</summary>

穿透常来自反复查询不存在的数据，击穿来自热点键失效后大量请求同时回源。前者可缓存空值，后者可合并回填。

</details>

### Q122 空值为什么要用专门的哨兵？

<details>
<summary>参考答案</summary>

缓存未命中和查库确实为空都可能得到 None。独立标记让调用方知道空结果已经查过。

</details>

### Q123 空结果缓存时间为何通常短一些？

<details>
<summary>参考答案</summary>

原先不存在的数据可能很快被创建。短有效期在挡住连续空查与尽快看见新数据之间取平衡。

</details>

### Q124 回填锁没抢到的请求怎么办？

<details>
<summary>参考答案</summary>

短暂等待后重读缓存，仍无结果时按策略回源。等待要有上限，避免一个慢查询拖住全部请求。

</details>

### Q125 为什么给 TTL 加随机抖动？

<details>
<summary>参考答案</summary>

同批写入的键若同秒过期，会集中冲击数据库。随机错开有效期可以分散过期峰值。

</details>

### Q126 缓存回源会给数据库带来多大压力？

<details>
<summary>参考答案</summary>

例如每秒千次读取、命中率九成，正常约百次回源。全部失效后可能接近千次，需评估余量。

</details>

### Q127 Redis 不可用时能否对所有功能统一放行？

<details>
<summary>参考答案</summary>

候选池可绕过缓存查库。涉及身份或权限的判断仍要查可信来源，无法确认时不能凭空授予权限。

</details>

### Q128 怎样判断命中率高但缓存仍无收益？

<details>
<summary>参考答案</summary>

对比命中和直接查库的端到端耗时，再看网络、反序列化及后续补查。命中只代表省去某一步。

</details>

### Q129 缓存序列化从旧格式切到 JSON 有什么迁移问题？

<details>
<summary>参考答案</summary>

旧键仍是旧格式，直接读可能解析失败。升级键空间版本，并核对集合等值是否能用 JSON 表达。

</details>

### Q130 怎样证明重复请求确实复用了候选池？

<details>
<summary>参考答案</summary>

监测真正加载池 ID 的函数调用。相同条件连续请求应复用，改变筛选或推进相应版本后应重新加载。

</details>

## Celery 与任务投递

对照阅读 [chatapp/config/celery.py](../../../chatapp/config/celery.py) · [chatapp/im/tasks.py](../../../chatapp/im/tasks.py)

### Q131 Celery 里的生产者、broker 和 worker 怎么协作？

<details>
<summary>参考答案</summary>

生产者投递任务消息，broker 暂存和分发，worker 消费并执行。投递成功只说明任务进入传递流程。

</details>

### Q132 任务直接调用和 delay 有什么区别？

<details>
<summary>参考答案</summary>

直接调用在当前进程执行，调用方承担耗时。delay 通常委托队列执行，测试的 eager 配置可能改变这一行为。

</details>

### Q133 周期任务调度器和执行器分别负责什么？

<details>
<summary>参考答案</summary>

调度器根据时间产生任务，执行器处理队列。排查漏跑要分别确认有没有投递和有没有消费。

</details>

### Q134 IM 任务为什么尽量只传业务 ID？

<details>
<summary>参考答案</summary>

消息体更小且不依赖请求对象，执行时可重新查询当前状态。代价是要处理对象已删除的情况。

</details>

### Q135 注销任务为什么直接拿 IM 标识？

<details>
<summary>参考答案</summary>

本地账号行已经删除，任务无法再从它推导远端身份。删除前要保留清理所需的最小标识。

</details>

### Q136 事务里立刻投递任务有什么竞态？

<details>
<summary>参考答案</summary>

worker 可能在提交前查询不到数据，甚至处理最终回滚的变更。依赖提交结果的投递可放到 on_commit。

</details>

### Q137 on_commit 是否保证任务一定送达？

<details>
<summary>参考答案</summary>

提交后进程仍可能退出，或 broker 拒收。要求可靠补发时可设计事务发件箱，把待投递记录与业务一起提交。

</details>

### Q138 提前确认与执行后确认怎样取舍？

<details>
<summary>参考答案</summary>

提前确认后进程崩溃可能漏执行，晚确认可能让已生效的操作再次执行。要结合重新投递配置和幂等能力判断。

</details>

### Q139 哪些错误适合指数退避重试？

<details>
<summary>参考答案</summary>

短时超时和暂时不可用值得等待后重试。固定参数错误通常重试无益，退避应设上限并加抖动。

</details>

### Q140 队列长度很短能证明任务健康吗？

<details>
<summary>参考答案</summary>

任务可能已被 worker 取走但卡在外部调用。还要看最老任务年龄、执行耗时、活跃任务和失败率。

</details>

## 幂等与对账

对照阅读 [chatapp/config/idempotency.py](../../../chatapp/config/idempotency.py) · [chatapp/im/tasks.py](../../../chatapp/im/tasks.py) · [docs/pitfalls/backend.md](../../../docs/pitfalls/backend.md)

### Q141 上传幂等键如何区分重试和第二次主动上传？

<details>
<summary>参考答案</summary>

同一次操作的重试沿用原键，新操作生成新键。服务端再按账号与上传用途隔离，避免跨场景复用。

</details>

### Q142 为什么上传需要在途锁和结果键？

<details>
<summary>参考答案</summary>

在途锁阻止同时处理，结果键让完成后的重试能找回原记录。两者解决的时间窗口不同。

</details>

### Q143 同键上传收到 40901 时客户端该怎样处理？

<details>
<summary>参考答案</summary>

原请求仍在处理中。保留相同幂等键，稍后重试或等待原请求完成，立即换键可能再次落盘。

</details>

### Q144 重放上传结果为何只缓存记录 ID 和状态？

<details>
<summary>参考答案</summary>

媒体访问地址会过期。回查当前记录后重新签发可用地址，还能识别文件已经被删除的情况。

</details>

### Q145 上传校验失败为什么要释放占位？

<details>
<summary>参考答案</summary>

失败没有产生可重放的成功结果。若锁一直保留，修正文件后的正常重试也会被当成并发上传。

</details>

### Q146 上传幂等在哪些情况下可能失效？

<details>
<summary>参考答案</summary>

没有携带键、Redis 不可用、处理超过锁期限或结果键过期时，都可能再次处理。不能承诺永久只写一次。

</details>

### Q147 关系同步为什么读取当前状态再决定增删？

<details>
<summary>参考答案</summary>

旧的加好友任务可能晚于解除操作到达。执行时重新判断关系能避免机械重放旧动作导致关系复活。

</details>

### Q148 重复拉黑没有新增记录还值得同步吗？

<details>
<summary>参考答案</summary>

上次业务写入可能成功而任务投递失败。重复请求重新触发状态同步，可以修复远端遗漏。

</details>

### Q149 对账只比较 Match 表会误删什么？

<details>
<summary>参考答案</summary>

未关闭的 BotBinding 也可能需要 IM 配对，但没有普通 Match 行。对账必须包含这类关系来源。

</details>

### Q150 两次关系任务都读了最新状态还可能出错吗？

<details>
<summary>参考答案</summary>

读和远端写之间仍有窗口，先读的任务可能最后完成。定期对账能修复残差，更严格时可设计版本条件写。

</details>
