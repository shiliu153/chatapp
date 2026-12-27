# Dart、Flutter 与 Riverpod · 面试题

[返回题库](README.md) · Q351–Q400 · 先口述，再展开答案核对。

## Dart 异步与类型

对照阅读 [app/lib/core/token_refresher.dart](../../../app/lib/core/token_refresher.dart) · [app/lib/features/chat/chat_controller.dart](../../../app/lib/features/chat/chat_controller.dart)

### Q351 final 和 const 的区别是什么？

<details>
<summary>参考答案</summary>

final 只要求变量赋值一次，值可以运行时计算。const 要求编译期常量，适用于固定时长等配置。

</details>

### Q352 final 修饰的列表还能追加消息吗？

<details>
<summary>参考答案</summary>

普通可变列表仍可追加，final 限制的是重新绑定。更新响应式状态时创建新列表更容易让监听者发现变化。

</details>

### Q353 Dart 的可空类型怎样帮助处理令牌缺失？

<details>
<summary>参考答案</summary>

String? 强制调用者考虑空值。读取后可显式进入未登录分支，避免在运行时用非空断言触发异常。

</details>

### Q354 sealed 类型适合表达登录状态的原因是什么？

<details>
<summary>参考答案</summary>

可枚举同一库内的直接子类型，配合穷尽式 switch 区分初始化、已登录和未登录，新增分支时便于发现遗漏。

</details>

### Q355 Future 和 Stream 怎样对应聊天业务？

<details>
<summary>参考答案</summary>

一次拉取历史最终得到一个结果，适合 Future。持续到达的新消息和回执包含多个事件，适合 Stream。

</details>

### Q356 await 会卡住整个 Flutter 界面吗？

<details>
<summary>参考答案</summary>

等待未完成的 Future 时会让出执行权。等待前后的同步大计算仍然占用当前 isolate，可能造成掉帧。

</details>

### Q357 Isolate 和普通异步任务有什么区别？

<details>
<summary>参考答案</summary>

不同 isolate 具有各自的执行环境并通过消息通信。普通异步任务可以仍在同一事件循环上执行，无法自动分摊重计算。

</details>

### Q358 Future.wait 适合并发加载哪些数据？

<details>
<summary>参考答案</summary>

彼此独立的资料和设置可以同时发起。若另一请求依赖前一步结果，就要保留依赖顺序，并考虑部分失败的展示。

</details>

### Q359 unawaited 是不是会自动处理异常？

<details>
<summary>参考答案</summary>

它只表达有意不等待该 Future。预加载等后台操作仍需在合适的位置捕获错误并决定是否提示。

</details>

### Q360 catch 后为什么使用 rethrow？

<details>
<summary>参考答案</summary>

控制器可先回滚乐观状态，再保留原始异常和堆栈向上抛出。页面负责提示，诊断仍能看到最初失败的位置。

</details>

## 组件树与路由

对照阅读 [app/lib/router.dart](../../../app/lib/router.dart) · [docs/pitfalls/frontend.md](../../../docs/pitfalls/frontend.md)

### Q361 Widget、Element、RenderObject 怎样分工？

<details>
<summary>参考答案</summary>

Widget 描述界面配置，Element 保存该配置在树中的位置及更新关系，RenderObject 负责布局、绘制等渲染工作。

</details>

### Q362 StatelessWidget 永远不会重建吗？

<details>
<summary>参考答案</summary>

父组件给出新配置或依赖的继承数据改变都可能触发重建。它自身没有配套的可变 State 对象。

</details>

### Q363 build 中直接发请求为什么容易重复加载？

<details>
<summary>参考答案</summary>

布局环境、父级和状态变化都可能导致再次构建。把取数交给有明确生命周期的控制器，build 根据结果描述界面。

</details>

### Q364 列表里的 Key 为什么要选稳定业务标识？

<details>
<summary>参考答案</summary>

删除或插入消息会移动索引。稳定标识帮助框架把原有状态保留给同一条消息，避免播放状态跟着位置走。

</details>

### Q365 Flutter 布局里约束如何传递？

<details>
<summary>参考答案</summary>

父节点向下给约束，子节点在范围内确定尺寸并向上返回，父节点决定位置。排查溢出要沿树追溯约束来源。

</details>

### Q366 Column 里直接放纵向 ListView 为什么容易报错？

<details>
<summary>参考答案</summary>

列表可能拿到无界的垂直空间。可以用 Expanded 分配父布局剩余高度，或合并为同一滚动区域。

</details>

### Q367 长聊天记录为什么适合按需构建列表？

<details>
<summary>参考答案</summary>

仅对视口附近的消息创建组件，可以减少首屏构建和布局成本。历史数据本身的内存占用仍需单独管理。

</details>

### Q368 跨 await 后为什么检查 context.mounted？

<details>
<summary>参考答案</summary>

等待期间用户可能已经返回，原构建位置失效。此时再导航或查找祖先会访问已经离开的组件。

</details>

### Q369 最后一条喜欢记录移除后配对弹层为何跳转失败？

<details>
<summary>参考答案</summary>

列表切成空态时行级 context 已失效。项目使用页面级上下文并提前取得路由对象，避免关闭弹层时再依赖被删的行。

</details>

### Q370 整张动态卡与内部头像为什么不能同时套 Hero？

<details>
<summary>参考答案</summary>

嵌套 Hero 会让过渡目标冲突。整卡过渡时让头像退出 Hero，返回列表后再恢复头像过渡。

</details>

## Riverpod 状态管理

对照阅读 [app/lib/features/discovery/discovery_controller.dart](../../../app/lib/features/discovery/discovery_controller.dart) · [app/lib/features/presence/presence_controller.dart](../../../app/lib/features/presence/presence_controller.dart) · [docs/pitfalls/frontend.md](../../../docs/pitfalls/frontend.md)

### Q371 Repository、Controller、Widget 怎样划分职责？

<details>
<summary>参考答案</summary>

Repository 负责网络和模型转换，Controller 编排异步操作与业务状态，Widget 渲染并传递交互意图。

</details>

### Q372 ref.watch 和 ref.read 分别适合什么时候用？

<details>
<summary>参考答案</summary>

需要随依赖变化重建时使用 watch。按钮事件里只想调用一次当前控制器方法时可用 read。

</details>

### Q373 ref.listen 比在 build 里直接弹提示好在哪里？

<details>
<summary>参考答案</summary>

监听器可以针对状态变化触发一次副作用。直接在构建时弹窗可能因其他依赖重建而重复执行。

</details>

### Q374 AsyncValue 怎样表达空列表与加载失败？

<details>
<summary>参考答案</summary>

成功但没有结果仍是 data，内容为空。加载中和失败分别显示进度与重试入口，不能把所有缺少数据的情况都当空态。

</details>

### Q375 AsyncNotifier 和 FutureProvider 怎么选？

<details>
<summary>参考答案</summary>

只读的异步查询适合 FutureProvider。滑卡列表还需要决定、回滚和续拉等方法，用 AsyncNotifier 集中管理更方便。

</details>

### Q376 什么时候需要主动 invalidate？

<details>
<summary>参考答案</summary>

其他页面成功修改了已缓存的数据，当前依赖关系又不会自动感知时。例如拉黑后需要刷新先前打开过的黑名单。

</details>

### Q377 聊天页 provider 为何要随页面释放？

<details>
<summary>参考答案</summary>

控制器订阅了实时消息并自动标记已读。页面退出后若订阅仍活着，未打开的消息也可能被提前读掉。

</details>

### Q378 family 参数为什么要有稳定的相等语义？

<details>
<summary>参考答案</summary>

参数决定 provider 实例的身份。会话可用稳定 peerId 隔离，若每次传新的非值相等对象，缓存可能不断分裂。

</details>

### Q379 项目为什么给部分加载逻辑关闭自动重试？

<details>
<summary>参考答案</summary>

页面已有手动重试或失败隐藏策略时，后台再次加载会改变错误界面和请求次数，也让测试时序难以预测。

</details>

### Q380 在线状态 track 为什么只登记用户而不同步写 state？

<details>
<summary>参考答案</summary>

页面可能在 build 中调用它。先合并各页面关注的账号，再异步刷新，避免在构建期间修改正在监听的状态。

</details>

## 网络与会话

对照阅读 [app/lib/core/auth_interceptor.dart](../../../app/lib/core/auth_interceptor.dart) · [app/lib/core/token_refresher.dart](../../../app/lib/core/token_refresher.dart) · [app/lib/core/token_storage.dart](../../../app/lib/core/token_storage.dart)

### Q381 Dio 拦截器如何让业务页面少关心登录？

<details>
<summary>参考答案</summary>

请求前统一附加 access，响应异常时集中判断是否可刷新和重放。页面主要处理业务成功或最终失败。

</details>

### Q382 刷新为什么使用单独的 Dio？

<details>
<summary>参考答案</summary>

刷新请求本身也可能返回 401。使用没有同一认证拦截器的实例可以避免递归刷新。

</details>

### Q383 多个请求同时 401 怎么只刷新一次？

<details>
<summary>参考答案</summary>

TokenRefresher 缓存正在进行的 Future，后续调用复用它。完成或失败后清空引用，下一轮才可重新发起。

</details>

### Q384 重放标记为什么要附在原请求上？

<details>
<summary>参考答案</summary>

为每个请求独立限制刷新重试次数。全局布尔值会让其他并发请求互相干扰，也难以分辨是否已重放。

</details>

### Q385 旧请求迟到的 40101 一定要清掉当前登录吗？

<details>
<summary>参考答案</summary>

先比较被拒请求携带的令牌和本地当前值。若本地已切换为新令牌，项目允许使用新值重试，避免误踢新会话。

</details>

### Q386 刷新遇到网络超时和凭证被拒应该一样处理吗？

<details>
<summary>参考答案</summary>

临时网络故障无法证明凭证已失效。明确的刷新鉴权失败才进入对应清理流程，网络异常应保留恢复机会。

</details>

### Q387 为什么令牌保存要同时考虑轮换后的 refresh？

<details>
<summary>参考答案</summary>

服务端可能已经使旧 refresh 失效。若只保存新 access，短时间内请求正常，下次续期却可能失败。

</details>

### Q388 换账号时为什么连他人资料缓存也要清？

<details>
<summary>参考答案</summary>

同一资料对不同登录者的可见性和关系字段不同。旧缓存可能显示上个用户的拉黑或关注结果。

</details>

### Q389 为什么会话清理不能仅绑定设置页退出按钮？

<details>
<summary>参考答案</summary>

令牌失效、同端被顶和主动退出都能结束会话。应在统一状态转换处清理，覆盖不经过按钮的路径。

</details>

### Q390 Android 模拟器里的本地图片为什么可能打不开？

<details>
<summary>参考答案</summary>

模拟器回环地址指向模拟器本身。即使 API 地址能访问宿主机，后端生成的媒体地址也要从模拟器视角单独验证。

</details>

## 交互与测试

对照阅读 [app/lib/features/chat/chat_controller.dart](../../../app/lib/features/chat/chat_controller.dart) · [app/lib/features/discovery/discovery_controller.dart](../../../app/lib/features/discovery/discovery_controller.dart) · [app/test/support/harness.dart](../../../app/test/support/harness.dart)

### Q391 乐观滑卡失败时怎样恢复界面？

<details>
<summary>参考答案</summary>

先移除卡片，失败时从最新状态取当前列表，把失败卡放回队首并提示。恢复整个旧快照可能丢掉期间的新操作。

</details>

### Q392 滑卡续拉为什么会拿到当前已有的候选？

<details>
<summary>参考答案</summary>

服务端只能排除已提交的滑卡，本地尚未划走的卡还符合资格。合并续拉结果时按 userId 去重。

</details>

### Q393 为什么卡片快用完时提前加载下一批？

<details>
<summary>参考答案</summary>

让用户继续操作剩余卡片的时间覆盖网络等待。需要加载中标记避免多次触发相同续拉。

</details>

### Q394 临时筛选为什么留在内存里？

<details>
<summary>参考答案</summary>

它表达当前浏览意图，切换标签页时可以保留，但不应自动覆盖长期偏好。控制器监听筛选变化重新加载。

</details>

### Q395 点击照片区域无法拖卡应检查什么？

<details>
<summary>参考答案</summary>

检查手势命中区域以及子组件是否命中。项目为顶层拖拽设置不透明命中行为，使卡片照片区域也能接收手势。

</details>

### Q396 聊天页如何避免把其他人的消息加进当前列表？

<details>
<summary>参考答案</summary>

订阅全局事件后核对消息所属 peerId，匹配才追加并触发阅读处理。离开时取消订阅。

</details>

### Q397 正在输入为什么发送侧和接收侧都需要定时器？

<details>
<summary>参考答案</summary>

发送侧限制事件频率，接收侧在一段时间没有新帧时隐藏提示，避免对方断线后一直显示输入中。

</details>

### Q398 语音转码结果回来时聊天页已经销毁怎么办？

<details>
<summary>参考答案</summary>

释放时标记控制器状态并停止可取消的工作，异步结果返回后检查生命周期，避免再写状态。

</details>

### Q399 Widget 测试为什么用真实 provider 搭配假网络？

<details>
<summary>参考答案</summary>

既能覆盖实际状态转换和页面响应，又能精确控制失败、延迟及返回数据，无需依赖外部服务。

</details>

### Q400 如何复现最后一行回喜欢后无法去聊天的回归？

<details>
<summary>参考答案</summary>

准备仅一行的列表，模拟回喜欢配对成功，待列表切到空态后点弹层的去聊天，断言目标会话页面真正出现。

</details>
