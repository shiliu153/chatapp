# Vue、TypeScript 与浏览器 · 面试题

[返回题库](README.md) · Q401–Q450 · 先口述，再展开答案核对。

## JavaScript 与 TypeScript

对照阅读 [web/src/api/http.ts](../../../web/src/api/http.ts) · [web/src/im/types.ts](../../../web/src/im/types.ts)

### Q401 let 和 const 都有块级作用域，选择依据是什么？

<details>
<summary>参考答案</summary>

绑定不需要重新赋值时使用 const，计数或替换引用时用 let。const 绑定的对象仍可能被修改。

</details>

### Q402 箭头函数和普通函数的 this 从哪里来？

<details>
<summary>参考答案</summary>

箭头函数捕获外层 this，普通函数通常由调用方式决定。将对象方法作为回调传递时要确认接收者是否保留。

</details>

### Q403 展开运算符复制消息数组后能直接改内部对象吗？

<details>
<summary>参考答案</summary>

新旧数组仍共享对象引用。若旧状态要保留作快照，还需复制被修改的消息对象。

</details>

### Q404 事件循环为什么会先处理 Promise 回调再运行零延时定时器？

<details>
<summary>参考答案</summary>

当前同步任务结束后会先清空已排队的微任务，已决 Promise 的回调属于微任务，定时器回调需要后续任务机会。

</details>

### Q405 连续创建微任务为什么可能让动画不流畅？

<details>
<summary>参考答案</summary>

微任务队列不断补充会推迟浏览器处理下一轮任务和绘制的机会。大批量消息合并可拆分工作并适时让出主线程。

</details>

### Q406 防抖和节流分别适合哪里？

<details>
<summary>参考答案</summary>

搜索输入等用户停顿后再查可用防抖。持续滚动或正在输入提示需要周期性响应，可用节流。

</details>

### Q407 Promise.all 和 allSettled 的失败处理有何差别？

<details>
<summary>参考答案</summary>

all 会在任一输入拒绝时拒绝，其他任务未必取消。allSettled 等待全部结束并保留各自结果。

</details>

### Q408 unknown 和 any 处理服务端错误有什么差异？

<details>
<summary>参考答案</summary>

unknown 要求先收窄类型再访问字段，any 会绕开许多检查。网络边界可先判断对象形状再读取错误码。

</details>

### Q409 为什么 TypeScript 的 as 不能验证网络数据？

<details>
<summary>参考答案</summary>

类型断言只影响静态检查。运行时仍可能收到缺字段或错误类型，关键数据需要显式解析和校验。

</details>

### Q410 联合类型如何减少聊天消息分支错误？

<details>
<summary>参考答案</summary>

让每个消息变体带可区分的 kind，并声明相应负载。按 kind 分支后可访问对应字段，用穷尽检查提醒遗漏。

</details>

## Vue 响应式

对照阅读 [web/src/stores/chat.ts](../../../web/src/stores/chat.ts) · [web/src/stores/discovery.ts](../../../web/src/stores/discovery.ts)

### Q411 ref 和 reactive 怎样选择？

<details>
<summary>参考答案</summary>

ref 适合基础值和需要整体替换的对象，脚本中通过 value 访问。reactive 返回代理，适合围绕稳定对象修改属性。

</details>

### Q412 为什么解构响应式对象可能失去更新？

<details>
<summary>参考答案</summary>

把基础类型属性直接赋给局部变量只得到当前值。需要保持关联时用 toRefs，Pinia 状态可用 storeToRefs。

</details>

### Q413 computed 比模板里反复调用函数好在哪里？

<details>
<summary>参考答案</summary>

计算属性会跟踪响应式依赖并缓存结果。聊天未读总数可由会话列表派生，避免手动维护两份可变状态。

</details>

### Q414 computed 里读取 Date.now 能自动倒计时吗？

<details>
<summary>参考答案</summary>

时间流逝本身不会触发 Vue 响应式更新。需要定时更新响应式时间值，并在不再使用时停掉计时器。

</details>

### Q415 watch 和 watchEffect 的依赖来源有什么不同？

<details>
<summary>参考答案</summary>

watch 明确指定来源，方便比较新旧值。watchEffect 跟踪执行时同步读取的响应式依赖，异步等待后读取的值需特别注意。

</details>

### Q416 为什么追加消息后立即测量列表高度不准？

<details>
<summary>参考答案</summary>

Vue 会批量调度 DOM 更新。修改状态后等 nextTick 再读取布局，图片异步加载还可能需要另行处理。

</details>

### Q417 v-if 与 v-show 如何影响录音组件？

<details>
<summary>参考答案</summary>

v-if 可能销毁并重建组件，v-show 只是切换显示。仅把面板隐藏时，不能依赖卸载钩子自动结束录音。

</details>

### Q418 为什么聊天气泡不宜以数组下标作为 key？

<details>
<summary>参考答案</summary>

向前插入历史会改变后续下标。稳定的消息身份能让组件内部音频或选择状态继续对应原消息。

</details>

### Q419 子组件为何通常通过事件请求修改父级数据？

<details>
<summary>参考答案</summary>

父级拥有业务状态，子组件表达用户意图。这样提交、回滚和错误提示都有清晰的处理位置。

</details>

### Q420 多个不同组件需要相同的有状态逻辑怎么办？

<details>
<summary>参考答案</summary>

可抽成组合式函数，由参数注入差异。要区分每次调用独立持有状态，还是所有页面共享一个 store。

</details>

## Pinia 与路由

对照阅读 [web/src/stores/chat.ts](../../../web/src/stores/chat.ts) · [web/src/stores/discovery.ts](../../../web/src/stores/discovery.ts) · [web/src/router/index.ts](../../../web/src/router/index.ts)

### Q421 为什么页面通过 store 发起业务动作？

<details>
<summary>参考答案</summary>

store 集中处理取数、缓存、并发和失败恢复。多个入口操作同一会话时可共享结果，页面只处理交互。

</details>

### Q422 Pinia setup store 中 ref、computed 和函数如何对应职责？

<details>
<summary>参考答案</summary>

返回的 ref 表达可变状态，computed 表达派生值，函数作为动作编排更新。例如根据候选列表和索引计算当前卡片。

</details>

### Q423 聊天 store 为什么只取一次 IM 客户端？

<details>
<summary>参考答案</summary>

让全应用复用连接与事件入口，减少路由切换重复建连和订阅。换号时仍要显式清理上一会话。

</details>

### Q424 为什么聊天能力位要变成响应式状态？

<details>
<summary>参考答案</summary>

初始化前普通 getter 可能返回全关的默认值。初始化完成后更新响应式能力，图片和搜索入口才会重新渲染。

</details>

### Q425 Web 收到同一消息的多个版本怎样合并？

<details>
<summary>参考答案</summary>

mergeMessages 按 msgId 建 Map，后到记录覆盖同 ID 的旧值，再按 timestamp 排序。时间相同时还需留意稳定顺序。

</details>

### Q426 聊天状态为什么要区分 reconnecting 和 inactive？

<details>
<summary>参考答案</summary>

前者表示连接有机会自动恢复，后者可能由同端替换触发，应停止自动争抢连接并提供相应提示。

</details>

### Q427 滑卡撤销按钮仍亮着，为什么服务器会拒绝？

<details>
<summary>参考答案</summary>

客户端从收到响应开始计时，服务端依据实际滑卡记录判断。网络耗时或关系变化都可能让本地估计失准。

</details>

### Q428 额度恢复为什么优先听 Retry-After？

<details>
<summary>参考答案</summary>

服务端知道实际限制窗口。项目在缺少该值时才估算上海时区的次日边界，避免按浏览器本地午夜错误恢复。

</details>

### Q429 路由守卫为什么先等待 session.restore？

<details>
<summary>参考答案</summary>

页面刷新时内存状态尚未恢复。过早判定未登录会错误跳转，甚至让登录页和目标页来回切换。

</details>

### Q430 怎样避免重封禁用户的无限重定向？

<details>
<summary>参考答案</summary>

当目标已是封禁页时停止重定向，并明确公开路由的处理顺序。服务端仍按自身权限规则处理实际请求。

</details>

## 浏览器与请求

对照阅读 [web/src/api/http.ts](../../../web/src/api/http.ts) · [web/src/api/token-store.ts](../../../web/src/api/token-store.ts) · [web/src/api/idempotency.ts](../../../web/src/api/idempotency.ts)

### Q431 刷新网页后 access 去哪里了？

<details>
<summary>参考答案</summary>

项目只把 access 保存在内存，整页刷新后旧值消失。恢复会话时通过浏览器携带的 refresh Cookie 换取新值。

</details>

### Q432 localStorage 中有 userId 就能认为已登录吗？

<details>
<summary>参考答案</summary>

它只能提示过去使用的账号。恢复成功需要服务端认可当前凭证，过期或撤销时要回到未登录状态。

</details>

### Q433 HttpOnly Cookie 在当前刷新流程里起什么作用？

<details>
<summary>参考答案</summary>

脚本无需读取 refresh 内容，浏览器按 Cookie 规则随请求携带。服务端通过 Set-Cookie 更新轮换结果。

</details>

### Q434 同源判断通常比较哪些部分？

<details>
<summary>参考答案</summary>

协议、主机和端口都需要匹配。开发页面与 API 只要端口不同也属于跨源，开发代理可以统一浏览器看到的地址。

</details>

### Q435 为什么跨源请求带 X-Client 可能多一次 OPTIONS？

<details>
<summary>参考答案</summary>

自定义请求头通常触发 CORS 预检。浏览器先询问目标是否允许该来源、方法和头部，再决定是否发送实际请求。

</details>

### Q436 withCredentials 能单独保证跨源 Cookie 生效吗？

<details>
<summary>参考答案</summary>

还要满足浏览器 Cookie 策略、作用域及服务端跨源响应配置。排查时要检查请求实际携带的内容。

</details>

### Q437 前端环境变量为什么不能存长期私密配置？

<details>
<summary>参考答案</summary>

用于客户端构建的值可能直接进入浏览器下载的资源。项目中的演示登录配置应按可见信息评估其使用范围。

</details>

### Q438 并发刷新用共享 Promise 有什么作用域限制？

<details>
<summary>参考答案</summary>

同一页面模块中的请求可共用一次刷新，不同标签页通常拥有各自内存。多页竞争还需服务端处理。

</details>

### Q439 401 后重放文件上传应保留什么、重建什么？

<details>
<summary>参考答案</summary>

保留同次上传的幂等标识和原始文件，使用 rebuildBody 创建新的 FormData，并更新访问令牌。

</details>

### Q440 怎样区分请求超时与服务端返回的业务失败？

<details>
<summary>参考答案</summary>

先看是否收到 HTTP 响应，有响应再解析 status、业务码和请求标识。无响应时保留网络异常与结果未知的语义。

</details>

## 实时连接与录音

对照阅读 [web/src/im/self/transport.ts](../../../web/src/im/self/transport.ts) · [web/src/features/chat/useVoiceRecorder.ts](../../../web/src/features/chat/useVoiceRecorder.ts) · [web/src/stores/chat.ts](../../../web/src/stores/chat.ts)

### Q441 浏览器 WebSocket 的 onerror 和 onclose 应怎样配合？

<details>
<summary>参考答案</summary>

握手前出错让建立连接的 Promise 失败，已建立后的断开统一走关闭通知，避免一次异常触发两套恢复流程。

</details>

### Q442 为什么关闭码 1000 也要更新连接状态？

<details>
<summary>参考答案</summary>

服务端可能因空闲而正常结束连接。协议层正常关闭后通道同样不可用，继续显示 ready 会误导用户。

</details>

### Q443 主动退出登录时为什么抑制断线回调？

<details>
<summary>参考答案</summary>

本端明确关闭连接时无需重连。传输层记录 closedByUs，让退出不被识别成网络故障。

</details>

### Q444 WebSocket 的 open 事件触发后就能把发送按钮放开吗？

<details>
<summary>参考答案</summary>

还要等待项目的 auth_ok 和相关能力初始化。底层通道打开时业务账号可能尚未绑定完成。

</details>

### Q445 录音为何单独设置 requesting 状态？

<details>
<summary>参考答案</summary>

申请麦克风权限是异步操作，期间用户可能取消或再次点击。独立状态可阻止重复启动并识别过期结果。

</details>

### Q446 用户在权限对话框期间离开页面如何处理？

<details>
<summary>参考答案</summary>

标记此次录音已取消。权限稍后返回成功时也要释放得到的媒体轨道，避免后台继续采集或自动发送。

</details>

### Q447 为什么聊天语音和资料语音共用一个组合式函数？

<details>
<summary>参考答案</summary>

两者共享申请、录制、停止和清理流程。时长上限和发送回调作为参数，减少两套状态机维护成本。

</details>

### Q448 录音太短和录音到上限分别怎样处理？

<details>
<summary>参考答案</summary>

项目对不足最短时长的片段提示并放弃发送，到最大时长则自动停止并进入发送流程。离开页面只取消。

</details>

### Q449 刷新后语音重发为什么可能找不到原文件？

<details>
<summary>参考答案</summary>

待重试文件保存在当前页面内存里，整页刷新会丢失引用。消息占位还在也要允许用户重新录制或选择文件。

</details>

### Q450 如何稳定测试断线后 UI 不再显示 ready？

<details>
<summary>参考答案</summary>

注入假传输层，模拟成功连接和服务端关闭，断言状态变化及重连次数。另测主动关闭不会触发重连。

</details>
