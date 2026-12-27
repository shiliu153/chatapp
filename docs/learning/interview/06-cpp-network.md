# C++、操作系统与网络 · 面试题

[返回题库](README.md) · Q251–Q300 · 先口述，再展开答案核对。

## 对象生命周期

对照阅读 [imserver/src/store/mysql_pool.h](../../../imserver/src/store/mysql_pool.h) · [imserver/src/net/ws_server.cpp](../../../imserver/src/net/ws_server.cpp)

### Q251 RAII 怎样防止数据库连接泄漏？

<details>
<summary>参考答案</summary>

把归还连接的责任交给租约对象的析构函数。作用域结束或异常展开时，租约自动把资源交回连接池。

</details>

### Q252 连接租约为什么禁止复制却允许移动？

<details>
<summary>参考答案</summary>

复制可能让两个对象归还同一条连接。移动把归还责任交给新对象，并使原对象不再持有该连接。

</details>

### Q253 std::move 本身会搬走对象吗？

<details>
<summary>参考答案</summary>

它把表达式转换成可用于移动的值类别。实际是否转移资源取决于后续调用的构造或赋值操作。

</details>

### Q254 unique_ptr 和 shared_ptr 怎么选？

<details>
<summary>参考答案</summary>

唯一所有者可用前者表达独占责任。多个异步操作都需要延长会话生命时，共享所有权更合适。

</details>

### Q255 注册表为什么保存 weak_ptr？

<details>
<summary>参考答案</summary>

在线索引只需找到仍活着的连接。弱引用不会仅因为注册表中还有记录，就让无人使用的会话一直存活。

</details>

### Q256 怎样正确使用弱引用取得连接？

<details>
<summary>参考答案</summary>

调用 lock 获取临时强引用并判断是否成功。先检查 expired 再访问会在两步之间留下对象销毁的窗口。

</details>

### Q257 异步回调为什么常捕获 shared_from_this 的结果？

<details>
<summary>参考答案</summary>

回调执行时原发起函数早已返回，强引用能让会话存活到回调结束。只捕获裸 this 没有这种保证。

</details>

### Q258 为什么不在普通构造函数里直接 shared_from_this？

<details>
<summary>参考答案</summary>

对象构造期间共享所有权通常还没建立。可先通过 make_shared 创建对象，再调用启动方法注册异步操作。

</details>

### Q259 string_view 当异步参数有什么风险？

<details>
<summary>参考答案</summary>

它只描述一段字符内存。若底层字符串先销毁或重新分配，回调读取的视图会悬空，跨生命周期应保存拥有数据的副本。

</details>

### Q260 异步写入能否直接传临时字符串的缓冲区？

<details>
<summary>参考答案</summary>

缓冲区通常得活到写完成。项目把待写帧保存在 outbox 中，完成后才移除相应元素。

</details>

## 线程与同步

对照阅读 [imserver/src/main.cpp](../../../imserver/src/main.cpp) · [imserver/src/service/session_registry.cpp](../../../imserver/src/service/session_registry.cpp) · [imserver/src/store/mysql_pool.cpp](../../../imserver/src/store/mysql_pool.cpp)

### Q261 进程和线程在资源共享上有何差别？

<details>
<summary>参考答案</summary>

进程通常各有独立地址空间。线程共享进程内存和许多资源，同时各有栈与执行上下文。

</details>

### Q262 为什么线程多了吞吐量可能下降？

<details>
<summary>参考答案</summary>

调度切换、缓存失效和锁竞争都会增加成本。数据库连接数量固定时，更多线程还可能只是排队。

</details>

### Q263 什么是数据竞争？

<details>
<summary>参考答案</summary>

两个线程缺少同步地访问同一内存位置，至少一方写且不是全部采用适当原子操作时，C++ 程序可能出现未定义行为。

</details>

### Q264 互斥量为什么常配合 lock_guard？

<details>
<summary>参考答案</summary>

构造时加锁，离开作用域时解锁。提前返回和抛异常都不容易遗漏释放步骤。

</details>

### Q265 unique_lock 比 lock_guard 多解决什么？

<details>
<summary>参考答案</summary>

允许显式解锁、重新加锁和移动所有权，适合条件变量等待以及需要缩小临界区的逻辑。

</details>

### Q266 条件变量为什么要配合谓词等待？

<details>
<summary>参考答案</summary>

线程可能被虚假唤醒，其他线程也可能先取走资源。重新持锁后要再次确认空闲连接确实可用。

</details>

### Q267 原子计数器能替代整个在线表的锁吗？

<details>
<summary>参考答案</summary>

单个计数更新可以原子化，查找账号、替换某端、移除空账号涉及多个相关状态，仍要协调。

</details>

### Q268 为什么不宜拿着注册表锁做网络写入？

<details>
<summary>参考答案</summary>

慢连接会拖住其他用户的注册和查询。可在锁内取得必要引用，释放锁后再投递写入操作。

</details>

### Q269 死锁和饥饿的表现有什么区别？

<details>
<summary>参考答案</summary>

死锁中相关执行单元彼此等待无法前进。饥饿时系统整体仍在运行，某个请求却长期拿不到资源。

</details>

### Q270 墙钟和单调时钟怎样选？

<details>
<summary>参考答案</summary>

记录消息时间或判断绝对过期点需要可对齐的墙钟。测量一次操作的耗时宜用单调时钟，降低校时干扰。

</details>

## 异步 I/O

对照阅读 [imserver/src/net/ws_server.cpp](../../../imserver/src/net/ws_server.cpp) · [imserver/src/main.cpp](../../../imserver/src/main.cpp)

### Q271 同步阻塞与异步完成的控制流差在哪？

<details>
<summary>参考答案</summary>

阻塞调用等待结果再继续。异步发起后先返回，由完成回调处理数据或错误，一个线程能服务许多等待中的连接。

</details>

### Q272 I/O 多路复用解决了什么？

<details>
<summary>参考答案</summary>

让线程集中等待多个描述符的就绪事件，减少逐个阻塞等待的开销。就绪后仍要处理读写结果和失败。

</details>

### Q273 水平触发和边缘触发怎样理解？

<details>
<summary>参考答案</summary>

水平触发在就绪条件持续满足时可反复通知。边缘触发主要提示状态变化，通常要配合非阻塞读写直到暂时无法推进。

</details>

### Q274 io_context 和运行它的线程是什么关系？

<details>
<summary>参考答案</summary>

io_context 组织异步操作及其处理函数，调用 run 的线程负责执行可运行的处理函数。多个线程可以共同驱动。

</details>

### Q275 Asio 的 strand 保证什么？

<details>
<summary>参考答案</summary>

经同一 strand 调度的处理函数不会并发执行。具体执行线程仍可变化，其他路径直接访问共享对象仍需同步。

</details>

### Q276 不同连接各有 strand，为什么注册表还需要同步？

<details>
<summary>参考答案</summary>

连接内部串行化只覆盖该连接。来自不同连接的处理函数可能同时修改同一个账号的在线记录。

</details>

### Q277 为什么把数据库任务投到独立线程池？

<details>
<summary>参考答案</summary>

阻塞 SQL 会占用执行线程。隔离后网络线程可以继续处理其他连接的收发，但数据库排队时间仍需监控。

</details>

### Q278 数据库线程池与连接池如何配合？

<details>
<summary>参考答案</summary>

线程数限制同时执行的工作，连接数限制实际数据库访问。大量线程争抢少量连接时，等待会转移到连接池。

</details>

### Q279 任务在线程池里结束后为什么还要 post 回会话执行器？

<details>
<summary>参考答案</summary>

让出站队列和关闭状态在相同串行上下文中修改，避免数据库线程直接与写完成回调争用状态。

</details>

### Q280 服务关闭时为什么要等待工作线程结束？

<details>
<summary>参考答案</summary>

仍运行的任务可能访问连接池、注册表或服务对象。应停止接收新工作，处理未完成任务，再释放它们依赖的资源。

</details>

## TCP 与 WebSocket

对照阅读 [imserver/src/net/ws_server.h](../../../imserver/src/net/ws_server.h) · [imserver/tests/fixtures/ws/README.md](../../../imserver/tests/fixtures/ws/README.md)

### Q281 TCP 和 UDP 的交付模型有什么不同？

<details>
<summary>参考答案</summary>

TCP 提供有序字节流并处理重传。UDP 保留数据报边界，丢失、重复和乱序处理由上层根据需要承担。

</details>

### Q282 TCP 三次握手在确认什么？

<details>
<summary>参考答案</summary>

双方交换并确认初始序列号，让两端都知道对方能接收自己的序列空间，随后才开始正常传输。

</details>

### Q283 为什么 TCP 两次 send 不保证对应两次 recv？

<details>
<summary>参考答案</summary>

TCP 只维护字节顺序。发送内容可能被拆开或合并读取，接收端需要长度、分隔符或上层协议确定边界。

</details>

### Q284 TCP 流量控制和拥塞控制各保护谁？

<details>
<summary>参考答案</summary>

流量控制依据接收端可用窗口约束发送量。拥塞控制根据网络状况调节在途数据，减轻路径拥塞。

</details>

### Q285 TCP 已有重传，聊天为什么仍可能显示发送失败？

<details>
<summary>参考答案</summary>

连接可能中途断开，服务端也可能拒绝内容或落库失败。传输层无法证明应用已接受并保存消息。

</details>

### Q286 TCP 半关闭是什么意思？

<details>
<summary>参考答案</summary>

一方可以结束自己的发送方向，同时继续接收对方剩余数据。双方发送方向各自结束，因此关闭过程可能分多步完成。

</details>

### Q287 TIME_WAIT 为什么有存在价值？

<details>
<summary>参考答案</summary>

保留连接状态便于对迟到的结束报文再次确认，也给旧报文留出消退时间，减少对后续连接的干扰。

</details>

### Q288 经典 WebSocket 如何从 HTTP 建立？

<details>
<summary>参考答案</summary>

客户端通过 HTTP/1.1 发送升级请求，服务端接受后返回 101，随后同一连接承载双向 WebSocket 数据。

</details>

### Q289 WebSocket 帧与项目里的消息帧是一回事吗？

<details>
<summary>参考答案</summary>

底层帧可以分片组成一条 WebSocket 消息。项目还在消息内容里定义 JSON 类型、版本和业务数据。

</details>

### Q290 已有 TCP 保活为什么还需要业务心跳？

<details>
<summary>参考答案</summary>

业务心跳可以按产品需要更快判断应用链路是否响应，并发现底层连接仍在而应用已卡住的情况。

</details>

## 连接治理

对照阅读 [imserver/src/net/ws_server.cpp](../../../imserver/src/net/ws_server.cpp) · [imserver/src/service/session_registry.h](../../../imserver/src/service/session_registry.h) · [imserver/src/store/mysql_pool.cpp](../../../imserver/src/store/mysql_pool.cpp)

### Q291 为什么限制接收消息大小？

<details>
<summary>参考答案</summary>

在解析前限制单条输入占用，减少超大消息对内存和事件循环的冲击。还需分别考虑业务文本或媒体字段限制。

</details>

### Q292 慢客户端为什么会拖垮服务端内存？

<details>
<summary>参考答案</summary>

产生下行帧的速度持续高于套接字写出速度，差额积压在每条连接的发送队列里。

</details>

### Q293 背压是什么意思？

<details>
<summary>参考答案</summary>

下游消费跟不上时，把压力反馈给上游以限制继续产生或积压数据。可采用限速、暂停读取或结束过慢的连接。

</details>

### Q294 为什么同时监测待发帧数量和字节数？

<details>
<summary>参考答案</summary>

大量短帧会消耗队列管理成本，少量巨帧也会耗尽内存。好巧的 outbox 超阈值后会安排关闭。

</details>

### Q295 同一连接为什么只保留一个进行中的写操作？

<details>
<summary>参考答案</summary>

避免并发写入破坏帧顺序和缓冲区生命周期。writing_ 负责防止重复启动，完成后继续处理队首。

</details>

### Q296 旧连接迟到的注销如何避免误删新连接？

<details>
<summary>参考答案</summary>

除账号和端类型外，还比对注册表当前指向的会话实例。只有仍是退出的那条连接时才删除。

</details>

### Q297 App 和 Web 同时在线应算几人几连接？

<details>
<summary>参考答案</summary>

对同一账号而言是一个在线账号、两条连接。估算用户覆盖看账号数，估算文件描述符压力看连接数。

</details>

### Q298 连接数不高却无法接入新用户应查什么？

<details>
<summary>参考答案</summary>

检查进程文件描述符、监听队列、代理限制和握手错误，再区分 TCP 建连、HTTP 升级和业务鉴权失败。

</details>

### Q299 为什么连接池需要探测空闲 MySQL 连接？

<details>
<summary>参考答案</summary>

数据库可能已回收长期空闲连接。借出前按闲置时间检查存活，可减少首次查询命中失效连接的情况。

</details>

### Q300 增加网络线程前怎样判定瓶颈？

<details>
<summary>参考答案</summary>

同时观察事件处理延迟、CPU、数据库排队和发送积压。若慢在 SQL 或客户端带宽，增加网络线程很难改善。

</details>
