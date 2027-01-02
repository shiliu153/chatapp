---
状态: 生效中
复核: 每次踩到新坑时
---

# 踩坑手册 · Web 端(Vue 网页端、构建与部署)

> 索引见 [README.md](README.md)。网页端与 App **共用同一套 Django 接口**,后端相关坑见 [backend.md](backend.md)、IM 相关见 [im.md](im.md)。
> 视觉规范同样以「心跳」设计规则为准(token 双份维护,见文末)。

## 为什么是 Vue 而不是 Flutter Web

1. **Flutter Web 走不通(实测否决)**:`tencent_cloud_chat_sdk` 的 models 无条件 `import 'native_im/...'`
   → 依赖 `dart:ffi`,Flutter 3.47.2 下编译出 **5147 条错误**;升到 9.1.7818 同样失败;
   把插件摘掉后能构建 → 结论是插件本身不支持 Web。故网页端改用 Vue 3(见 `specs/2026-10-05-web-frontend-design.md` §2)。
2. **`Wasm dry run failed` 那一大段是警告不是错误**:别把它当成构建失败的原因去排查。

## 环境与构建

3. **`.env.test` 不能漏**:vitest 的 mode 是 `test`,**不会**读 `.env.development`;
   漏了的症状是「本地 `npm run dev` 能跑,测试里 baseURL 是 `undefined`」。
4. **`vite preview` 不继承 `server.proxy`**:端到端要单独配 `preview.proxy`,
   否则 `npm run e2e` 里所有接口请求都是跨域失败(而 `npm run dev` 一切正常,极易误判)。
5. **TS 6 弃用了 `baseUrl`**(直接报 TS5101)→ tsconfig 里去掉它,`paths` 用相对路径;
   且 TS 6 要求副作用式 CSS import 有类型声明(TS2882)→ 需要 `src/vite-env.d.ts`。

## IM(网页端 SDK 与 App 插件差异大)

6. **图片消息必须先 `registerPlugin` 上传插件**,否则 `sendImage` 报 `code 2040 未检测到上传插件`。
   ⚠️ 而且**必须在 `login()` 之前**注册:上传模块在构造时就缓存了插件引用。
   另外包名是 **`tim-upload-plugin`** —— `@tencentcloud/upload-plugin` 在 npm 上**不存在(404)**。
7. **`login()` 的 Promise resolve 时 `isReady()` 仍是 `false`**:此时调其它 API 会拿到「未就绪」错误。
   真机症状是**聊天历史永远空白**。必须在 login 后等 `sdkStateReady`(带超时兜底)。
8. **踢下线要按原因分流**:`multipleAccount` = **同端多标签页**,只提示 + 手动接管,
   **绝不能清凭证**(localStorage 是共享的,清了会把所有标签页一起登出);
   `multipleDevice` / `REST_API_Kick` 才是真的被别处顶掉。
   ⚠️ 一开始按「multiAccount 就自动重连」实现,两个标签页会**互相踢**,实测 10 秒打了 27 次
   `POST /im/user_sig` 并被 IM 限流。
9. **新建会话的服务端摘要可能是残缺的**(`lastMessage` 只有 `payload.text`,`from/time/nick` 全空;
   `userProfile` 也空),而 **SDK 不会自己补全**(等 8 秒也没变)→ 会话列表要按 peerId **合并**,
   不能用残缺摘要覆盖本地已知的昵称;昵称未知时主动拉一次 `getUserProfile` 兜底。
10. **图片 URL 的权威字段是 `sizeType`(1=原图/2=缩略/3=大图),不是 `type`**:
    实测收到方向 `type` 是 0/1/2 且不可靠(有一条 `type=1` 的 URL 反而是空的);
    且 URL 有两个字段(`imageUrl` 是 https、`url` 是 http)→ 取 `imageUrl || url` 并**跳过空值**。

## 后端侧的坑(网页端联调时暴露)

11. ⚠️ **腾讯 `account_import` 会清空已存在账号的昵称与头像**(2026-10-12 修):
    它对**已存在**账号返回 `ErrorCode: 0`(**不是**文档说的 7015),并把 `Nick`/`FaceUrl`
    **覆盖**成传入值。原实现「先导入、7015 当成功」于是有两个后果:
    ① 每次 `POST /im/user_sig` 的建号调用都会把刚同步好的昵称/头像清成空串
    (会话列表显示成 `u43` 而不是昵称);② 7015 分支永远走不到,是假兜底。
    修法:`ensure_account` 先 `account_check` 问状态,已存在直接成功、不存在才导入;
    查询失败**不盲目导入**(导入是破坏性的),返回 False 让上层重试。
    自建 imserver 之后这条语义搬到了 `UserRepo::ensure`(`INSERT ... ON DUPLICATE KEY
    UPDATE user_id=user_id`,`nickname` 只写新建行),所以签发时那次 `ensure_account`
    依旧是**只补建、不覆盖**;别把它「优化」成覆盖写(2026-12-13,#742)。
    **看到会话列表显示 `u43`,先怀疑这条。**

## 测试

12. **组件测试的 pinia 必须与预置状态的是同一个**:`mount(..., { global: { plugins: [createPinia()] } })`
    会新建一个与预置无关的 pinia,组件读到的永远是空 store。统一用 `tests/support/pinia.ts` 的 `freshPinia()`
    (它顺带 `setActivePinia`,所以**不要再手动调一次** `setActivePinia`,会拿到两个不同的实例)。
13. **E2E 的手机号必须 11 位**:后端 `accounts/serializers.py::PHONE_RE` 卡 `^1[3-9]\d{9}$`,
    拼成 10 位会在发验证码时直接 400。
14. **E2E 完善资料必须填「简介」**:后端完善判定是 nickname/gender/birthday/city/**bio** + ≥1 张过审照片,
    漏一项资料就是 `incomplete`、**永远不会进别人的候选卡**,主干流程会卡在滑卡那一步。
15. **E2E 不能假设「第一张卡就是对方」**:候选接口是 `order_by("?")`,且造数用户有 20+ 个。
    收窄办法:让双方都把「想找的城市」设成同一个**本用例专属城市**,候选池就只剩对方。
16. **首启协议弹窗会盖住登录表单**:每个新 context 都是干净 localStorage,必然出现;
    不先关掉,`fill` 会一直等不到可交互的元素。它还是**挂载时**读 localStorage 的 ——
    测试里清完 localStorage 必须重新加载才看得到。
18. **全量 vitest 在「同时跑别的重活」时会假红,根因是超时而不是断言**(2026-12-09 定位):
    症状是每次换一条不同的 spec 报 `Test timed out in 5000ms`(实测撞到 `banned-guard` / `routes-resolve`,
    历史上还撞过 `preference-page` / `feedback-page` / `chat-page` 的撑回用例)。**复现方式**:`--maxWorkers=20`
    再压满 CPU(24 个死循环),三次里两次红、红的 spec 每次不同 —— 就是「整页 jsdom 挂载 + primevue 组件」
    这类重用例抢不到 CPU。CI 一直跑 4 个 worker(2 核 runner),所以那边从不复现,别按「CI 绿=本地也该绿」
    去猜;更不要为了让本地变绿去放宽断言。**修法**:`package.json` 的 `test:run` / `test:coverage` 固定
    `--maxWorkers=4`,本地与 CI 同口径;改完在同样压力下连跑两次 137/137 绿。判回归的口径不变:
    **同一套栈上 `main` 是否同样红**。

17. **Playwright 定位器要防 strict mode**:`getByText('好巧')` 会同时命中标题与首启弹窗的
    「欢迎来到好巧」→ 用 `getByRole('heading', { name: '好巧', exact: true })`。

## 部署

18. **`/media/` 直出每个站点都要配**,漏了就是照片 404(2026-09-23 域名接入时踩到)。
19. ⚠️ **宝塔「反向代理」生成的 `proxy_cache` 键不含 `Authorization`**,且 `proxy_ignore_headers` 忽略 `Vary`
    → **跨用户缓存泄漏**(实测响应头出现 `X-Cache HIT`)。要么不开页面缓存,
    要么把 `Authorization` 加进 `proxy_cache_key`。**这是安全问题,不是性能问题。**
20. **`MEDIA_BASE_URL` 若还是安卓模拟器地址**(`http://10.0.2.2:8000`),
    同步给 IM 的头像地址在网页端加载不出来(它只影响 IM 头像,不影响 `/users/me`)。
    上线前改成对外地址并按 [README](../../README.md) 的「换域名后刷 IM 头像」重刷。
21. **根路径 `/` 必须有路由落点**(2026-10-26 生产手测):未登录时守卫会把「没匹配到路由」
    当成需要登录、重定向到 `/login`,所以看起来一切正常;**已登录时守卫直接放行,
    `RouterView` 渲染空白页**。修法是给 `/` 加 `redirect: { name: 'home' }`
    (`web/src/router/routes.ts`),由守卫再决定去登录还是首页。`routes-resolve.spec.ts`
    里有一条导航断言守着它。
22. **线上构建会静默落后**:2026-10-26 发现 `/www/wwwroot/chatapp-web` 还是 10-12 的产物,
    不含最小版本拦截与自建 IM,而服务端早已是 10-21+ 的代码。验证「功能是否真的上线」
    不要看仓库、也不要只看页面能打开,直接在产物里 grep 本次新增的字符串
    (如 `min_app_version`),或看 `index.html` 引用的 hash 是否是刚构建的。
23. ⚠️ **`MIN_APP_VERSION` 同时卡网页端**(2026-10-28 切域名时踩到):`web/src/main.ts`
    启动时读 `/api/v1/app/config`,用自己的 `__APP_VERSION__`(来自 `web/package.json`)
    跟 `min_app_version` 比;把 App 升到 1.0.1 而网页端还是 1.0.0 时,
    **整站会被「需要更新后才能继续使用」挡住**。所以**发版必须双端同版本**:
    改 `app/pubspec.yaml` + `app/lib/core/app_info.dart` 的同时改 `web/package.json`,
    并重新 `npm run build` 部署 `dist`(只改后端 `.env` 的 `MIN_APP_VERSION` 会让网页端立刻不可用)。

## 纪律

- **「心跳」token 双份维护**:改任何视觉 token 或字体,**必须在同一次改动内同时改**
  `app/lib/core/theme/*.dart` 与 `web/src/styles/tokens.css`
  (`web/public/fonts/*` 与 `app/assets/fonts/*` 保持一致);
  `web/tests/unit/tokens.spec.ts` 与 `fonts.spec.ts` 会双向比对,漏改即红。
- 改接口必须同步 `docs/api/`(双向门禁,`ApiDocsCoverageTests` 会红)。
- 网页端版面是 **PC 壳层**(手机浏览器也能打开,但不做响应式);原「移动端 UA → 引导页」守卫与 `MobileGuard.vue` 已于 2026-12-21(#939)删除。`.env.production` 配了 `VITE_DEMO_PHONE`/`VITE_DEMO_PIN` 时是**演示模式**(未登录自动以演示账号进入、跳过协议弹窗);`.env.development`/`.env.test` 不配 → 行为与改前一致。

## 令牌硬化(2026-10-28)

- **access 只在内存,refresh 在 HttpOnly Cookie**:`web/src/api/token-store.ts` 不再把任何令牌写 localStorage(只留 `hb.userId`)。页面刷新后 access 丢失是**预期行为**,`session.restore()` 直接请求 `/users/me`,由 401 拦截器用 Cookie 换新 access 再重放。
- **请求要带 `X-Client: web`**:后端据此把 refresh 放进 Cookie 而不是响应体。漏了这个头,登录响应里会出现 `refresh` 字段、Cookie 也不会下发 —— 表现成「刷新页面就掉线」。
- **刷新请求体必须是 `{}`**:空 body + `application/json` 会让 DRF 抛 `ParseError`(400)。`http.ts::refreshAccessToken` 传 `{}` 而不是 `null`。
- **多标签页同时刷新靠后端 60 秒宽限**:前端不做跨标签锁(轮询/加锁在后台标签被节流时不可靠),后到者拿旧 refresh 仍能拿到同一对新令牌。
- **退出登录必须调接口**:`session.logout()` 先 `POST /auth/logout` 清 Cookie,再清内存;接口失败也要清本地(否则用户卡在「退不出去」)。注销账号同理 —— 账号行删了拉黑必然失败,但 Cookie 能被清掉。
- **测试隔离要显式清内存令牌**:`localStorage.clear()` 清不到模块内的 `accessToken`,所以 `tests/support/server.ts` 的 `afterEach` 里要 `tokenStore.clear()`。组件测试若自建 `ProviderScope`,`flutter_secure_storage` 那条是 App 侧的事,Web 不受影响。
- **老用户升级会被登出一次**:旧版本写在 localStorage 的 `hb.access`/`hb.refresh` 在模块加载时直接删除,不回灌 Cookie(没有安全通道把旧 refresh 换成新会话)。发版说明里要提一句。

## 登录页的准入凭证是 PIN,不是短信验证码(2026-12-12 起)

报告 S1 方案 A 落地后(backend [#765](https://github.com/shiliu153/chatapp/pull/765)),「谁能进」由准入名单回答,「怎么证明是你」由**每账号独立的 6 位 PIN** 回答;固定码 `123456` 只是迁移窗口内的兼容形态。`web/src/features/auth/` 的登录页因此有三条不能退回去的规矩:

- **第二个输入框是 PIN**:占位/读屏标签都是「PIN（6 位数字）」,下方写明来源「找邀请你的人索取 6 位 PIN」——**不能写「已发送」**(它不是短信下发的)。文案与 App 侧(#740)同一句,改一边就得两边同改。
- **不要再加回「获取验证码 / 重新发送」按钮**:PIN 模式下 `POST /auth/sms/send` 既不发任何东西、也不占重发间隔,恒回 `{"status": "ok"}`(契约 §0.2)。它会提前暴露的 40301(不在名单)/ 40006(没开通 PIN)在提交 PIN 时同样会回来,信息没少。`session.sendCode` 与 `api/auth.ts::sendCode` 已随按钮一起删除。
- **本地校验 `^\d{6}$`,服务端错误一律原样展示 `message`**:40002(PIN 不对)/ 40006(没开通 PIN)/ 42902(连错锁定)的文案由 `docs/api/auth.md` 1.2 定义,前端不另造一套。
- **E2E 夹具要自己「备码」**:e2e 库的准入名单为空,号码落在迁移窗口里,仍用固定码 `123456`(见 [conventions](../api/conventions.md#测试环境专用行为))。但固定码存在 Redis 里、**只有 `POST /auth/sms/send` 会写它**,而登录页已没有那个按钮 —— 所以 `tests/e2e/support/account.ts::login()` 先用 `page.request` 调一次接口备码,再在界面上填 PIN。真实用户的 PIN 由运营当面交付,校验走 `accounts.pins.verify_pin`,不查 Redis。**删掉这一步,CI 的 `web-e2e.yml` 会在 `waitForURL('**/onboarding')` 超时**(2026-12-13 PR `#775` 实测)。
- 请求体字段仍叫 `code`、路径仍是 `/auth/sms/*`:`auth.md` 顶部解释了这是**刻意没变的形状**,前端内部变量跟着叫 `code`,只有界面文案叫 PIN。

## 录音这类「有副作用的状态机」别写在组件里(2026-11-01)

- `ChatPage.vue` 原来把 MediaRecorder 生命周期直接写在组件里，`onUnmounted` 顺手调了 `finishRecording()` —— **离开聊天页会把正在录的语音发给对方**。同期还有三个洞：指针拖出按钮后 `pointerup` 丢失（录音停不下来，直到 60 秒自动发）、`getUserMedia` 失败静默 `return`、能力不支持时按钮直接消失。
- **规则**：凡是「开始 / 结束 / 取消 + 超时自动结束」的状态机，抽成 composable（Web `useVoiceRecorder`、App `VoiceRecordController`）并显式提供 `dispose()`；`dispose()` 的语义固定是**取消**，不是完成。测试里必须有一条断言「dispose 之后没有发送」。
- **置灰别用 `disabled`**：`disabled` 的按钮收不到 click，就没法「点击告知原因」。用 `aria-disabled` + 样式，保留 click 处理。

## Web IM 的断线感知(2026-11-03,审查 N-1)

- **服务端 75 秒没收到业务帧就关连接**（`imserver/src/net/ws_server.cpp` 的 `arm_idle_timer` + `do_close(1000)`），而 **WS 层的 keep-alive 救不了**：Beast 在协议层就消费掉了控制帧，`last_frame_` 只在业务帧的 `on_read` 里刷新。所以前端必须发**业务** `ping`（Web 与 App 都是 25 秒一次）。
- 反过来的坑更隐蔽：**浏览器不会告诉你连接已经关了**，除非你挂 `ws.onclose`。旧实现只挂了 `onFrame`，于是静置 75 秒后前端仍显示 `ready`，对方新消息**静默丢失**，服务端也没有 5xx（`do_close(1000)` 是正常路径）。
- **`disconnected` 与 `kickedOffline` 必须是两个事件**：被同端另一个标签页顶掉时服务端会先发 `kicked` 再用 **4001** 关连接，如果把这当成断线去自动重连，就变成两个标签页互相踢（实测 10 秒打了 27 次 `user_sig` 被限流）。`SelfImClient` 用 `suppressClose` 标记「已顶号」，随后的 `onclose` 不再上报。
- **重连成功必须补拉**：断线期间的消息服务端不会主动重放，`stores/chat.ts` 的 `refetchAfterReconnect()` 会重拉会话列表 + 当前会话历史（`activePeerId` 由 `openConversation` 维护），靠 `mergeMessages` 按 `msgId` 去重。
- **断线时挂起的发送要立刻失败**：否则每条消息都要干等 `10s × 3` 次重试，用户看到的「发送中」会挂 30 秒。`sendText/sendImage/sendVoice` 在 catch 里检查 `authed`，断线即抛，UI 直接出「重发」。
- 别在 `login()` 里 `await` 旧 transport 的 `close()`：多一个微任务会让「发 auth 帧」的时序整体后移（单测里 `transport.sent[0]` 会变成 `undefined`）。发起关闭即可，旧连接本来就已经断了。

## 端到端冒烟进 CI(2026-11-05,E-3)

- **只把「登录 → 完善资料 → 发现/广场列表」1 条放进 CI**(`web-e2e.yml` → `npm run e2e:smoke`):
  真 MySQL + Redis + Django(`runserver`)+ `vite preview`。全量 8 条要 imserver + Celery
  (发消息、灰条、已读、媒体上传),在 Actions 里起全栈的收益抵不过 flaky 风险,继续本地人工跑。
- **CI 环境变量有两个坑**:`SMS_PHONE_WHITELIST` 必须留空(空库 + 空种子时,测试环境走 `SMS_ALLOWLIST_STRICT` 的非严格分支放行;写进种子反而会让名单外的号 403);
  `AUTO_APPROVE=1`,否则新上传的照片是 `pending`,资料永远 `incomplete`,发现页永远空。
- **冒烟别去消息页**:会话列表走 imserver 的 `/im/api/conversations`,冒烟轨不起 imserver,
  只会看到「消息加载失败」。验证列表用**广场** `/posts`(纯 Django)或发现页候选。
- **Windows 本地 4173 可能起不来**:报 `EACCES: permission denied 127.0.0.1:4173` ——
  端口落在 Hyper-V 保留段(`netsh interface ipv4 show excludedportrange protocol=tcp` 可见)。
  `playwright.config.ts` 支持 `PLAYWRIGHT_PORT=5000 npm run e2e` 换端口,CI 不受影响。

## 前端错误上报(2026-11-03,A-4)

- **`window.onerror` 抓不到 Vue 组件里的异常**：Vue 会自己捕获渲染/生命周期错误，必须另外挂
  `app.config.errorHandler`（`src/main.ts` 已挂）。两个都挂才算齐活。
- **资源加载失败也会触发 `error` 事件**（图片/脚本 404），那种事件的 `event.error` 是 `undefined`、
  只有 `event.message`；不判空会往上报里塞一堆 `undefined`。
- **`PromiseRejectionEvent` 在 jsdom 里不存在**：单测要自己 `new Event('unhandledrejection')`
  再 `Object.defineProperty(event, 'reason', ...)`，别指望构造器。
- **上报请求要 `keepalive: true`**：白屏后用户刷新/跳转时，普通 fetch 会被中断，恰恰丢掉最该留下的那条。
- **开关必须走构建期变量**（`VITE_ERROR_REPORTING`，`.env.production` 为 `1`、开发/测试为 `0`）：
  否则本地每改一行代码都会往生产日志灌垃圾；单测用 `vi.stubEnv` 打开、`installClientErrorReporting({ enabled: true, sender })` 注入假发送器。
- **`request_id` 靠响应头 `X-Request-Id` 串起来**：`api/http.ts` 的响应拦截器把它记进
  `clientErrors.rememberRequestId()`，上报时带上，前后端日志就能按同一个 id 对上。



## schema.d.ts 的「过期」是一种两边都看不见的漂移(2026-11-16,PR #376)

- **症状**:一个只改后端视图 docstring 的 PR,`backend` / `contract` / `smoke` 全绿,只有 `web` 轨红在
  「`schema.d.ts` 与契约不一致」。当时的处置是靠人合并前逐条核对 diff —— 那是纪律,不是机制。
- **为什么两边都看不见**:`docs/api/openapi.yml` 由 `verify.sh backend` 重新生成,
  `web/src/api/schema.d.ts` 由 `verify.sh web` 重新生成;`scripts/lib/artifacts.py` 只比
  「**工作区 vs HEAD**」,所以「openapi 与 HEAD 一致、而 schema 已过期」这件事在 backend 轨里没有任何读数。
  视图 docstring 会进 openapi 的 `description`,而 openapi-typescript 会把 description 原样写进
  `schema.d.ts` 的 JSDoc —— 所以**改注释也算改契约**。
- **现在的判定**:`scripts/gen_web_schema.py` 在生成物第一行写一行契约指纹
  (`// @generated-from-openapi sha256=…`,内容是 openapi.yml 规范化后的 sha256);
  `contract` 轨的 `contract-openapi-web-stamp` 门禁只比指纹,**纯 Python、不需要 Node**,秒级。
  改了 openapi.yml 忘了重生成 → 立刻红,提示里直接给出该跑的那条命令。
- **生成入口只有一条:`npm run gen:api`(2026-11-16 起)**:`web/package.json` 的 `gen:api`
  已经改成调 `scripts/gen_web_schema.py`,**会写指纹**;`verify.sh web` 里 `scripts/stacks/web.sh`
  调的是同一个脚本,所以「人跑一次」和「门禁跑一次」产出逐字节相同,本地跑完 `git status` 干净。
  脚本的 `ROOT` 由 `Path(__file__).resolve().parents[1]` 推导,从 `web/` 调**不用**加 `--root`
  (实测:`cd web && python3 ../scripts/gen_web_schema.py` 直接改的就是仓库根那份生成物)。
- **解释器名:WSL / CI 侧 `python3`,Windows 本地 `py -3`**:
  - `web/package.json` 里写 `python3`。工单目录(WSL,Ubuntu 24.04)实测**只有 `python3`**
    (`/usr/bin/python3`,3.12.3),敲 `python` 是 `command not found`(exit 127)——而 `web`
    本来就只能在 Linux 文件系统上跑,所以这条是主路,写 `python` 只会把「跑错命令」换成另一种红。
  - CI 那侧门禁命令写在 `scripts/gates.toml` 里时一律写 `python`(`setup-python` 装的那份),
    但真正执行的是 `scripts/run_gates.py`,它把开头的 `python` 换成 `$CHATAPP_PY`(缺省 `python3`)。
    `main` 上 2026-11-16 那次 contract 跑的实测日志是 `+ python3 scripts/gen_web_schema.py --check`
    并绿 —— 也就是说 CI 与 WSL **最终落在同一个解释器名上**,`package.json` 写 `python3` 与之同口径。
    另外 CI **不跑** `npm run gen:api`(它跑 `scripts/stacks/web.sh`),两侧不会打架。
  - Windows 本地检出没有 `python3` 时,在 `web/` 里改跑 `py -3 ../scripts/gen_web_schema.py`
    (或 `python ../scripts/gen_web_schema.py`);**别**把这条路写回 `package.json`,
    那会让 WSL / CI 侧当场 127。
- **指纹按规范化后的内容算**(`\r\n` → `\n`)。Windows 检出是 CRLF、WSL / CI 是 LF,
  不规范化会让同一份契约算出两个哈希 —— 那是 `artifacts.py` 早就踩过的同一个坑,
  `scripts/test_gen_web_schema.py` 专门钉了一条「CRLF 与 LF 同指纹」。

## 「裸值」门禁的判据住在 `web/.stylelintrc.json`,但真正跑它的是 npm 脚本(2026-11-28)

Ember §11.2 的「裸值」一行在 Web 侧落地成 `web-raw-values`(`npm run lint:styles`),
配置守卫是 `contract-web-raw-values-check`(`python scripts/check_web_raw_values.py --check`)。
四个坑,全都实测踩过:

- **`ignoreFiles` 按「配置所在目录」解析,不是按 `cwd`**:配置放在 `web/` 时,
  `src/styles/tokens.generated.css` 才是对的;把配置挪到别处(自测时我先把配置放 `/tmp`)会让
  这条豁免**静默失效**,门禁一跑就是生成物里成片的 `#RRGGBB`。守卫里那条「ignoreFiles 里的
  路径必须真实存在」就是防这种「空豁免」。
- **`.vue` 的 `<style>` 块必须有 `customSyntax: "postcss-html"`**:少了它 stylelint 读不了
  `.vue`,整站页面的 `<style>` 块**一声不响**。守卫把这条单列成一条判定。
- **白名单是行内 `stylelint-disable-next-line <规则> -- 原因;到期:…`,靠三条旗标才能「只增不减」**:
  `--report-descriptionless-disables`(没写原因就红)、`--report-needless-disables`
  (存量清掉却没删就红)、`--report-invalid-scope-disables`(规则名敲错就红)。
  少一条旗标,白名单就会慢慢长成全文件的 `stylelint-disable` —— 那等于把门禁关掉。
- **`contract` 轨没有 Node**:所以「判据还是不是那份」「白名单纪律」「门禁还注册着」这三件事
  收在纯 Python 的配置守卫里(秒级),而「配置到底判不判」由 stylelint 自己在 `web` 轨判
  —— 形态各判一半,别把 `npx stylelint` 塞进 contract 轨(会红在「没有 `node_modules`」)。
  行为面另有一条 vitest 用例钉住(`web/tests/unit/stylelint-raw-values.spec.ts`:三类裸值必判红、
  `var()` 派生写法不误报、生成物整文件排除)。

## PrimeVue 无样式模式的四个必踩坑(Ember E-3 / W-5.1 起,2026-11-30)

W-5.1(PR [#545](https://github.com/shiliu153/chatapp/pull/545))把准入页挂上 `primevue/dialog` /
`primevue/button` / `primevue/inputtext` / `primevue/checkbox` 时**逐个踩过**,下一个页单照这条抄:

- **组件测试必须装 PrimeVue 插件,否则 TypeError 而不是「降级成无样式」**。`inputtext` / `checkbox`
  的渲染期会读 `$primevue.config`;`mount()` 里不装插件就报 `Cannot read properties of undefined`,
  很容易误判成自己的组件写错了。测试侧的 `tests/support/ember.ts` 导出的 `primevuePlugin` 就是干这个的。
- **pt 的 part 合并是「整格替换」**。本地 `pt` 给某个 part 传了 `style`,会把全局
  `src/styles/primevue-pass-through.ts` 里那份内联常态值**整体顶掉**(不是深合并)。所以组件层传
  `style: {}` 把内联常量让位给 CSS 类 —— 类才能表达 `:hover` / `:active` / `:disabled` /
  `:focus-visible` 与 `[data-theme='dark']` 分支。
- **`Button` 的禁用态是 `$attrs.disabled || loading`**:attrs 里带 `disabled: false/undefined`
  会把 loading 派生的禁用顶掉(于是 loading 时还能点)。只能是「不禁用时这个键根本不存在」。
- **`Dialog` 的 `aria-labelledby` 恒为 `${id}_header`**,而 `:show-header="false"` 时那个
  元素根本不存在 → axe 判 **critical**。要么把 `${id}_header` 挂到自己渲染的标题上,要么显式给
  `aria-labelledby`。W-5.1 选的是前者(LegalGate)。

## 深色模式下「描边型控件」别用 `border.divider`(2026-11-30,W-5.1 真浏览器发现)

`border.divider` 深色是 `#2E2723`,落在 `surface.card` `#1E1916` 上只有约 **1.15:1** ——
复选框、单选框、空心胶囊这类**没有底色的描边控件**在深色下会整块隐身。
判据:**描边要能独立表达「这是个可点控件」时,取 `text.tertiary`**(深色 `#A39789` ≈4.5:1 /
浅色 `#8F8478` ≈4.3:1);`border.divider` 只用于「分隔线」这种不需要被看见边界的场合。
协议闸门那个必须勾选的方框就是这么漏过去的:单测、类型检查、门窗禁全绿,只有真浏览器截图能看出来。
落点:`web/src/styles/ember-components.css` 的 `.ember-checkbox__box`,由
`tests/component/ember-checkbox.spec.ts` 钉住。

## 本地全栈跑网页端时 MEDIA_BASE_URL 必须是回环地址(2026-12-09,W-5.4b 真栈验收发现)

`chatapp/.env` 里的 `MEDIA_BASE_URL` 常被临时改成 `http://10.0.2.2:8000`(Android 模拟器访问宿主机回环的别名),
方便跑 App 手测。**同一个值会让网页端整片裂图**,而症状长得很像「图片上传/消息发送坏了」:

- 上传成功后服务端返回的 `url` / `thumb_url` 是 `http://10.0.2.2:8000/media/photos/...` —— 那是模拟器专用别名,
  PC 浏览器里不可达;
- 表现:聊天里图片气泡停在**失败态**(`status.danger` 三角 + `重发` 按钮),头像位置显示裂图图标,浏览器控制台一条
  `502`,而 Django 访问日志里**没有**这次请求(它压根没打到后端);
- 判据:`docker exec <mysql> mysql -uroot -proot chatapp_im -e "SELECT user_id, avatar_url FROM im_user ORDER BY updated_at DESC LIMIT 3"`
  —— `avatar_url` 若是 `10.0.2.2` 就是这个坑(imserver 的头像与网页端气泡头像取自同一份 URL)。

**两处必须同口径,少一处照样裂:**

1. **Django**:进程要有 `MEDIA_BASE_URL=http://127.0.0.1:8000`。`.env` 里写的值优先,临时覆盖用
   `env MEDIA_BASE_URL=http://127.0.0.1:8000 python manage.py runserver ...`(实测进程 env 能盖住 `.env`,
   且要用 `/proc/<pid>/environ` 核实——只看「服务起来了」不算验过);
2. **Celery worker**:资料同步任务(`im.tasks.sync_profile`)在 worker 进程里拼头像 URL。worker 是长跑进程,
   **换口径后必须重启 worker**,否则新用户的 `im_user.avatar_url` 继续写 `10.0.2.2`。

跑 App 模拟器手测时把这个值换回 `10.0.2.2`,收尾再换回来 —— 这一条比看起来更容易忘:App 手测与网页端真栈验收
经常是同一天交替做的。

## 语音通话(2026-12-31 起,批次 3)

- **只在安全上下文可用,麦克风权限失败要能提示**:`isCallSupported()` 在 `window.isSecureContext === false`(非 localhost 的 HTTP)或缺少 `RTCPeerConnection`/`getUserMedia` 时返回 false,聊天页电话入口置灰并提示「当前环境不支持语音通话」;`getUserMedia` 被拒时主叫显示「需要麦克风权限」、被叫显示「需要麦克风权限才能接听」并回 `call_reject`。本地联调要用 HTTPS 或 localhost,别用局域网 IP 的 HTTP。
- **自动播放拦截不是没声音**:远端音频挂在隐藏 `<audio autoplay playsinline>`;接听不一定带用户手势,`el.play()` 可能 reject。`CallOverlay` 拦截后显示「播放声音」按钮,点一下 `resumeAudio()` 恢复,别把拦截误判成对端没声音。
- **隐藏标签页/页面离开必须主动结束并释放麦克风**:`document.visibilitychange` 变 `hidden` 时,`connecting`/`inCall` 发 `call_end`,`ringingOut`/`inviting` 发 `call_cancel`,`incoming` 发 `call_reject`,然后 `releaseCallResources()`;`pagehide`/`beforeunload` 同样处理;隐藏时收到 `call_incoming` 直接 `rejectCall` 不弹来电条。`disposePeer()`/`disposeMicrophone()` 会 `track.stop()` 并关闭 `RTCPeerConnection`,地址栏录音标记随之消失。退出登录或被顶号(`session.status === 'loggedOut'`)时 `CallOverlay` 调 `dismiss()` 的清理不能丢,否则通话页停在登录页上且麦克风还开着。
- **`iceTransportPolicy: 'relay'` 必须固定**:`web/src/call/media.ts` 的 `RTCPeerConnection` 固定 `iceTransportPolicy: 'relay'`、`bundlePolicy: 'max-bundle'`,只加音频轨、不降级 P2P;`iceServers` 用 `/im/call/turn_credentials` 返回的临时凭证。验收用 `getStats()` 确认选中的候选对是 `relay`。
- **根级 `CallOverlay` 与聊天必须共用同一条 IM 连接**:`web/src/im/client.ts` 默认提供单例 `SelfImClient`(chat store 与 `CallOverlay` 都走 `getImClient()`);另建 client 会收不到 `call_*` 事件。`CallOverlay` 在 `onMounted` 里 `call.attach(...)`、`onBeforeUnmount` 里 `detach()`;来电/信令/结束事件只在 `attach` 后进 store。
- **信令顺序**:`inviteCall`/`acceptCall` 等控制方法等 5 秒 ack;`sendCallSignal` 无 ack,早到的对端信令由 `callStore` 按 `callId` 缓存后按序 drain;提前在服务端 `accepted` 前发的信令会被静默丢弃(见 [im.md](im.md))。
