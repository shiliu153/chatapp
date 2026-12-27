# 推荐、社交关系与媒体处理 · 面试题

[返回题库](README.md) · Q201–Q250 · 先口述，再展开答案核对。

## 候选召回

对照阅读 [chatapp/discovery/services.py](../../../chatapp/discovery/services.py) · [chatapp/discovery/views.py](../../../chatapp/discovery/views.py)

### Q201 召回和排序在推荐里各做什么？

<details>
<summary>参考答案</summary>

召回先缩小候选范围，排序再决定展示优先级。没被召回的人，即使标签再相似也不会进入这轮结果。

</details>

### Q202 好巧怎样控制进入候选池的基本条件？

<details>
<summary>参考答案</summary>

从资料完整且有过审照片的用户中筛选，排除自己、已划过、已有配对记录、机器人和任一方向拉黑的账号。

</details>

### Q203 候选人有多张过审照片会出现多次吗？

<details>
<summary>参考答案</summary>

候选查询用照片子查询判断用户是否满足资格，避免直接连接多张照片产生重复的资料行。

</details>

### Q204 机器人资料不完整，为什么还专门排除机器人？

<details>
<summary>参考答案</summary>

资料将来可能被补齐。单独判断机器人关系可以保持产品边界，避免资料状态变化改变推荐对象。

</details>

### Q205 临时城市条件与长期偏好冲突时谁生效？

<details>
<summary>参考答案</summary>

当前查询优先使用有效的临时城市，没有时回退到保存的偏好。临时选项无需改写长期设置。

</details>

### Q206 年龄筛选为何换算成生日范围？

<details>
<summary>参考答案</summary>

直接比较生日列可以利用范围查询，也能准确表达生日是否已过。测试需覆盖今天生日和明天生日的人。

</details>

### Q207 选择多个兴趣标签时要求全部匹配吗？

<details>
<summary>参考答案</summary>

当前候选查询使用标签关联的存在判断，命中所选标签之一即可。要求全部命中需改为核对不同标签数量等逻辑。

</details>

### Q208 用 shuffle_key 排序和临时随机排序有何区别？

<details>
<summary>参考答案</summary>

预存排序值让重复查询可以沿稳定顺序取有限候选，减少逐行生成随机数的成本，但固定顺序也可能限制曝光。

</details>

### Q209 候选池太小和太大各有什么影响？

<details>
<summary>参考答案</summary>

太小会降低排序可选范围和多样性，太大会增加数据库读量、缓存体积与应用排序成本。可结合空池率和耗时调整。

</details>

### Q210 按候选 ID 批量查询后为什么还可能顺序错误？

<details>
<summary>参考答案</summary>

SQL 的 IN 只约束成员。可以先用 ID 建立结果映射，再按原候选顺序重组卡片，并跳过已消失的对象。

</details>

## 今日精选与推荐评估

对照阅读 [chatapp/discovery/services.py](../../../chatapp/discovery/services.py) · [chatapp/discovery/models.py](../../../chatapp/discovery/models.py)

### Q211 今日精选优先考虑哪些信号？

<details>
<summary>参考答案</summary>

代码先按共同标签数降序，再让同城者在同分时靠前。仍相同的候选沿用当天打乱后的相对次序。

</details>

### Q212 共同标签多一个和同城哪个优先？

<details>
<summary>参考答案</summary>

例如异城有三个共同标签，同城有两个，当前排序下异城排前。只有首要条件相同才比较同城。

</details>

### Q213 为什么随机种子同时使用日期和用户 ID？

<details>
<summary>参考答案</summary>

日期让顺序有机会跨天变化，用户 ID 让不同用户拥有自己的打乱顺序。相同输入便于复现和测试。

</details>

### Q214 同一天刷新一定得到相同精选吗？

<details>
<summary>参考答案</summary>

只有候选、输入顺序、资料和偏好等条件不变时才可复现。滑卡或拉黑改变候选后结果可能更新。

</details>

### Q215 稳定排序在精选中起什么作用？

<details>
<summary>参考答案</summary>

排序键相同的元素保留此前的相对顺序。先打乱再稳定排序就能在相同匹配度内获得可复现的变化。

</details>

### Q216 怎样避免为每个候选分别计算共同标签？

<details>
<summary>参考答案</summary>

先限定用户集合，通过关联表分组统计和当前用户的标签交集。把结果按用户 ID 放入映射供排序读取。

</details>

### Q217 新用户没有标签会发生什么？

<details>
<summary>参考答案</summary>

共同标签分数都为零，城市和当天顺序的作用会更大。可通过引导完善偏好改善冷启动体验。

</details>

### Q218 如果要学滑卡习惯，为什么要记录曝光？

<details>
<summary>参考答案</summary>

未喜欢可能是没见过，也可能是看过后跳过。记录曝光、位置和后续动作，才能区分这些情形并计算分母。

</details>

### Q219 喜欢率上升就代表推荐质量上升吗？

<details>
<summary>参考答案</summary>

还要看互相喜欢、配对后交流和负反馈。只看单向操作可能鼓励吸睛但缺少真实互动的候选。

</details>

### Q220 怎样比较新排序和旧排序？

<details>
<summary>参考答案</summary>

可按用户稳定分组，预先约定观察窗口和指标，同时监控响应耗时、空池率与举报。样本不足时保留不确定结论。

</details>

## 滑卡、撤销与好友申请

对照阅读 [chatapp/discovery/views.py](../../../chatapp/discovery/views.py) · [chatapp/discovery/friend_services.py](../../../chatapp/discovery/friend_services.py) · [chatapp/discovery/quota.py](../../../chatapp/discovery/quota.py)

### Q221 点喜欢如何变成一次配对？

<details>
<summary>参考答案</summary>

记录当前方向的 Swipe，确认实际动作是喜欢且存在反向喜欢，再按规范顺序取得或建立 Match。新建时触发通知。

</details>

### Q222 先跳过再直接提交喜欢能覆盖原选择吗？

<details>
<summary>参考答案</summary>

当前滑卡用 get_or_create 保留第一次动作，重放读取已有记录。想改选择要看是否符合撤销条件。

</details>

### Q223 滑卡日额度在哪一步判断？

<details>
<summary>参考答案</summary>

代码对预期新写入的喜欢先检查额度，跳过和已有记录重放不走正常扣减分支。超额时不应留下新滑卡。

</details>

### Q224 并发提交相同喜欢，唯一键能保证额度只扣一次吗？

<details>
<summary>参考答案</summary>

唯一键只控制 Swipe 行。两个请求可能都在写入前通过存在性检查，额度还要单独验证并发行为。

</details>

### Q225 双方同时互赞怎样避免生成两份配对通知？

<details>
<summary>参考答案</summary>

两边使用同一规范化关系键，滑卡路径只在新建 Match 时触发配对通知。任务重试仍需单独考虑去重。

</details>

### Q226 撤销滑卡有哪些限制？

<details>
<summary>参考答案</summary>

只能撤销当前用户最近一次、仍在时间窗口内且没有产生过配对的记录。成功后删除该次滑卡，喜欢还涉及额度退回。

</details>

### Q227 解除配对后再重放原滑卡会恢复关系吗？

<details>
<summary>参考答案</summary>

不会。滑卡路径拿到已标记解除的 Match 时保留原状态，防止旧请求意外恢复已经结束的关系。

</details>

### Q228 好友申请被接受时如何恢复曾经的配对？

<details>
<summary>参考答案</summary>

锁定属于接收者的待处理申请，复查拉黑状态，找到旧 Match 后清除解除信息，并同步申请状态和通知。

</details>

### Q229 两个人互相发出好友申请，接受一边后另一边怎么办？

<details>
<summary>参考答案</summary>

接受流程会把反向仍待处理的申请也标为已接受，避免双方已成为好友而收件箱仍挂着待办。

</details>

### Q230 好友申请的每日额度和拒绝冷却有什么差别？

<details>
<summary>参考答案</summary>

日额度限制发起者总体发送量，拒绝冷却限制针对特定目标的再次申请。两者的恢复时间需要分别计算。

</details>

## 广场与用户状态

对照阅读 [chatapp/feed/services.py](../../../chatapp/feed/services.py) · [chatapp/users/presence.py](../../../chatapp/users/presence.py) · [chatapp/feed/models.py](../../../chatapp/feed/models.py)

### Q231 关注与配对可以共用一张无方向的表吗？

<details>
<summary>参考答案</summary>

关注是有方向的，A 关注 B 不推出 B 关注 A。配对表示双方共享的关系，约束和查询方向不同。

</details>

### Q232 关注流怎样同时处理关注和拉黑？

<details>
<summary>参考答案</summary>

先基于当前用户可见范围，再限定关注对象。只按关注关系取动态会遗漏后来发生的拉黑或内容状态变化。

</details>

### Q233 动态列表如何返回我是否点过赞？

<details>
<summary>参考答案</summary>

用当前用户和外层动态 ID 构造 Exists 注解，让一次列表查询同时给出各条布尔结果。

</details>

### Q234 收藏列表该按动态发布时间还是收藏时间排序？

<details>
<summary>参考答案</summary>

项目按收藏记录的创建时间和主键倒序。今天收藏旧动态也能排在前面，游标必须使用收藏记录的键。

</details>

### Q235 回复一条回复时怎样避免评论树无限变深？

<details>
<summary>参考答案</summary>

项目把 parent 归一到顶级评论，reply_to 保存实际被回复的人。页面可以维持两层结构又能显示回复对象。

</details>

### Q236 怎样阻止评论挂到另一帖的父评论上？

<details>
<summary>参考答案</summary>

解析父评论时同时限定所属动态和可见性。业务函数接到的 parent 应已确认属于当前帖子。

</details>

### Q237 评论通知为什么要区分顶级和回复？

<details>
<summary>参考答案</summary>

顶级评论通常面向动态作者，回复要识别实际被回复的人。任务依据 comment_id 回查关系，避免依赖客户端指定收件人。

</details>

### Q238 在线点为何可能在关闭应用后继续亮一会儿？

<details>
<summary>参考答案</summary>

普通账号以最近认证活动的时间窗口判断。关闭应用不会立刻抹掉最后活动时间，窗口结束后才显示离线。

</details>

### Q239 为什么个人在线点不能证明聊天连接畅通？

<details>
<summary>参考答案</summary>

认证请求可更新在线状态，即便 IM 套接字已经断开。排查消息收发还需检查连接状态和服务端确认。

</details>

### Q240 机器人的在线状态来自哪里？

<details>
<summary>参考答案</summary>

机器人没有真人客户端心跳，模型探针维护可用机器人集合。读取状态时结合该集合判断服务是否可用。

</details>

## 图片与语音

对照阅读 [chatapp/config/images.py](../../../chatapp/config/images.py) · [chatapp/im/views.py](../../../chatapp/im/views.py) · [chatapp/im/tasks.py](../../../chatapp/im/tasks.py)

### Q241 上传文件很小为什么解码仍可能耗尽内存？

<details>
<summary>参考答案</summary>

压缩字节数与解码后的像素总量差异很大。项目先读取尺寸并限制总像素，再做完整解码。

</details>

### Q242 图片长边限制与像素总量限制各管什么？

<details>
<summary>参考答案</summary>

总量控制解码规模，长边约束输出尺寸。极细长图片总像素不多，也可能给展示和处理带来麻烦。

</details>

### Q243 为什么先处理 EXIF 方向再重编码？

<details>
<summary>参考答案</summary>

有些照片依赖方向标记显示正向。先把方向落实到实际像素，再移除元数据，可避免展示时旋转错误。

</details>

### Q244 只改图片扩展名能去掉 GPS 信息吗？

<details>
<summary>参考答案</summary>

文件名变化不会改变文件内容。项目将图像解码后重新编码，并避免把原始 EXIF 复制到输出。

</details>

### Q245 聊天图为何要生成限时访问地址？

<details>
<summary>参考答案</summary>

服务可以限制一次授权的可使用时间。历史消息仍要保留可重新签发的媒体标识，过期后才能恢复展示。

</details>

### Q246 媒体 URL 域名配错会出现什么现象？

<details>
<summary>参考答案</summary>

上传接口可能正常返回，但 IM 校验媒体前缀时拒绝消息。对照业务生成的完整地址和 IM 允许的前缀。

</details>

### Q247 如何解释存储配额检查的并发边界？

<details>
<summary>参考答案</summary>

先求已有字节再判断新文件大小，两次并发检查可能都看到旧总量。若要求严格上限，需串行预留或原子扣减。

</details>

### Q248 语音上传为什么要区分待处理和可播放？

<details>
<summary>参考答案</summary>

上传完成只代表已收到原文件，后台还要转码和发布。客户端应按状态等待结果并处理失败，避免直接播放临时路径。

</details>

### Q249 用户连续替换语音时旧任务为何危险？

<details>
<summary>参考答案</summary>

旧任务可能更晚完成并覆盖新录音。项目通过 pending_token 和暂存信息检查当前归属，条件不匹配时放弃写回。

</details>

### Q250 怎样测试语音转码乱序完成？

<details>
<summary>参考答案</summary>

先提交 A，再以 B 替换，先完成 B 再结束 A。分别模拟 A 成功与失败，确认最终地址和状态始终属于 B。

</details>
