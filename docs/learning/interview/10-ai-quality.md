# AI 搭子、测试与可靠性 · 面试题

[返回题库](README.md) · Q451–Q500 · 先口述，再展开答案核对。

## LangGraph 与轮次管理

对照阅读 [chatapp/bot/agent/graph.py](../../../chatapp/bot/agent/graph.py) · [chatapp/bot/agent/state.py](../../../chatapp/bot/agent/state.py) · [chatapp/bot/tasks.py](../../../chatapp/bot/tasks.py)

### Q451 为什么让 Celery worker 执行 AI 回复？

<details>
<summary>参考答案</summary>

模型调用耗时波动大。把生成放到后台，聊天链路可以先处理用户消息，生成任务独立管理超时、重试和发送。

</details>

### Q452 LangGraph 的节点和条件边分别表达什么？

<details>
<summary>参考答案</summary>

节点执行加载上下文、调用模型或检查输出等步骤，条件边根据状态选择下一步，便于测试不同分支。

</details>

### Q453 一轮对话需要哪几类状态？

<details>
<summary>参考答案</summary>

TurnState 携带绑定和轮次标识、上下文与检索结果、调用预算、候选输出和终态。节点只更新自己负责的部分。

</details>

### Q454 图执行结束后跨轮状态存在哪里？

<details>
<summary>参考答案</summary>

项目没有引入独立图检查点，轮次和会话以 MySQL 的 BotTurn 与 BotSession 为准。长期向量记忆由另一层管理。

</details>

### Q455 普通聊天从预检查到提交经历什么？

<details>
<summary>参考答案</summary>

通过预检查后加载上下文，按需检索，组织输入并调用模型，再整理和过滤输出，最后检查结果是否仍可使用。

</details>

### Q456 为什么在调用模型前有固定回复分支？

<details>
<summary>参考答案</summary>

对已能确定处理方式的输入，提前选择固定回复可减少不必要的调用，并让这些分支的结果可单独验证。

</details>

### Q457 单轮预算为什么同时限制时间和模型次数？

<details>
<summary>参考答案</summary>

次数限制反复生成的成本，时间限制单次慢调用拖累体验。增强路径还要为输出处理和发送保留时间。

</details>

### Q458 模型返回文本后为什么还要 commit_check？

<details>
<summary>参考答案</summary>

生成期间上下文或相关版本可能变化。提交前核对快照，预算允许时重新读取，否则放弃过时结果。

</details>

### Q459 deferred 和 failed 有何不同？

<details>
<summary>参考答案</summary>

deferred 表达当前无法完成但可留待恢复处理，例如模型暂时不可用。failed 标识本轮执行失败，需要按具体失败原因处理。

</details>

### Q460 模型恢复后为什么按绑定合并积压轮次？

<details>
<summary>参考答案</summary>

用户可能连续发过多条消息。项目保留最近的待回复轮次，较早的标为被替代，避免恢复后连续回答过时问题。

</details>

## RAG 与向量记忆

对照阅读 [chatapp/bot/memory.py](../../../chatapp/bot/memory.py) · [docs/ops/bot-knowledge.md](../../../docs/ops/bot-knowledge.md) · [chatapp/bot/agent/nodes/retrieval.py](../../../chatapp/bot/agent/nodes/retrieval.py)

### Q461 RAG 在产品帮助中解决什么问题？

<details>
<summary>参考答案</summary>

先从已发布文章检索相关片段，再让模型根据证据组织回答。更新帮助内容可通过更新知识库完成。

</details>

### Q462 为什么要把帮助文章切成小节？

<details>
<summary>参考答案</summary>

小节比全文更容易定位具体操作，也减少无关上下文。片段应保留文章、版本和小节路径，方便复核来源。

</details>

### Q463 Embedding 在检索中起什么作用？

<details>
<summary>参考答案</summary>

把问题和候选文本映射到可比较的向量空间。语义接近的表达有机会被召回，即使两边用词不完全相同。

</details>

### Q464 相似度最高的片段一定能回答问题吗？

<details>
<summary>参考答案</summary>

最高只代表在这批候选中相对更接近。可能整批都无关，要判断是否达到证据要求，缺少依据时走兜底。

</details>

### Q465 latest_version 和 published_version 为什么分开？

<details>
<summary>参考答案</summary>

最新构建可以只是待检查的候选版本。检索只使用当前发布版本，避免草稿提前成为回答依据。

</details>

### Q466 知识库文章撤回后如何处理已生成但未发出的答案？

<details>
<summary>参考答案</summary>

轮次保存知识版本指纹，发送或重试前与当前版本比较。失效内容需要重新判断，不能继续沿用旧引用。

</details>

### Q467 产品知识与用户长期记忆的检索范围有何差别？

<details>
<summary>参考答案</summary>

产品帮助按文章发布资格过滤，个人记忆按绑定和有效期限定范围。两类内容不能仅凭全局相似度混在一起。

</details>

### Q468 长期记忆为什么还要考虑显著度和时间？

<details>
<summary>参考答案</summary>

单看语义相关度可能反复召回过时的琐事。项目在召回后结合重要程度和时间衰减重排候选。

</details>

### Q469 用户换一种说法重复同一件事怎么减少重复记忆？

<details>
<summary>参考答案</summary>

先按内容标识匹配完全相同的记录，再对语义接近项做相似判断。合并时要避免把不同时间发生的事件误合并。

</details>

### Q470 向量服务不可用会让所有聊天中断吗？

<details>
<summary>参考答案</summary>

记忆检索可退化为空上下文，仍可依赖近轮对话。需要产品证据的帮助问题则应按无证据路径处理。

</details>

## 工具调用与评测

对照阅读 [chatapp/bot/agent/tools/gateway.py](../../../chatapp/bot/agent/tools/gateway.py) · [docs/ops/bot-tools.md](../../../docs/ops/bot-tools.md) · [chatapp/bot/agent/fakes.py](../../../chatapp/bot/agent/fakes.py)

### Q471 为什么日期差交给工具计算？

<details>
<summary>参考答案</summary>

日期边界与闰年可用确定性函数处理。模型承担识别意图和表达结果，具体计算便于用固定样例验证。

</details>

### Q472 模型什么时候能看到 date_diff 工具？

<details>
<summary>参考答案</summary>

增强总开关、对应绑定的灰度开关、模型原生工具能力验证都要通过，并且当前任务场景允许。

</details>

### Q473 为什么只解析原生 tool_calls？

<details>
<summary>参考答案</summary>

结构化请求有明确的工具名、调用标识与参数边界。普通回复中的文字示例不能直接触发执行。

</details>

### Q474 工具网关为什么还要核对用户原话？

<details>
<summary>参考答案</summary>

参数结构合法不代表符合当前意图。即使日期格式正确，模型也可能选错时间或在用户没要求计算时提出调用。

</details>

### Q475 一次模型输出提出多个工具调用会怎样？

<details>
<summary>参考答案</summary>

网关每次只接受一个请求。模型看到结果后，可以在下一步继续请求工具。并行、嵌套或参数结构异常按协议错误处理，在进入执行器前结束。

</details>

### Q476 为什么要把工具结果关联到原调用 ID？

<details>
<summary>参考答案</summary>

模型需要知道一段结果对应哪次请求。带原调用标识的 ToolMessage 可让后续生成正确消费这次计算。

</details>

### Q477 工具执行成功后，为什么还要将结果交给模型？

<details>
<summary>参考答案</summary>

工具只返回结构化结果。模型结合本轮原话和已有资料组织回复，服务端再检查输出和引用。每步按调用 ID 回填结果。模型可以继续调用，也可以直接作答。网关拒绝重复 ID 或归一后相同的请求，最后一次模型请求只用于回答。

</details>

### Q478 怎样验证网关拒绝时工具完全没运行？

<details>
<summary>参考答案</summary>

向假模型注入不合规的结构化调用，除检查最终回复和错误类别外，断言执行器调用次数为零。

</details>

### Q479 检索效果和生成效果该如何分别评估？

<details>
<summary>参考答案</summary>

先检查已标注问题能否召回目标小节，再检查回答是否忠于提供的证据。召回正确但回答失真属于不同问题。

</details>

### Q480 假模型测试通过能证明真实模型表现好吗？

<details>
<summary>参考答案</summary>

假实现可验证分支、调用次数和错误处理。真实模型的理解、延迟与回答质量还要通过独立评测集或人工抽样验证。

</details>

## 测试与契约

对照阅读 [scripts/verify.sh](../../../scripts/verify.sh) · [scripts/gates.toml](../../../scripts/gates.toml) · [docs/pitfalls/testing.md](../../../docs/pitfalls/testing.md)

### Q481 单元测试、集成测试和端到端测试怎样分配？

<details>
<summary>参考答案</summary>

纯规则用快速单测覆盖分支，数据库与协议协作用集成测试，最关键的登录到聊天流程再做端到端验证。

</details>

### Q482 测试替身中的 stub 和 mock 各强调什么？

<details>
<summary>参考答案</summary>

stub 提供预设结果，mock 常用于验证交互。例如让模型固定返回某个调用，再核对工具执行器是否被调用。

</details>

### Q483 为什么假 IM 客户端仍要模拟事件流？

<details>
<summary>参考答案</summary>

真实连接的回执、断线和撤回可能晚于请求返回。只模拟同步成功无法覆盖异步乱序、重复事件与注销订阅。

</details>

### Q484 Django 并发用例为什么考虑 TransactionTestCase？

<details>
<summary>参考答案</summary>

普通 TestCase 的外层事务可能让其他线程看不到准备数据。需要真实提交边界时使用事务测试并让线程独立访问数据库。

</details>

### Q485 怎么验证 on_commit 回调在回滚时不执行？

<details>
<summary>参考答案</summary>

在事务里登记一个可观察的假投递，再故意触发回滚。对照成功提交路径，检查只有提交成功才产生投递。

</details>

### Q486 为什么时间相关测试容易偶发失败？

<details>
<summary>参考答案</summary>

依赖真实等待会受调度、时区和跨日影响。注入可控时间，分别测试刚好到期、差一点到期和已经过期。

</details>

### Q487 接口契约测试和行为测试为什么都需要？

<details>
<summary>参考答案</summary>

契约检查字段与操作集合，行为测试验证权限、排序和状态变化。返回结构正确仍可能把别人的数据返回给当前用户。

</details>

### Q488 生成文件为什么要由脚本重建后比较？

<details>
<summary>参考答案</summary>

让源定义和派生物之间可复现。手改输出虽然暂时通过编译，下次生成就可能覆盖改动或暴露偏差。

</details>

### Q489 Web 与 App 怎样避免设计取值逐渐分叉？

<details>
<summary>参考答案</summary>

共享视觉 token 源，由生成命令同步各端产物。门禁能发现未同步取值，真实页面仍需验证排版和交互。

</details>

### Q490 只改文档为什么还要跑 contract？

<details>
<summary>参考答案</summary>

新增文档会影响索引、相对链接和统计检查。仓库用统一入口运行这些规则，避免内容写好却无法从目录找到。

</details>

## 可观测性与容量

对照阅读 [chatapp/config/metrics.py](../../../chatapp/config/metrics.py) · [chatapp/accounts/views.py](../../../chatapp/accounts/views.py) · [docs/ops/capacity-and-reliability.md](../../../docs/ops/capacity-and-reliability.md)

### Q491 存活探针和就绪探针分别回答什么？

<details>
<summary>参考答案</summary>

存活关注进程能否响应，就绪关注依赖是否满足接流量要求。项目 readyz 会检查数据库和 Redis 等依赖。

</details>

### Q492 日志、指标和链路标识如何配合？

<details>
<summary>参考答案</summary>

指标先定位异常发生的时间和范围，日志提供具体事件，请求标识再把同一次操作的多条记录关联起来。

</details>

### Q493 为什么不把每个用户 ID 当成指标标签？

<details>
<summary>参考答案</summary>

标签组合会生成大量时间序列，增加存储和查询成本。按有限的业务维度聚合，个例定位交给受控日志。

</details>

### Q494 平均延迟很低为什么用户仍觉得慢？

<details>
<summary>参考答案</summary>

少量极慢请求会被大量快速请求稀释。结合高分位延迟、错误率和具体入口，可以发现集中在某类用户的卡顿。

</details>

### Q495 p99 延迟怎样解释？

<details>
<summary>参考答案</summary>

在给定时间窗口和样本范围内，约百分之九十九的观测耗时不超过该值。比较时要统一请求类型和统计方法。

</details>

### Q496 为什么不能直接平均各实例的 p99？

<details>
<summary>参考答案</summary>

分位数没有可直接加权合并的性质。可以汇总兼容的直方图桶或原始样本，再估算整体分位数。

</details>

### Q497 吞吐量和并发量如何粗略换算？

<details>
<summary>参考答案</summary>

稳态下平均在途量约等于完成速率乘平均停留时间。假设每秒完成百次、平均耗时零点二秒，则平均约二十个在途请求。

</details>

### Q498 短时峰值压测与长稳测试各能发现什么？

<details>
<summary>参考答案</summary>

峰值测试观察容量拐点和限流表现，长稳测试更容易暴露内存增长、连接老化与任务积压。结论要写清负载模型。

</details>

### Q499 监控发现错误率降低就能断定服务恢复了吗？

<details>
<summary>参考答案</summary>

还要检查流量是否下降、是否存在超时未计入及关键业务成功量。请求被上游挡住也可能让应用错误率看似下降。

</details>

### Q500 备份任务成功为什么还需要恢复演练？

<details>
<summary>参考答案</summary>

成功日志只说明执行过保存流程。隔离环境恢复后核对业务库、消息库及关键关联，才能判断数据是否可用和恢复需要多久。

</details>
