---
状态: 生效中
复核: 每次踩到新坑时
---

# 踩坑手册 · 前端(Flutter / Riverpod)

> 索引见 [README.md](README.md)。UI 视觉规范以 [「余烬 Ember」](../superpowers/specs/2026-11-23-ui-redesign-ember-design.md)(v1.0)为准;
> 旧「心跳」规范已归档到 `../superpowers/archive/specs/`,**只作历史证据,不再是规则**。

## 核心约定(必须守)

- 分层:repository(纯 IO,JSON → 模型)→ Riverpod controller → widget;路由表 `lib/router.dart` 按 `SessionState`(sealed)重定向:splash → 登录页 → 主框架。
- 鉴权:401 只走 `AuthInterceptor` 通道(裸 Dio 静默刷新一次 → 重放原请求;再失败 `TokenStore.clear()` → `SessionController` 踢回登录页)。**别在页面里各自处理 401**。
- 错误:统一 `ApiException`(message 即后端中文提示);页面 SnackBar 展示。测试辅助函数别叫 `fail`(与 flutter_test 撞名)。
- 接口地址:`--dart-define=API_BASE=...`(桌面/Web `http://127.0.0.1:8000/api/v1`;模拟器 `http://10.0.2.2:8000/api/v1`;服务器 `http://<SERVER_IP>/api/v1`)。
- 封禁页:`home_shell` 检测 `profile.status == 'banned_heavy'` → 整屏封禁页(原因 + 「封禁期间所有功能暂停使用」+ 退出登录)。

## Riverpod 3

- `AsyncValue.valueOrNull` 已移除 → 用 `.value`(可空)。
- ⚠️ **build 失败的 provider 会被自动重试**(`ProviderContainer.defaultRetry`,200ms 起指数退避):页面上已有手动「重试」按钮时,在 provider 上 `retry: (count, error) => null` 关掉,否则错误界面一闪而过、测试断言不稳。
- ⚠️ **全局缓存 vs autoDispose**:
  - `AsyncNotifierProvider` 默认常驻 → 页面 B 写了页面 A 读过的列表,**写操作后必须 `ref.invalidate(该 provider)`**(M3 手测:拉黑后黑名单页仍显示空)。
  - 反向坑:『只在页面打开期间才该生效』的副作用(自动已读/事件订阅)必须 `.autoDispose`——聊天页 `chatProvider` 曾常驻,退出后仍自动已读、消息红点永不出现。
- ⚠️ **换号登录必须清按用户隔离的缓存**:`SessionController._resetUserScopedCaches()` 统一 invalidate(`profile`/`discovery`/`blockedUsers`/`userProfileProvider` 整族)。**别只挂在「设置→退出登录」上**:被顶号/心跳 40101 路径不经过设置页,漏清就串号(手测:被顶号后换号,我的页整屏还是上一个账号)。他人资料卡是公开数据但「能不能看到」随号主变(拉黑/重封禁),留旧缓存会让新号绕过可见性判断。会话列表/matchCache 随 IM 登录态自动重建,不用清。
- ⚠️ presence `track()` **绝不能同步改 state**(页面在 build 里调用,同步改触发 Riverpod 断言)。

## 发现卡片流(`lib/features/discovery/`)

- 行为:拖过屏宽 25% 判滑出(不到弹回);`decide` 先移卡(乐观),失败放回队首 + SnackBar;剩 ≤3 张且非整批拉取时自动续拉;拉空 → 空态 +「刷新」。手势动画全自绘,没引第三方卡组包。
- ⚠️ **续拉必须按 `userId` 去重**:`/discovery/candidates` 只排除「已划过」,**卡组里还没划的人会被再发回来**;直接追加会出现同一人的重复卡(后端幂等不报错,极难发现——2026-09-10 手测揪出)。
- ⚠️ **顶层卡拖拽手势必须 `behavior: HitTestBehavior.opaque`**:`GestureDetector` 默认 `deferToChild`,照片区没有命中目标,按在照片上拖不动。
- ⚠️ **别把 `itemBuilder` 的 context 存进「稍后才触发」的回调**(2026-12-24):「喜欢我的人 / 谁看过我」回喜欢成功后会把那一行移出列表,**最后一行时列表整体换成空态**,`itemBuilder` 给的那个 context(ListView 的 sliver 元素)随之 deactivate;而配对动效的「去聊天」是弹层关闭时才跳转 —— 拿它 `context.push` 就抛 `Looking up a deactivated widget's ancestor is unsafe`(debug;release 会退成 `No GoRouter found in context`,同样跳不过去)。两条规矩:延迟回调里的跳转用**页面自己的 build context**(两页已改成 `itemBuilder: (_, index)`),`showMatchOverlay` 改收 `goChatLocation`、在弹层出现前就把 `GoRouter` 取好(不再收 `onGoChat` 回调);回归用例见 `likes_received_page_test.dart` / `visits_page_test.dart` 的「最后一行回喜欢 → 点「去聊天」进聊天页」。
- 手测配对动效需要两个资料完善且有已过审照片的账号互滑(单账号只能看到「卡片飞出」)。

## 广场(`features/square/`)

- 页面:广场流 `square_page.dart`(白卡流/九宫格/点赞乐观更新+脉冲/滚底加载/**整卡 Hero**)、发布 `/posts/compose`(批次⑥ 已改:顶栏发布文字按钮 + 无边框正文 + 三列选图)、详情 `/posts/:id`(自绘顶栏 + 评论流 + 44 紧凑输入栏)、我的动态 `/my-posts`(复用动态卡,不参与 Hero);共用 `post_actions.dart`(删除确认 + 举报,提示走 `AppToast`)。
- ⚠️ **整卡 Hero 与头像 Hero 互斥**(SDK 硬断言禁 Hero 嵌套,`heroes.dart:412`,debug 直接崩):列表卡普通态带头像 Hero;点卡进详情时该卡切整卡态(头像 Hero 让位),`await push` 返回后还原。**详情页顶卡在整卡态下 `PostCard.heroTag` 必须 null**。
- ⚠️ **Hero 扫描只在 push 后下一帧末进行一次**(`heroes.dart:961-973`):目标页首帧必须已有同 tag 的 Hero 才会飞 —— 详情页 `postDetailProvider` 是 autoDispose,首帧必为骨架屏,所以进详情的 `extra` 要带 `PostDetailArgs(heroTag, seed)`,provider loading 时用 seed 直出真卡。深链/我的动态(无 extra)不包 Hero。
- ⚠️ **在线点统一走 `AppAvatar(showOnlineDot:)`**(内部 `BreathingDot` 呼吸动画):旧 `OnlineDot` 静态点已删(它的 `#34C759` 也违反 §2.1 `green`);呼吸点可见的用例禁 `pumpAndSettle`。
- ⚠️ **`find.byX` 默认 `skipOffstage: true`**:被 push 盖住的页面在测试里默认找不到(要 `skipOffstage: false`);`CardHero`/`AvatarHero` 是恒在的包装 widget(tag 为 null 时只返回 child),判断「有没有 Hero」要看 `tag != null`,不能看 widget 类型。
- 测试 keys:`post.card.{id}` / `post.avatar.{id}` / `post.nickname.{id}` / `post.comment.avatar.{id}` / `post.comment.nickname.{id}` / `square.fab` / `square.compose` / `square.retry` / `post.back` / `myPosts.back` / `myPosts.compose`。
- ⚠️ 我的页行变多后,点靠下行的测试(想找的人/设置)要先 `tester.ensureVisible`。

## 二级页与表单控件(`features/auth,onboarding,profile,settings,legal,shell`)

- 页面:登录 `login_page.dart`(静态品牌区 + 手机号 / PIN 表单)、启动 `splash_page.dart`(静态品牌区,无转圈)、引导 `onboarding_page.dart`(三步向导 + `AppProgressBar`)、编辑资料 `profile_edit_page.dart`(三张 `AppSectionCard`)、想找的人 `preference_page.dart`、设置 `settings_page.dart` + 黑名单 `blocked_users_page.dart`(两张 `AppRowGroup`)、发动态 `post_compose_page.dart`、协议 `legal_page.dart`、封禁 `banned_page.dart`。
- ⚠️ **品牌区禁常驻动画**:登录/启动页有 `pumpAndSettle` 用例(`login_page_test`/`startup_flow_test`/`account_switch_test`/`kicked_offline_test`/`agreement_gate_test`),`AppBrandMark` 做成纯静态;启动页原 `CircularProgressIndicator` 已移除。
- ⚠️ **表单组件的外层 `Column` 在宽松高度约束下会撑满整屏**:`AppTextField`/`AppPickerField` 的根是 `Column(mainAxisSize.max)`,直接放进 `Scaffold(body:)` 时高度 = 整屏,`tester.getSize(find.byKey(...))` 拿到的是整屏、`tester.tap(find.byKey(...))` 会落到盒子外(实测踩坑)。**按 key 取尺寸/坐标做断言或点击时,要点内部子件**(如 `find.text('请选择')`),或把尺寸断言指向内部盒子。放进 `ListView`/`Card` 等有界约束里则正常收缩。
- ⚠️ **`SizedBox(height:)` 放进 `Column` 会缩成内容宽度**(2026-11-07 模拟器手测发现):`AppSubPageBar` 只写了 `height: 52`,在 `Column` 的**宽松横向约束**下 `Stack` 会缩到标题文字的宽度,于是 `Positioned(left/right: 0)` 的返回键与 `trailing` 全压在标题上 —— 编辑资料页的「保存」、通知页的「全部已读」都叠字,返回箭头直接看不见。单测没抓到是因为测试把它放在 `Scaffold(body:)`(紧约束、整屏宽)。**规则:自定义「整宽条」必须显式 `width: double.infinity`,并在 `Column` 场景补一条回归测试**(`app_sub_page_bar_test.dart` 已加)。
- ⚠️ **`AppListRow` 的 `GestureDetector` 必须 `behavior: HitTestBehavior.opaque`**:默认 `deferToChild` 时,整行右侧空白区(标题文字之外)点不动 —— 设置页/黑名单行都会中招。
- ⚠️ **`AppTextField` 的 key 放包装件**:`tester.enterText(find.byKey(...))` 内部走 `find.descendant(..., matchRoot: true)`,能穿透到内部 `EditableText`;但**别在包装件和内部 `TextField` 上挂同一个 key**,否则 `find.byKey` 命中两个。
- ⚠️ **计数别用 `InputDecoration.counterText`**:会被 Material 默认样式接管,`AppTextField` 自己画 `x/y`(带 `counterKey`)。
- ⚠️ **`AppToast` 收尾**:触发过 Toast 的用例必须 `await drainToast(tester)`。容易漏的三处:① 登录页 `initState` 的「被顶下线原因」提示(`kicked_offline_test`/`account_switch_test`);② 保存成功后 pop 的页面 —— Toast 挂在根 Overlay,pop 不会取消它的 2s Timer(`preference_page_test`/`profile_edit_page_test`);③ `photo_grid` 的『图片不能超过 5MB』。
- ⚠️ **`AppToast.show(context, …)` 写在 async gap 之后会触发 `use_build_context_synchronously`**:`if (!mounted || files.isEmpty) return;` 这种**复合守卫 analyzer 不认**,要拆成两句 `if (!mounted) return;` + `if (files.isEmpty) return;`,并在每个 `await` 之后补 `if (!mounted) return;`(见 `post_compose_page.dart::_pick`)。
- ⚠️ **分组卡两种内边距**:表单内容用 `AppSectionCard`(内边距 16),行式列表用 `AppRowGroup`(无内边距、行自带 16、行间 divider),不要混用。
- ⚠️ **登录页是 PIN 口径,没有「获取验证码 / 重新发送」**(报告 S1,2026-12-13):准入凭证是运营交付的 6 位 PIN,`POST /auth/sms/send` 在 PIN 模式下既不发东西也不占重发间隔(恒回 `{"status":"ok"}`),所以整条倒计时/重发链已从 `login_page.dart` 删除(`login.sendCode` 这个 key 一并退役)。判断「现在在登录页」的锚点用 `login.phone`(或 `login.submit`),**别再写 `find.text('获取验证码')`**。字段本身:`label` 是 `PIN（6 位数字）`、`maxLength: 6`、数字键盘,提交时再按 `^\d{6}$` 校验一次(比后端严:后端只校验长度,非数字要白跑一次请求);错误文案一律用后端 `message` 原样展示(40002 / 40006 / 42902 的对应关系见 `docs/api/auth.md` 1.2)。
- 测试 keys:登录 `login.phone`/`login.code`(PIN 字段,key 沿用请求体字段名 `code`)/`login.submit`/`login.brand`、启动 `splash.brand`/`splash.reread`/`splash.retry`、引导 `onboarding.next`/`onboarding.progress`/`onboarding.retry`、编辑资料 `edit.nickname`/`edit.birthday`/`edit.city`/`edit.bio`/`edit.save`/`edit.skeleton`/`edit.retry`、想找的人 `preference.city`/`preference.save`/`preference.retry`、设置 `settings.row.blocks`/`settings.row.agreement`/`settings.row.privacy`/`settings.logout`、黑名单 `unblock.{id}`/`unblock.confirm`/`blocked.empty`/`blocked.skeleton`/`blocked.retry`、照片 `photo.add`/`photo.delete.{id}`、发动态 `compose.text`/`compose.submit`/`compose.add`/`compose.picked.{i}`/`compose.counter`、协议 `legal.back`、封禁 `banned.logout`、弹窗 `agreement.accept`/`agreement.decline`/`post.delete.confirm`。
- 规则细则见 [设计规则附录 E](../superpowers/archive/specs/2026-09-15-ui-design-language-design.md)(**已作废,只作历史参考**;在用的规范是 [「余烬 Ember」](../superpowers/specs/2026-11-23-ui-redesign-ember-design.md))。

## 在线状态前端(`features/presence/`)

- 共享 autoDispose `PresenceController`:页面 build 里 `track('owner', ids)` 登记,多页面**合并去重后一次请求**,45s 周期刷新;失败保留旧值不弹提示;间隔 `presenceRefreshIntervalProvider`(pumpApp 默认 override 成 null)。
- 文案 `presenceLabel()`:在线「● 在线」/ 离线「x 分钟前在线」(`formatLastActive`:刚刚/x 分钟前/x 小时前/x 天前)。
- 展示四处:消息列表头像绿点 / 聊天页标题小字 / 发现卡昵称旁 / 广场作者头像。
- 服务端语义、上限与分片细节见 [backend.md](backend.md)。

## UI 与构建环境(Windows)

- ⚠️ 照片上传用 `readAsBytes` + `MultipartFile.fromBytes`(Web 上 `XFile.path` 是 blob URL,不能用 `fromFile`);单张 ≤5MB 前端先拦。
- ⚠️ `pub add` 后提示 "requires symlink support" = 未开 Windows 开发者模式;**Android/Web 构建不受影响**,桌面 `-d windows` 需要开。
- ⚠️ **`app/android/gradle.properties` 的 `kotlin.incremental=false` 勿删**:pub 缓存在 C 盘、工程在 D 盘,Kotlin 增量编译缓存算跨盘相对路径会崩(`Could not close incremental caches ... different roots`);关掉增量是官方 workaround。
- `SystemNavigator` 在 `package:flutter/services.dart`(material 不导出)。

## 改完前端要生效

- ⚠️ **改代码后必须重打 APK 并覆盖安装**,模拟器/手机上旧包不会自己更新(2026-09-12 踩过:只改代码没打包,用户在旧包上复测以为没修好)。

## `dispose()` 里必须停掉录音/摄像头(2026-11-01)

- `_InputBarState.dispose()` 原来只取消计时器，没有调 `recorder.cancel()`：页面弹出后麦克风仍在采集，临时文件也不回收。录音逻辑现由 `features/chat/voice_record_controller.dart` 承担，`dispose()` 第一件事就是停设备。
- **规则**：任何持有设备句柄（麦克风 / 相机 / 播放器）的 State，`dispose()` 必须先释放句柄，再处理计时器与监听。
- **时间来源要可注入**：控制器用 `DateTime Function() now` 而不是硬编码 `DateTime.now`/`Stopwatch`，测试才能用假时钟驱动「满 1 秒」「60 秒自动结束」，不必真的等两秒。

## 错误上报必须早于 `runApp`(2026-11-03,A-4)

- `ErrorReporting.install()` 要在 `WidgetsFlutterBinding.ensureInitialized()` 之后、`runApp` **之前**调用:
  启动阶段的崩溃(读本地配置、建 Dio、TLS 预热)发生得比 `runApp` 早,装晚了就抓不到 ——
  而那恰恰是最该被上报的一类错误。
- 两条通道缺一不可:`FlutterError.onError` 只覆盖**框架内**错误(构建/布局/绘制),
  `PlatformDispatcher.instance.onError` 才覆盖**异步未捕获**错误(裸 `Future` 抛出的)。
- `FlutterError.onError` 里必须**先调原来的处理器**再上报,否则控制台红屏与日志消失,开发体验直接退化。
- 开关走 `--dart-define=ERROR_REPORTING=true`,**默认关**:测试与本地开发不该往生产日志灌垃圾;
  单测用 `install(forceEnabled: true, sender: 假实现)` 注入,不要依赖环境变量。
- 上报要**限流 + 去重**:渲染循环里抛异常一秒几百次,不限流等于自己 DDoS 自己
  (客户端每进程 20 条 + 同 message 去重,服务端还有 120 次/小时/IP)。

## 语音通话(2026-12-31 起,批次 4)

- **麦克风权限与 Android 配置**:通话前由 `permission_handler` 显式请求 `Permission.microphone`(`call_media_engine.dart::requestMicrophonePermission`);被拒抛 `MicrophonePermissionDenied`,主叫显示「需要麦克风权限」并回 `idle`,被叫显示「需要麦克风权限才能接听」并尽力 `call_reject`。`AndroidManifest.xml` 需要 `RECORD_AUDIO`(已有)、`MODIFY_AUDIO_SETTINGS` 与 Android 12+ 蓝牙路由的 `BLUETOOTH_CONNECT`;别加 `FOREGROUND_SERVICE`/通知权限(本期不做后台通话)。`permission_handler_android 13.x` 要求 `compileSdk 37`,`build.gradle.kts` 已显式设置,退回 36 会卡在 `checkDebugAarMetadata`。
- **生命周期:切后台/锁屏立即结束或拒绝来电并释放麦克风**:`CallController` 用 `AppLifecycleListener(onStateChange: handleLifecycleState)`,只处理 `paused`/`hidden`/`detached`:`connecting`/`inCall` 发 `call_end`,`ringingOut`/`inviting` 发 `call_cancel`,`incoming` 发 `call_reject`,然后释放媒体;`inactive`(权限弹窗)不处理。后台收到 `call_incoming` 时 `_handleIncoming` 直接自动 `rejectCall`,不展示来电 UI。
- **音频焦点中断即结束通话**:`FlutterWebRtcCallMedia` 通过 `audio_session` 配置 `voiceChat` 音频模式并监听 `interruptionEventStream`;`event.begin` 触发 `onAudioInterrupted` → 控制器在 `connecting`/`inCall` 结束通话并释放媒体。`audio_session` 不可用的平台吞异常,不阻断采集/播放。
- **`iceTransportPolicy: 'relay'` 必须固定**:`buildRtcConfiguration` 固定 `'iceTransportPolicy': 'relay'`(flutter_webrtc Android/iOS 都映射为仅 relay)、只采集/添加音频,不降级 P2P;`call_media_engine_test.dart` 守着配置断言。真实 relay 验收看 `getStats()` 选中的候选对。
- **全局常驻与释放**:`callControllerProvider` 是根级 `NotifierProvider`(不要放进页面或 autoDispose),`CallOverlayHost` 挂在 `MaterialApp.router.builder`;结束时统一走 `_releaseCallResources()` → `media.dispose()`(停轨、关连接、`setActive(false)`、扬声器复位)。持有设备句柄的状态 `dispose` 必须先停轨,见上方 `dispose()` 规则。

