# 从点「喜欢」到消息已读，读懂 chat_app 全栈

假设你在手机上喜欢了小林，小林在电脑上也喜欢了你。你们看见配对提示，你发了一句「你好」，过了一会儿，气泡旁显示「已读」。学完这份指南，你应该能画出这段经历背后的调用过程，找到每次状态变化的代码，并用测试解释其中一次失败。

## 第一课 · 现在就能做的 30 分钟实验

只需要编辑器和 Git。在仓库根目录打开 PowerShell，执行下面的只读搜索。也可以在 PyCharm 里用 `Ctrl+Shift+F` 搜索同样的名字。

```powershell
git grep -n -F 'path("swipe"' -- chatapp/discovery/urls.py
git grep -n -F 'def swipe(' -- chatapp/discovery/views.py
git grep -n -F '/discovery/swipe' -- app/lib/features/discovery/discovery_repository.dart web/src/api/discovery.ts
git grep -n -F 'test_mutual_like_creates_one_match' -- chatapp/discovery/tests.py
```

**前 5 分钟，先猜结果。** 你是账号 7，小林是账号 9。下面是你发出的请求。假设双方资料完整、可互相访问、还有喜欢额度。只看这段请求，能确定配对成功吗？

```http
POST /api/v1/discovery/swipe
Content-Type: application/json
Authorization: Bearer <练习占位符>

{"target_user_id": 9, "action": "like"}
```

**接下来 15 分钟，验证猜想。** 打开 [滑卡测试](../../chatapp/discovery/tests.py)，先看 `test_like_creates_swipe`，再看 `test_mutual_like_creates_one_match`。后一个测试开头多写了一条 `Swipe`。把其中的 `swiper` 翻译成「谁点了喜欢」，`target` 翻译成「喜欢谁」。回到 [swipe 视图](../../chatapp/discovery/views.py)，找到 `swiper=target, target=me`，读出它在问什么。

**最后 10 分钟，合上代码填表。** 假设没有共同标签，从空库里的两个测试账号开始，按顺序执行。先用纸盖住后三列。

| 操作 | 响应中的 `matched` | 累计 Swipe 行数 | 累计 Match 行数 |
|---|---|---|---|
| 7 喜欢 9 | false | 1 | 0 |
| 9 喜欢 7 | true | 2 | 1 |
| 9 因网络超时重试刚才的请求 | true | 2 | 1 |

第一步就已经成功记录了一次喜欢，所以 HTTP 200 和 `matched: false` 可以同时成立。第二步能查到反向的喜欢。第三步复用已有记录，这就是本例中的**幂等**。再看 `test_mutual_like_after_match_does_not_resend_notice`，找出重复请求为什么不会再发一轮配对通知。

## 先认清谁管什么

```text
Flutter App 或 Vue 网页
  │
  ├─ HTTP /api/v1/discovery/swipe → Django + DRF → MySQL 业务库
  │                                    │             Swipe、Match
  │                                    └─ 事务提交后 → Redis 队列 → Celery worker
  │                                                                   │
  │                                                       签名内部 HTTP 请求
  │                                                                   ↓
  ├─ WebSocket /im/ws ──────────────→ C++ imserver ←────────────────────┘
  └─ HTTP /im/api/messages ─────────→       │
                                           └─ MySQL 消息库，保存配对镜像、消息和已读位置
```

网页和 App 都能发起上面的请求。HTTP 适合一次请求拿一次结果，WebSocket 保持连接，服务端能主动发来新消息。客户端用 Django 接口获取 IM 凭证，再连接 imserver。聊天历史也有 HTTP 入口，看到 HTTP 要先看路径才能判断服务。

**遇到问题先分清三个时刻。** `matched` 为真表示业务配对成立。发送方收到 `ack` 表示 IM 服务已确认这次发送。对方的已读位置推进到这条消息，才有显示已读的依据。每一步都能单独观察。

## 学习节奏

下面按每周约 5 小时、持续 10 周安排。每次用 10 分钟预测结果，30 分钟跟代码，20 分钟做实验。时间少就把一周拆开，能当场解释最后一列再往下走。

| 周次 | 重点 | 这一周做出来的东西 |
|---|---|---|
| 1 | Git、Python、HTTP、Django 路由 | 一张从 URL 到 JSON 的调用图 |
| 2 | DRF、JWT、账号与资料 | App 和 Web 同时登录的时间线 |
| 3 | MySQL、ORM、索引与事务 | 第一课的表格，加上约束和异常分支 |
| 4 | Redis、Celery、跨服务同步 | 一份「已配对却暂时不能聊」的排查顺序 |
| 5 | Dart、Flutter、Riverpod、Dio | 滑卡成功和失败的 App 状态图 |
| 6 | HTML、CSS、TypeScript、Vue、Pinia | 同一操作在网页和 App 上的差异表 |
| 7 | C++20、CMake、异步网络编程 | 从收到一帧到写库并确认的调用图 |
| 8 | WebSocket、重试、历史、已读 | 一张带消息编号的双端时序图 |
| 9 | 广场、媒体、机器人、运营后台 | 独立追踪一个新功能，写出失败时用户看到什么 |
| 10 | 自动化测试、容器、CI、可观测性 | 用一条测试证明自己的判断，完成文末综合题 |

后端已有[通读总纲](backend-reading-path.md)和[逐课指导书](backend-guide/README.md)。第 1 周配 P00–P03，第 2 周配 P04–P07，第 3 周配 P08，第 4 周配 P09–P10，第 9 周配 P11–P14。精读所有分册需要额外时间。分册已按当前代码复核，但代码会继续演进：行号对不上时按函数名定位，用[当前接口分册](../api/README.md)和测试核对。后端阅读进度继续记在原总纲里。

## 第 1 周 · 一次请求如何得到响应

先会读 Python 的函数、字典、条件、异常和装饰器。把 `@api_view` 理解为给函数加上处理 HTTP 请求的能力。Django 根据路径选择函数，Django REST Framework（DRF）负责处理 API 请求和响应。

1. 从 [根路由](../../chatapp/config/urls.py) 找到 `api/v1/`，进入 [API 路由](../../chatapp/config/api_urls.py)，找到 `health` 和 `readyz`。
2. 在 [accounts/views.py](../../chatapp/accounts/views.py) 对照两个同名函数。一个直接返回字典，另一个遍历数据库和 Redis 探针。
3. 在 [配置](../../chatapp/config/settings.py) 搜 `MIDDLEWARE` 和 `REST_FRAMEWORK`。先找请求 ID、认证、异常处理分别由谁负责。遇到报错时，对照[错误契约](../api/errors.md)区分 HTTP 状态、业务码、提示文案和请求 ID。

**实验**　在纸上让 Redis 探针抛异常、数据库探针正常。预测两个响应，再读[健康检查文档](../api/health.md)。本地 Django 已经启动时，可以在 PowerShell 对本机运行下面两行，记录正常结果。无需停掉任何服务。

```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
Invoke-RestMethod http://127.0.0.1:8000/api/v1/readyz | ConvertTo-Json
```

**核对**　只考虑探针实现，存活检查仍可返回 200，就绪检查返回 503，并在 `checks` 里指出 Redis 异常。能回答「进程还活着，为什么不能接业务流量」就过关。

## 第 2 周 · 登录后，服务端怎么认出我

读[鉴权分册](../api/auth.md)，然后在 [accounts/views.py](../../chatapp/accounts/views.py) 搜 `sms_verify`、`SessionTokenRefreshView`。函数名保留了短信时代的叫法，当前要理解准入名单、个人 PIN 和令牌各自解决的问题。

| 读到的名字 | 在项目里的作用 | 去哪里验证 |
|---|---|---|
| `access` 和 `refresh` | 前者随业务请求使用，后者换取新令牌。Web 用 HttpOnly Cookie 接收刷新令牌，App 使用安全存储 | [Web 刷新测试](../../web/tests/unit/http-refresh.spec.ts)、[App 拦截器测试](../../app/test/core/auth_interceptor_test.dart) |
| `ct` 和 `sv` | JWT 里的端类型和会话版本。登录时区分 App 与 Web，校验已有令牌时看令牌中的端类型 | [设备会话实现](../../chatapp/accounts/device_session.py)、[会话测试](../../chatapp/accounts/test_device_session.py) |
| `id` 和 `user_id` | 在 `GET /users/me` 的结果里，前者是资料主键，后者是账号主键。IM 账号在账号主键前加 `u` | [资料接口](../api/users.md)、[资料序列化器](../../chatapp/users/serializers.py) |

**实验**　画三条泳道，依次写下手机 A 登录、网页 B 登录、手机 C 登录。圈出最后仍有效的端。再设小林的资料返回 `id=103, user_id=9`，写出滑卡目标和 IM 收件人。

**核对**　B、C 保留会话。A 的旧令牌会遇到同类端顶号错误 `40101`。滑卡用数字 `9`，IM 用字符串 `u9`。再追问一次，多个请求同时遇到普通令牌过期时，两端怎样避免同时发起多次刷新？

## 第 3 周 · 让数据库守住配对规则

ORM 把 Python 对象和数据库行对应起来。先把 `filter(...).exists()` 读成「有没有符合条件的行」，把 `get_or_create` 的返回值读成「这条记录和本次是否新建」。

1. [输入校验](../../chatapp/discovery/serializers.py)里的 `SwipeSerializer` 检查请求字段。回到 [swipe](../../chatapp/discovery/views.py) 找「不能划自己」「对方不可见」的分支，解释为什么还要查库。
2. [数据模型](../../chatapp/discovery/models.py)里的 `Swipe` 有方向，`Match.pair_kwargs` 把小 ID 放在前面。找出保证唯一、保证顺序的数据库约束。接着找 `transaction.atomic()` 包住的代码，标出哪一步在事务块之前。
3. 在 [候选池查询](../../chatapp/discovery/services.py) 搜 `candidate_pool_queryset`，把每个排除条件翻译成中文。用[查询预算测试](../../chatapp/config/test_query_budget.py)看项目如何防止多查数据库。

**实验**　把第一课的第一步换成 7 跳过 9，随后 9 喜欢 7，再让 7 直接重发喜欢。假设期间没有撤销。预测结果后搜索 `defaults={"action": action}`。

**核对**　7 对 9 的首次动作保留为 `pass`，后续直接重发不会覆盖它，双方没有配对。再想一层，为什么只给 `(user_a, user_b)` 加唯一约束，还需要规定两者顺序？

## 第 4 周 · 为什么配对成功，聊天仍可能稍后才可用

**先分开看 Redis 的用途。** [配置](../../chatapp/config/settings.py)中的 `CACHES` 给业务读写缓存，`CELERY_BROKER_URL` 指向任务队列。Redis 还参与 IM 状态管理。判断一条数据该从哪恢复，先找谁持久保存它。

- **额度实验**　读 [consume_like](../../chatapp/discovery/quota.py)。每日上限设为 2，依次喜欢三个不同的新目标，第三次先增加计数，发现超限再回退。对照 [test_over_limit_returns_429_with_business_code](../../chatapp/discovery/tests.py)，应看到 HTTP 429、业务码 `42904`、`Retry-After` 和仍为 2 的用量。被拒的目标没有新 Swipe 行。
- **缓存实验**　在 [swipe](../../chatapp/discovery/views.py) 搜 `invalidate_candidates`，再读[缓存一致性测试](../../chatapp/discovery/test_cache_consistency.py)。刚配对时，为什么连对方的候选池也要失效？
- **任务实验**　从 [notify_match](../../chatapp/discovery/services.py) 跟到 [im/tasks.py](../../chatapp/im/tasks.py) 的 `im_sync_pair`、`send_match_notice_one`，再看 [IM 内部客户端](../../chatapp/im/self_client.py)。`on_commit` 在数据库提交后触发回调，`.delay()` 提交任务，worker 另外执行。入队顺序不能保证完成顺序。

**故障推演**　配对刚成功，双方随即解除关系，旧同步任务这时才执行。预测它会不会重新开放聊天。查 `sync_pair_now` 和 `_pair_expected`，你会发现任务拿 ID 回查当前关系。再读 `test_enqueue_failure_does_not_break_swipe`，解释为什么能先看到配对成功。排查时依次确认业务配对、任务入队与执行、内部调用结果、IM 配对镜像。

## 第 5 周 · Flutter 怎样让卡片先动起来

先学 Dart 的空安全 `?`、列表操作、`Future` 和 `async/await`。把 `await` 当成观察点，分别写出等待之前、成功之后、抛出异常之后的界面状态。

- **启动和导航**　从 [main.dart](../../app/lib/main.dart) 的 `ProviderScope` 进入 [app.dart](../../app/lib/app.dart)，再到 [go_router 路由](../../app/lib/router.dart)。找出登录页和聊天页。Riverpod 让组件共享状态，`ref.watch` 订阅变化，`ref.read` 适合在点击时读取控制器。
- **点击和状态**　在 [发现页](../../app/lib/features/discovery/discovery_page.dart) 搜 `_decide`，跟到 [控制器](../../app/lib/features/discovery/discovery_controller.dart) 的 `decide`。它先移除目标，失败后将卡片放回队首，再把异常交给页面。找出页面为什么在弹窗前检查 `context.mounted`。
- **收发数据**　[Repository](../../app/lib/features/discovery/discovery_repository.dart) 把 `like: true` 转成 `action: "like"`，把 `shared_tags` 转成 Dart 的 `sharedTags`。沿着 [API 客户端](../../app/lib/core/api_client.dart) 看 Dio 如何发请求，401 如何进入 [AuthInterceptor](../../app/lib/core/auth_interceptor.dart)。

**实验**　打开 [控制器测试](../../app/test/features/discovery/discovery_controller_test.dart)，读 `decide like` 和 `decide 失败`。成功用例里初始卡组为 `[9, 10]`，请求成功且没有新卡，最后剩 `[10]`。失败用例初始只有 `[9]`，失败后恢复 `[9]`。在学习副本里把失败用例扩成两张不同的卡，断言失败后顺序仍是 `[9, 10]`。只改测试数据和期望值，跑 App 验证。

**延伸到 Android**　看 [Gradle 配置](../../app/android/app/build.gradle.kts)、[应用清单](../../app/android/app/src/main/AndroidManifest.xml) 和 [Kotlin 入口](../../app/android/app/src/main/kotlin/com/chatapp/chatapp_app/MainActivity.kt)，解释系统怎样打开 Flutter 页面。再对照[启动冒烟测试](../../app/integration_test/smoke_test.dart)和[模拟器手册](../pitfalls/android-emulator.md)。应用代码位于 `app/`，根目录的 `flutter/` 是 SDK。

## 第 6 周 · Vue 网页如何完成同一件事

先学 HTML 事件、CSS 布局、JavaScript Promise、TypeScript 联合类型。打开 [main.ts](../../web/src/main.ts)，看 Vue 怎样装配 Pinia、Vue Router 和 PrimeVue。顺着[路由表](../../web/src/router/routes.ts)进入发现页。

| 问题 | Flutter 里刚读过的代码 | Vue 里的对应入口 |
|---|---|---|
| 谁接住用户动作 | 页面 `_decide` | [DiscoveryPage.vue](../../web/src/features/discovery/DiscoveryPage.vue) 的 `onDecide` |
| 谁决定下一张卡 | Riverpod 控制器更新列表 | [Pinia store](../../web/src/stores/discovery.ts) 的 `decide` 更新 `index` |
| 谁把对象变成请求 | Repository、Dio | [discovery.ts](../../web/src/api/discovery.ts) 和 [Axios 封装](../../web/src/api/http.ts) |
| 谁展示配对 | `showMatchOverlay` | 页面通过 `v-if="store.matched"` 展示 [MatchMoment](../../web/src/features/discovery/MatchMoment.vue) |

**实验**　从 [Vitest 测试](../../web/tests/unit/discovery-store.spec.ts) 找到 MSW 模拟的响应。分别预测成功、403、404、`42904` 时的 `index`、提示和按钮状态，再看断言。把浏览器请求还没结束时的情况也写上。

**核对**　Web 请求中用 `submitting` 挡住重复提交，成功后前进。403 保留当前卡，404 跳过不可见目标，`42904` 停在当前卡并暂时禁用喜欢，跳过仍可用。对照 App 的先移除再回滚，两端请求中间的状态不同。再读 [Vite 配置](../../web/vite.config.ts) 和 [Playwright 冒烟测试](../../web/tests/e2e/ci-smoke.spec.ts)，找出浏览器测试比模拟请求多覆盖了哪些环节。

**两端共用的视觉规则**　从[余烬 Ember 规范](../superpowers/specs/2026-11-23-ui-redesign-ember-design.md)选一个表面色，在[浅色设计源](../../design/tokens/semantic.light.json)和[深色设计源](../../design/tokens/semantic.dark.json)找到它。再跟到 [Flutter 常量](../../app/lib/core/theme/tokens.g.dart)、[CSS 变量](../../web/src/styles/tokens.generated.css)和 [Tailwind 映射](../../web/src/styles/tailwind.css)。试着解释为什么切换主题时按钮不用重写颜色。生成文件只读。

## 第 7 周 · C++ 服务怎样接住一句「你好」

先学能读懂这一条路径的 C++。引用 `&` 让函数访问原对象，lambda 把稍后执行的工作打包，`shared_ptr` 通过共享所有权管理对象寿命，`std::variant` 让成功结果和错误码共用一个返回类型。

1. 在 [CMakeLists.txt](../../imserver/CMakeLists.txt) 找可执行目标和 `imcore`。从 [main.cpp](../../imserver/src/main.cpp) 找 WebSocket、HTTP 和数据库连接池的初始化。Boost.Asio 安排异步工作，Beast 处理 HTTP 和 WebSocket。
2. 在 [ws_server.cpp](../../imserver/src/net/ws_server.cpp) 搜 `WsSession::handle_send`。先读 JSON 取值，再看 `shared_from_this()`、`run_db`、`boost::asio::post` 和 `on_send_result`。画箭头标出数据库工作何时交出去、结果何时回到连接的执行器。
3. 在 [MessageService::send](../../imserver/src/service/message_service.cpp) 找配对检查、分配会话序号和写入消息的事务。对照[消息仓库](../../imserver/src/store/message_repo.cpp)的 `insert` 和 `find_by_client`。再回到连接层看成功时给对方发什么、给自己回什么。

**实验**　打开 [GoogleTest 用例](../../imserver/tests/message_service_test.cpp)，先看 `RejectsUnpairedSendWithoutCreatingUser`，再看 `SameClientMsgIdIsIdempotent`。同一发送方用相同客户端消息 ID 重试，预期两次得到相同 `msg_id`，库里只有一条消息，第二次标记为重复。这个测试能证明持久化去重。要判断客户端收到几次事件，还得继续看网络层和客户端测试。

## 第 8 周 · 发送、确认、已读，亲手解一遍协议

[共享样例](../../imserver/tests/fixtures/ws/README.md)保存了真实协议形状。下面在仓库根目录用 PowerShell 读取本地 JSON，不用登录或连接 IM。每个样例独立展示一种帧，不能把所有样例当成同一次聊天的抓包。

```powershell
$up = Get-Content -Raw -Encoding UTF8 imserver/tests/fixtures/ws/client_to_server.json | ConvertFrom-Json
$down = Get-Content -Raw -Encoding UTF8 imserver/tests/fixtures/ws/server_to_client.json | ConvertFrom-Json
$send = ($up.frames | Where-Object name -eq 'send_text').frame
$ack = ($down.frames | Where-Object name -eq 'ack_send').frame
$read = ($down.frames | Where-Object name -eq 'read_down').frame
$send.data | Format-List
$ack.data | Format-List
$read.data | Format-List
$send.id -eq $ack.id
```

**解读输出**　`client_msg_id` 是客户端给这次发送的标识，样例中为 `c-1`，最后一行应为 `True`。`msg_id` 是服务端的消息 ID，`seq` 是会话里的排序位置。这里确认帧给出 `seq=42`。只收到确认时，仍不知道对方读到了哪里。

接下来假设你在同一会话里发出了序号 41、42、43 的消息，按下面顺序推演。

| 你这台设备收到什么 | 应当更新什么 | 你的哪些消息显示已读 |
|---|---|---|
| 对端的 `read` 推进到 42 | 对端已读位置变为 42 | 41、42 |
| 迟到的旧 `read` 说 41 | 保留 42，不能倒退 | 41、42 |
| 自己的另一台设备发来同步事件 `self_read` | 更新我方未读状态，保留对端已读位置 | 41、42 |

**查证**　在 [C++ 会话仓库](../../imserver/src/store/conversation_repo.cpp) 搜 `GREATEST`，在 [App 聊天页](../../app/lib/features/chat/chat_page.dart) 搜 `peerReadSeq`，在 [Web 聊天状态](../../web/src/stores/chat.ts) 搜 `advancePeerRead`。再从 [App IM 客户端](../../app/lib/im/self_im_client.dart) 和 [Web IM 客户端](../../web/src/im/self/client.ts) 搜 `messages`，看重连后如何通过 [IM HTTP 接口](../../imserver/src/net/http_api.cpp) 补历史。

想验证自己读懂了协议，可以把同一条样例在 [C++ 测试](../../imserver/tests/frames_fixture_test.cpp)、[Dart 测试](../../app/test/im/protocol_fixture_test.dart)、[TypeScript 测试](../../web/tests/unit/im-protocol-fixture.spec.ts) 中各找一次。分别说出测试在检查生成的 JSON，还是解析后的对象。

## 第 9 周 · 换一个功能，试试能否自己跟下去

先挑一行完整走通，再用同样的方法补齐其余专题。每一行都写下输入、数据归属、异常处理和一条测试证据。

| 专题 | 源码入口 | 练习 |
|---|---|---|
| 广场与分页 | [App 数据访问](../../app/lib/features/square/feed_repository.dart) / [Web 状态](../../web/src/stores/feed.ts) → [Django 列表](../../chatapp/feed/views.py) → [游标](../../chatapp/config/cursor.py) | 让两条帖子拥有相同发布时间，解释下一页为什么还需要主键 |
| 图片和语音 | [Pillow 图片处理](../../chatapp/config/images.py)、[语音处理](../../chatapp/im/voice.py)、[转码队列](../../chatapp/im/transcode_queue.py) | 找出图片重新编码、ffprobe 校验时长、FFmpeg 转码分别在哪里发生 |
| 机器人与模型调用 | [机器人契约](../api/bot.md)、[异步任务](../../chatapp/bot/tasks.py)、[状态图](../../chatapp/bot/agent/graph.py)、[模型调用](../../chatapp/bot/agent/models.py)、[记忆测试](../../chatapp/bot/test_memory.py) | 在 `_respond` 找模型暂时不可用时的状态，解释聊天消息为什么仍走 IM。只读测试，无需真实模型密钥 |
| 运营、审核和通知 | [后台路由](../../chatapp/ops/urls.py)、[视图](../../chatapp/ops/views.py)、[Django 模板](../../chatapp/ops/templates/ops/base.html)、[审核规则](../api/moderation.md)、[通知服务](../../chatapp/notifications/services.py) | 对比服务端渲染和 Vue 页面，挑一次审核动作，区分权限检查、业务更新和通知 |

## 第 10 周 · 怎样证明程序按预期工作

### 从本地到持续集成

在 Windows 可以直接阅读和执行前面的 PowerShell 实验。下面的命令用 Linux 或 WSL 的 Bash，在要验证的那份仓库根目录执行。先看[开发命令手册](../standards/dev-commands.md)和[测试排障](../pitfalls/testing.md)。Web 和 App 验证必须使用 Linux 文件系统中的检出目录，例如 `~/src/chatapp`，`/mnt/d/...` 会被脚本拒绝。不同副本之间的未提交修改不会自动同步。

```bash
git status --short --branch
bash scripts/verify.sh --list
bash scripts/verify.sh --dry-run contract
```

`--dry-run` 用于预览命令。第一次遇到没有可用虚拟环境时，运行 `bash scripts/verify.sh bootstrap` 安装锁定的 Python 依赖和检查工具。按练习选下面一行即可。

| 在学什么 | 仓库验证入口 | 关注什么 |
|---|---|---|
| 文档、脚本和契约 | `bash scripts/verify.sh contract` | 文档链接、接口字段、设计源和生成物是否一致 |
| Django | `bash scripts/verify.sh backend` | 需要 Docker，脚本启动 MySQL、Redis，准备迁移并运行测试。同一测试库串行使用 |
| Flutter | `bash scripts/verify.sh app` | 需要 Linux Flutter，观察静态分析和测试。涉及可见 UI 另做 Android 模拟器验收 |
| Vue | `bash scripts/verify.sh web` | 使用 Node 22，观察类型、样式、单元测试和构建。浏览器端到端测试有独立的 [CI 工作流](../../.github/workflows/web-e2e.yml) |
| C++ IM | `bash scripts/verify.sh imserver` | 需要 Docker，区分单元测试、数据库集成测试和 HTTP 端到端测试 |

读 [verify.sh](../../scripts/verify.sh) 找入口，再从 [gates.toml](../../scripts/gates.toml) 找具体检查，在 [contract.yml](../../.github/workflows/contract.yml) 看 GitHub Actions 怎样调用它。用 [OpenAPI](../api/openapi.yml) 搜 `/discovery/swipe`，再去 [Web 生成类型](../../web/src/api/schema.d.ts) 找同一路径。实际练习一次只改一条栈，生成物交给脚本，遵守[仓库约定](../../AGENTS.md)。

### 运维和观测只做本地推演

先看[系统架构图](../../README.md)理解 Nginx 怎样分发静态资源、业务 API 和 WebSocket，Gunicorn 如何承载 Django。看 [Compose 文件](../../docker-compose.ci.yml)识别测试依赖。再读[指标定义](../../chatapp/config/metrics.py)、[观测手册](../ops/observability.md)和[性能基线说明](../ops/capacity-and-reliability.md)。

**实验**　假设用户反馈「点喜欢很慢」。先用 `request_id` 对应一条请求日志，比较客户端等待时间与服务端耗时。再用 Prometheus 指标和 Grafana 看板判断同一时间其他人是否也变慢，查 Alertmanager 是否触发告警。最后区分「请求本身慢」和「配对后通知来得晚」。可以读 [perf 的报告代码](../../perf/report.py)练习解释延迟分位数。学习期间使用本地样例，不连接生产、不发版、不改部署脚本。

## 综合题 · 小林说「我明明读过了」

假设你的网页显示配对成功，消息 42 已收到发送确认。小林在手机上读了它，你的网页仍显示未读。先写下下一步想看什么证据，再展开答案。

<details>
<summary>查看一条可行的排查顺序</summary>

1. 确认双方在看同一会话，核对账号、消息方向和 `seq`。发送确认只能证明服务端确认了这次发送。
2. 找小林的设备有没有提交对应会话的 `read`。跟到 `WsSession::handle_read` 和 `MessageService::mark_read`，确认服务端实际记录的已读位置。
3. 检查你的网页有没有收到对端 `read`，或重连后有没有从会话列表恢复 `peer_read_seq`。小林自己另一台设备上的 `self_read` 不能替代这条证据。
4. 若网页状态中的对端已读位置已经达到 42，继续看[聊天页](../../web/src/features/chat/ChatPage.vue)和[气泡组件](../../web/src/features/chat/MessageBubble.vue)。若位置仍落后，先查解析和状态更新。
5. 选最早偏离预期的一层补测试。例如对端位置先到 42 又收到 41，断言仍保留 42。记录测试能证明什么，以及还需要哪一端的证据。

</details>

下次读陌生功能时，用这一句做笔记即可。「用户做了 ___，客户端发出 ___，由 ___ 判断并写入 ___，失败时界面 ___，我用 ___ 测试验证了 ___。」如果填不出某一格，就从那一格继续追。
