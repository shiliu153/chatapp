# MySQL、事务与 ORM · 面试题

[返回题库](README.md) · Q051–Q100 · 先口述，再展开答案核对。

## 表设计与约束

对照阅读 [chatapp/discovery/models.py](../../../chatapp/discovery/models.py) · [chatapp/feed/models.py](../../../chatapp/feed/models.py)

### Q051 主键和业务唯一键各解决什么？

<details>
<summary>参考答案</summary>

主键标识一行记录。业务唯一键表达不可重复的事实，例如同一用户对同一动态只能保留一个赞。

</details>

### Q052 滑卡表为何用发起者和目标做联合唯一？

<details>
<summary>参考答案</summary>

它表示一个方向上的选择。A 对 B 和 B 对 A 需要分开保存，重复提交同一方向不能多建一行。

</details>

### Q053 配对表怎样避免出现两行反向关系？

<details>
<summary>参考答案</summary>

写入时按稳定规则排列两个账号，再对有序组合建唯一约束。只做联合唯一仍会允许反向组合。

</details>

### Q054 把配对解除时间留在行里有什么取舍？

<details>
<summary>参考答案</summary>

便于区分从未配对和曾经配对，也要明确再次配对如何恢复旧行。读取活跃关系时必须过滤解除时间。

</details>

### Q055 外键能保证评论作者有权查看帖子吗？

<details>
<summary>参考答案</summary>

外键保证被引用的记录存在。拉黑、内容状态和可见范围都属于额外的业务判断。

</details>

### Q056 多对多关系什么时候适合显式中间表？

<details>
<summary>参考答案</summary>

当关系有自己的时间、状态或约束时。关注记录可以记录发生时间，也能按被关注者反向查询。

</details>

### Q057 昵称查重为什么要考虑排序规则？

<details>
<summary>参考答案</summary>

数据库比较字符串时可能忽略大小写或重音。产品判断与唯一索引若采用不同规则，预检查和写入结果会冲突。

</details>

### Q058 唯一索引允许多个 NULL 会造成什么误解？

<details>
<summary>参考答案</summary>

在 MySQL 中可空唯一列可能同时有多行 NULL。若业务要求每行都有唯一标识，还要限制非空。

</details>

### Q059 计数现场聚合和冗余字段怎么取舍？

<details>
<summary>参考答案</summary>

聚合避免双写漂移，读多时可能变贵。冗余字段让读取简洁，却要处理并发更新、删除和对账。

</details>

### Q060 删除动态时怎样考虑级联范围？

<details>
<summary>参考答案</summary>

先列出评论、点赞、收藏与图片引用。数据库关系和外部文件有不同生命周期，删行后还要考虑文件回收。

</details>

## 索引与执行计划

对照阅读 [chatapp/config/test_query_budget.py](../../../chatapp/config/test_query_budget.py) · [chatapp/discovery/models.py](../../../chatapp/discovery/models.py) · [docs/pitfalls/backend.md](../../../docs/pitfalls/backend.md)

### Q061 InnoDB 常用 B+ 树的原因是什么？

<details>
<summary>参考答案</summary>

内部节点可容纳很多分支，树高较低。叶子按键有序连接，适合从某个时间点开始连续读一页。

</details>

### Q062 聚簇索引与二级索引的叶子各存什么？

<details>
<summary>参考答案</summary>

典型 InnoDB 主键树的叶子包含行数据，二级索引叶子包含索引键和主键，后者可用于定位整行。

</details>

### Q063 什么是回表？

<details>
<summary>参考答案</summary>

二级索引查到主键后，再去聚簇索引读取缺失列。列表读取大段正文时，大量随机回表可能成为主要成本。

</details>

### Q064 怎样构造覆盖索引查询？

<details>
<summary>参考答案</summary>

只取索引已有的字段。例如查某用户收到喜欢的时间和记录 ID，可以核对目标、动作、时间、ID 的联合索引。

</details>

### Q065 联合索引的最左前缀如何影响滑卡查询？

<details>
<summary>参考答案</summary>

以 target 开头的索引适合按接收者查喜欢。只按 action 筛选通常无法直接定位一个连续的窄范围。

</details>

### Q066 为什么配对表还要给 user_b 建索引？

<details>
<summary>参考答案</summary>

按 user_a 开头的唯一键不擅长单独找右侧成员。查询某人的全部配对时要考虑用户处于两侧的情况。

</details>

### Q067 范围条件后的列就完全无用了吗？

<details>
<summary>参考答案</summary>

后续列仍可能用于索引条件下推、覆盖或部分排序。要区分缩小扫描区间与减少回表次数。

</details>

### Q068 EXPLAIN 里首先看哪些信息？

<details>
<summary>参考答案</summary>

看访问方式、实际选择的索引、估算行数和额外排序。再对照真实参数与运行数据，定位扫描放大。

</details>

### Q069 看到 Using filesort 就能断定磁盘很慢吗？

<details>
<summary>参考答案</summary>

它说明需要额外排序，数据可能在内存完成。结合排序规模和耗时再决定要不要加索引。

</details>

### Q070 索引越多查询就越快吗？

<details>
<summary>参考答案</summary>

每个索引占用空间并增加写维护成本。应按高频查询和数据分布选择，删除疑似冗余项前确认外键依赖。

</details>

## 事务与并发

对照阅读 [chatapp/discovery/friend_services.py](../../../chatapp/discovery/friend_services.py) · [chatapp/feed/models.py](../../../chatapp/feed/models.py)

### Q071 用同意好友申请解释 ACID 怎么说？

<details>
<summary>参考答案</summary>

状态变更和建关系应同成同败，结果满足约束，并发处理相互隔离，提交后按数据库持久化配置保存。

</details>

### Q072 脏读、不可重复读和幻读分别是什么？

<details>
<summary>参考答案</summary>

脏读看到未提交修改，不可重复读看到同一行内容变化，幻读看到同一范围内符合条件的行集合变化。

</details>

### Q073 读已提交和可重复读的快照有什么区别？

<details>
<summary>参考答案</summary>

InnoDB 普通一致性读在前者通常每条语句建立快照，后者在同一事务内通常复用首次一致性读的快照。

</details>

### Q074 MVCC 怎样减少读写冲突？

<details>
<summary>参考答案</summary>

一致性读根据可见性规则和历史版本还原快照。普通查询因此常能读旧值，写操作间仍需协调。

</details>

### Q075 为什么加锁读可能看到比普通 SELECT 更新的值？

<details>
<summary>参考答案</summary>

加锁读需要锁住待处理的当前记录，可等待其他事务提交后读取。普通快照读可能仍停留在旧版本。

</details>

### Q076 什么时候用 select_for_update？

<details>
<summary>参考答案</summary>

多个请求都要检查并修改同一申请状态时，在事务里锁定目标行，再判断是否仍可处理。

</details>

### Q077 为什么锁住查到的记录还可能重复创建？

<details>
<summary>参考答案</summary>

首次创建时可能没有现成目标行可锁，间隙锁行为又依赖索引和隔离级别。唯一约束才直接表达不可重复。

</details>

### Q078 两个用户同时互赞怎样降低死锁概率？

<details>
<summary>参考答案</summary>

按统一的账号顺序获取所需锁，缩短持锁时间。遇到死锁回滚时，有界重试整个可重入事务。

</details>

### Q079 嵌套 atomic 的内层退出算永久提交吗？

<details>
<summary>参考答案</summary>

通常只释放保存点。外层回滚仍会撤销内层结果，提交后回调也要等最外层成功提交。

</details>

### Q080 捕获 IntegrityError 后为何后续 SQL 可能失败？

<details>
<summary>参考答案</summary>

当前事务可能处于需要回滚的状态。把易冲突写入包在内层 atomic 外面捕获，待保存点回滚后再查。

</details>

## 查询集与聚合

对照阅读 [chatapp/moderation/services.py](../../../chatapp/moderation/services.py) · [chatapp/feed/services.py](../../../chatapp/feed/services.py) · [chatapp/discovery/services.py](../../../chatapp/discovery/services.py)

### Q081 QuerySet 的惰性求值有什么实际好处？

<details>
<summary>参考答案</summary>

可以逐步拼接权限、过滤和排序，直到迭代等操作才执行 SQL。构造时刻与真正读库时刻可能不同。

</details>

### Q082 只判断有无记录时一定先调 exists 吗？

<details>
<summary>参考答案</summary>

仅判断存在时它能提前结束。紧接着还要遍历全量结果时，额外探测反而可能多一次查询。

</details>

### Q083 select_related 和 prefetch_related 怎么选？

<details>
<summary>参考答案</summary>

前者用连接获取单值关系，后者分批查询后在 Python 关联，适合照片等一对多集合。

</details>

### Q084 为何预取了照片仍出现逐行 SQL？

<details>
<summary>参考答案</summary>

遍历时若又对关联管理器做新的过滤，原预取结果可能无法复用。按目标条件预取并直接读取结果。

</details>

### Q085 values_list 取 ID 有何优势？

<details>
<summary>参考答案</summary>

减少传输列和模型对象构造开销。随后若按每个 ID 逐个查详情又会抵消收益，应批量加载。

</details>

### Q086 同时统计点赞和评论为什么会算多？

<details>
<summary>参考答案</summary>

两组一对多连接会组合出多行。两赞三评可能拼成六行，可对各自主键去重计数或分别聚合。

</details>

### Q087 OuterRef 在相关子查询里指向谁？

<details>
<summary>参考答案</summary>

它引用外层当前行的字段。例如检查拉黑记录时，把候选人的用户 ID 作为内层匹配条件。

</details>

### Q088 双向拉黑为什么要分两次 exclude？

<details>
<summary>参考答案</summary>

一次传两个条件通常得到 NOT(A AND B)，单向拉黑仍会漏出。分别排除得到 NOT A AND NOT B。

</details>

### Q089 NOT IN 子查询含 NULL 会有什么陷阱？

<details>
<summary>参考答案</summary>

未匹配的比较可能变成未知，WHERE 会丢掉该行。用明确相关条件的 NOT EXISTS 可避免这类空值问题。

</details>

### Q090 用 F 表达式更新计数能解决什么？

<details>
<summary>参考答案</summary>

让数据库基于当前值计算新值，避免两个请求读同一旧值后互相覆盖。它仍不能识别业务重复提交。

</details>

## 分页与实战

对照阅读 [chatapp/config/cursor.py](../../../chatapp/config/cursor.py) · [chatapp/config/test_query_budget.py](../../../chatapp/config/test_query_budget.py)

### Q091 为什么深 offset 翻页越来越慢？

<details>
<summary>参考答案</summary>

数据库往往得先定位并跳过前面的许多行。游标配合合适的有序索引可以直接从边界附近开始查。

</details>

### Q092 第一页读完又新增一条动态，offset 会怎样？

<details>
<summary>参考答案</summary>

原有记录整体后移，第二页可能重复第一页末项。若头部删除一条，又可能漏过一条旧记录。

</details>

### Q093 游标为何同时保存时间和主键？

<details>
<summary>参考答案</summary>

多条动态可能拥有相同时间。主键打破平局，保证每一行在排序里都有确定的位置。

</details>

### Q094 时间和 ID 双降序时下一页条件怎么写？

<details>
<summary>参考答案</summary>

取时间更早的行，或时间相同且 ID 更小的行。两个条件取并集，并保持同样的双降序。

</details>

### Q095 上一页末项为同秒的 ID 8，剩下 9、7、6 该取谁？

<details>
<summary>参考答案</summary>

在 ID 降序且时间相同的前提下取 7 和 6。9 位于游标之前，8 自身也不能重复返回。

</details>

### Q096 如何少查一次总数判断还有下一页？

<details>
<summary>参考答案</summary>

尝试读取页大小加一条，多出的行只用于判断 has_more，游标取实际返回的最后一条。需要总数时仍要单独处理。

</details>

### Q097 游标编码成 base64url 的目的是什么？

<details>
<summary>参考答案</summary>

时间里可能有加号等查询串敏感字符。编码便于原样传输，服务端仍需校验格式并重新应用权限过滤。

</details>

### Q098 游标能保证跨页时看到同一个数据库快照吗？

<details>
<summary>参考答案</summary>

它只记录遍历边界。排序字段改变、旧记录删除或可见性改变仍会影响后续页，固定快照需要额外设计。

</details>

### Q099 如何用不同页大小发现 N+1？

<details>
<summary>参考答案</summary>

构造足够多且关联齐全的数据，分别请求小页和大页。若 SQL 数随行数线性增加，检查循环查询。

</details>

### Q100 SQL 条数不变但接口变慢怎么查？

<details>
<summary>参考答案</summary>

记录各条耗时和返回行数，检查执行计划、锁等待与序列化耗时。单条全表扫描也可能耗尽预算。

</details>
