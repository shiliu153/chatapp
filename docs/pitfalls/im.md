---
状态: 生效中
复核: 每次踩到新坑时
---

# 踩坑手册 · IM 与聊天

> 索引见 [README.md](README.md)。动 IM / 聊天 / 消息页 / 单设备登录相关代码前,先过一遍本文件。
>
> **状态(2026-11-08,backlog D-4)**:腾讯云 IM 分支已整体删除,下面标注「腾讯时代」的坑
> 只作历史参考(它们解释了现在的代码为什么这么写);现行链路 = Django `im/client.py`(语义层)
> → `im/self_client.py`(HMAC 内部 API)→ imserver(C++ WS/HTTP)。

## 凭据与代码位置(2026-11-08 起)

- 密钥:`chatapp/.env` 的 `IM_SELF_SECRET`(与 imserver 的 `IM_JWT_SECRET` 一致)、
  `IM_SELF_INTERNAL_SECRET`(与 imserver 的 `IM_INTERNAL_SECRET` 一致),**永不入代码/提交**。
- 传输层:`chatapp/im/self_client.py`(HMAC 内部 API,对外永不抛异常,失败返回 False 只记日志);
  语义层:`chatapp/im/client.py`(消息类型/灰条文案/系统通知身份,只转调 self_client);
  副作用任务:`chatapp/im/tasks.py`。
- 客户端抽象:`app/lib/im/`(`self_im_client.dart` 是唯一实现;Web 侧 `web/src/im/self/`)。

## userSig 生成(最大的坑)

腾讯用自家的 base64 变体,不是标准/URL-safe base64。正确流程:纯 JSON(ver/identifier/sdkappid/expire/time,sig 用**标准** base64 的 HMAC-SHA256)→ `json.dumps` → `zlib.compress` → 标准 base64 后替换 `+`→`*`、`/`→`-`、`=`→`_`;字符串会以 `*` `-` `_` 出现且不 strip 填充。2026-09-10 实测通过。

## REST 调用细节

- 格式:`https://console.tim.qq.com/v4/{service}/{command}?sdkappid=&identifier=&usersig=&random=&contenttype=json`(usersig 需 URL 编码)。
- ⚠️ `openim/sendmsg` 的 `identifier` **必须是管理员**(`administrator`),发送方靠 body 的 `From_Account` 指定;错用发送方身份 → `60010`。
- ⚠️ `im_open_login_svc/account_check` **别用来验签**:本应用下永远回 `70402 Invalid parameters`;验签一律用 `account_import`。
- ⚠️ 昵称同步接口是 `profile/portrait_set`(错名如 `profile_set_field` → `60008 request format error`);头像 Tag 必须是 **`Tag_Profile_IM_Image`**(写成 `Tag_Profile_IM_Url` → `40009 Invalid field`)。
- ⚠️ 管理员 kick:`im_open_login_svc/kick`(body `{"UserID": u}`),会作废该账号**所有历史 userSig** 并断开在线;**没有 `/logout` 接口**(调用回 60008)。

## 单设备登录(自研,不依赖腾讯)

- 产品规则:一个账号同时只允许一台设备在线,后登录的顶掉先登录的。腾讯控制台「单平台登录」实测**不可靠**(不下发踢信号),故自研。
- 后端:登录 `session_version+1` 写进 JWT claim,鉴权不一致回 **401 + `40101`**;重登写标记 `im:kick_pending:{uid}`(TTL 300s)+ 20s 兜底任务;`POST /im/user_sig` 见标记先**同步踢**再发新签名。
- ⚠️ **踢必须早于新设备建立 IM 会话**:做成「响应后异步踢」会把新会话一起踢掉,客户端误报「账号已在其他设备登录」(手测:登录后 1 秒内出现两次 `user_sig` = 被踢后静默重登)。不踢的话新设备 IM 登录被服务端拒绝(表现为 **6206**)。
- 客户端:`im_manager.dart` 对 **6206/70001** 重拉签名重试一次;被顶设备三条退出路径互为兜底——① `ImKickedOffline` 事件(即时,但腾讯下发不稳定)② 45s 登录态心跳 40101 ③ 下一次业务请求 40101。
- ⚠️ **40101 不能一刀切强退**:登录竞态中,旧令牌的在途请求会被拒——令牌 ≠ 本机当前令牌时,应**换新令牌重试**;凭证已空时收到 401 也要按被顶号收尾(否则前端兜底成「网络不给力」误导排查)。细节见 `app/lib/core` 与 [frontend.md](frontend.md)。
- 退出提示:`TokenStore.forceLogout(reason)` 记一次性原因,登录页首帧 SnackBar「账号已在其他设备登录,请重新登录」。
- ⚠️ **客户端必须读 `kicked` 帧里的 `reason`,别硬编码那句文案**(#789,2026-12-14):合法值只有
  `multi_device`(同端互顶)/ `banned`(封禁)/ `deleted`(注销)/ `revoked`(退出所有设备),
  文案映射见 `im_client.dart::kickedOfflineMessageFor` 与 `web/src/im/kick-reason.ts`;
  **未知值一律回落「其他设备登录」**,不许空白或崩(前向兼容)。改动前 App 完全不读 reason、
  Web 写死 `multiAccount`,于是「退出所有设备」被报成顶号 —— 光在服务端加值没用,三端要一起读。

## 消息类型(自定义消息白名单)

- **配对灰条** `match_notice`:配对成功给双方各发一条,`Desc`=「你们已互相喜欢,开始聊天吧」;经 `im/tasks.py::send_match_notice_one` 按**一个方向一条任务**发(`notify_match` 在建聊天权限的 `im_sync_pair` 之外给两个方向各入队一条)。任务体内先幂等补一次 `im_client.pair_add` 再发本方向,消掉「灰条先到 imserver → 未配对 40302 → 整任务重试」的竞态;配对已解除或已拉黑则记 warning 后放弃重试。**历史坑(2026-12-08 修)**:两个方向放在同一个任务里时,任一条失败会让整任务重试、已发出的那条被重发,用户看到两条一样的灰条。
- **封禁/解封** `ban_notice`(带 `level: light|heavy`)/`ban_lifted`:由 `moderation/services.py::log_ban_change` 入队;重封禁任务内**先发消息再踢下线**。
- **举报处理** `report_handled`:固定文案,不披露处罚细节;触发点 3 处(ops 已处理/快速封禁、admin save_model),全挂「首次处理」分支。
- **评论通知** `post_commented`:模板在 `im/client.py::POST_COMMENTED_TEMPLATE`;作者本人评论不入队。
- App 端拦截渲染:`tencent_im_client.dart::_kindOf` 白名单(归入系统通知灰条),**新增类型记得加**。

## Flutter SDK 客户端(tencent_cloud_chat_sdk 9.0.x)

- spec 早期写的 `tim_plus_flutter` 在 pub.dev **不存在**(已更正);只用底层 API,不引 `tencent_cloud_chat_uikit`。
- ⚠️ **构造 SDK 消息对象只能用 `V2TimMessage.fromJson({...})`**:默认构造函数会调 `TIMManager.getServerTime()` → 加载原生 dll → VM 测试直接崩。JSON 键名见 `test/im/tencent_im_client_test.dart`。
- ⚠️ **`V2TimImageElem.fromJson` 会读 `CommonUtils.appFileDir`**:VM 测试里构造图片消息前要 mock path_provider 通道 + `CommonUtils.init()`(见该测试文件 setUpAll)。
- 单聊 conversationID 前缀 `c2c_`;`sendMessage` 的 `id` 参数已废弃但 **web 分支只认它**,`id`+`message` 都传。
- 清未读用 `cleanConversationUnreadMessageCount`(`cleanTimestamp` 传最后一条的秒级时间戳 + `cleanSequence` 传 seq);废弃的 `markC2CMessageAsRead` 别用。
- `ChatMessage.timestamp` 统一毫秒(映射 SDK 秒 ×1000)。
- 该 SDK **无原生重发 API**:`ImClient.resend` 是默认实现 → 实现类必须 `extends ImClient` 而非 `implements`(implements 不继承具体方法)。
- 日志噪音:`E/imsdk ... community group not open |error_code:11000|` 无害(SDK 顺带拉群列表,本应用不用群),别当故障排查。
- 标题降级链:matchCache → IM 会话名(昵称同步后有效)→ 裸 id。

## 服务端资料同步(昵称 / 头像)

- 改昵称 → `im/client.py::set_profile_nick`(portrait_set);存量补 `python manage.py im_sync_nicknames`(幂等)。会话列表 `showName` 与聊天页标题兜底都靠它。
- 头像:照片过审(含 `AUTO_APPROVE=1` 上传即过审)→ `im/tasks.py::sync_profile(user, "avatar")`,绝对 URL 用 `MEDIA_BASE_URL` 拼。
- ⚠️ **改 `.env` / `im/tasks.py` 后 worker 必须重启**(env 与代码都只在进程启动时加载;踩过:runserver 自动重载而 worker 跑旧代码)。
- ⚠️ 换服务器/换域名后:改 `MEDIA_BASE_URL` → 重启进程 → 对全部有已过审照片的用户重刷一次头像(批量脚本见本节命令)。
- 系统通知账号 `system_notice`(昵称「系统通知」):新环境跑一次 `python manage.py im_setup_system_account`(幂等,已存在 7015 视为成功);缺失时封禁动作照常,只是消息发送失败记日志。

## 消息页 / 聊天页(前端细节)

- 消息页(2026-09-11 抖音式改版):最近联系人横滑条(前 10,不含系统通知)+「系统通知」置顶行 + 会话行;keys `chats.strip` / `chats.stripItem:{peerId}` / `chats.systemNotice` / `chats.tile:{peerId}`。`displayNameFor` 特判 `system_notice` →「系统通知」;**`systemNoticePeerId` 与后端 `im/client.py::SYSTEM_NOTICE_IDENTIFIER` 是跨栈契约,两边都别单改**。
- 聊天页(2026-09-12 微信式改版):方头像+气泡、时间条(`chat_items.dart::buildChatItems` 纯函数,间隔>5 分钟插一条)、长按菜单(复制/删除本机;**`showMenu` 定位必须用气泡自己的 context**——`ListView.builder` 的 itemBuilder context 是 sliver,要 `Builder` 包一层)、表情面板、＋面板发图、失败重发(不撤消息,红叹号 `chat.retry` 可点重发)。keys:`chat.time` / `chat.menu.copy|delete` / `chat.emoji.button|panel` / `chat.more.button|image` / `chat.retry` / `chat.image`。
- ⚠️ **ListTile trailing 里别用带 `alignment` 的 Container**:有界约束下会撑满整格宽,ListTile 直接断言崩溃;用 `Center(widthFactor: 1)` 或 SizedBox 包裹。

## 手测

- 代发消息:`python manage.py im_send --from uX --to uY --text "..."`(灰条 `--notice`,账号须已导入);重演配对 `dev_reset_pair --a u8 --b u12`(清滑卡+配对,**不清** IM 聊天记录)。
- 单设备登录手测:两台模拟器先后登同一账号 → 后登录端正常,先登录端应即时/≤45s 退回登录页带提示。
- 批量重刷 IM 头像(换服务器/换域名后 `MEDIA_BASE_URL` 变了才需要):直接调任务函数,不必等 Celery worker。

```bash
python manage.py shell -c "
from django.contrib.auth import get_user_model
from im.tasks import sync_profile
ids = list(get_user_model().objects.filter(photos__status='approved').distinct().values_list('id', flat=True))
for uid in ids:
    sync_profile.run(uid, 'avatar')
print('done', len(ids))
"
```

## 自建 IM(2026-10-20 起)

- **协议**:WS 首帧必须是 `auth`(token 放帧里,不放 URL);`send` 必须带 `client_msg_id`(1–64 字符),重发复用同一个,服务端靠 `UNIQUE(from_id, client_msg_id)` 去重。
- **seq 语义**:`seq` 是「一对会话」共享的单调序号,不是全局、也不是每用户;客户端按 `seq` 排序,不要用时间戳。
- **已读回执的视角别搞反(2026-11-04)**:`im_conversation_state.read_seq` 是「**我**读到哪」,存在**我**那一行;对端要看的是**我的**这一行,所以在**对端**视角叫 `peer_read_seq`(`GET /im/api/conversations` 的字段)。判定永远是「**我方**消息 `seq <= peer_read_seq` = 已读」;`unread`(我没读的条数)是另一条链路,两者不能互相推导。下行 `read` 帧里的 `peer` 是**读消息的那个人**,不是「会话对面的人」—— 名字很容易想反。广播的 `seq` 必须**回读实库**(`GREATEST` 之后的值),不能直接用请求里带的 seq,否则乱序到达的旧帧会把已读状态推回去。
- **单设备互踢**:新连接先踢旧连接;被踢端收到 `kicked` 后**必须停止重连并强退**,否则两台设备会互相顶号。
- **灰度不能跨后端**:A 在自建、B 在腾讯时双方消息都收不到;灰度名单只能放隔离测试号,真实用户一次性全量。
- **Redis 不可用时鉴权 fail closed**:在线态可降级到进程内 Map,但封禁键查不到时拒绝新连接,避免封禁被绕过。
- **图片要两步,且 URL 有前缀白名单(2026-10-26 起)**:自建后端发图先调 `POST /api/v1/im/images` 落盘拿 `url/thumb_url`,再把它们放进 WS `send` 帧(`kind=image`);imserver 会校验两个 URL 都必须以 `IM_MEDIA_PREFIX` 开头,否则 `42201`。所以部署时 `IM_MEDIA_PREFIX` 必须等于 Django 的 `MEDIA_BASE_URL + /media/chat/`,且它是**必填项**(没配 imserver 起不来)。客户端按 `capabilities.image` 决定是否显示入口。
- **图片没有机器审核**:上传即发,靠 ops `/ops/chat-images/` 人工抽审 + 举报兜底;接云内容安全前,这在「开放注册/上架」前提下是上线阻断项(本项目已定位为**个人项目、不对外发行**,该条移出批次,见 backlog §4.1/§4.2)。
- **Nginx**:`/im/ws` 必须 `Upgrade` + `Connection: upgrade`,并设 `X-Real-IP`(服务端用它做限流);`proxy_read_timeout` ≥ 90s。
- **回退**:改 `IM_BACKEND=tencent` 只影响下一次登录;要立刻止血先停 imserver,再让用户重启 App。
- **连接池必须做存活探测(2026-10-26 事故)**:MySQL `wait_timeout=28800`(8h)会掐掉空闲连接;池若只管「借出/归还」、不 ping,死连接会被反复借出,之后**每条 SQL 都报 `Lost connection`**——`readyz` 503、发消息 50001、`/internal/blacklist` 变成 422(被 catch 包成「参数不合法」),而进程、WS、鉴权全都正常,极难从表面看出来。修法:`MysqlPool::acquire()` 在连接空闲超过 `IM_DB_IDLE_PING_MS`(默认 5000)时先 `mysql_ping`,失败就 `clear_stmt_cache` + 关掉 + 重连;`Lease::query` 遇到 2006/2013/2055 立即丢弃连接(放回空槽位,下次 acquire 重连)。
- **`readyz` 503 就是 DB 挂了**:它跑 `SELECT 1`,不是只看进程;上线后必须有人/有探针盯它(这次 503 挂了 3 天没人发现,因为没人监控)。
- **DB 线程池里的异常会 std::terminate**:`boost::asio::post(db_pool_, ...)` 的 lambda 一旦抛异常,进程直接死。所以统一走 `WsSession::run_db()`(捕获后回一条 50001),不要在 lambda 里裸调会抛的 DB 函数。
- **测试的构建产物不进仓库工作区(2026-12-14,#785)**:三条 imserver 门禁都把宿主仓库 bind-mount 到 `/src`,而 `imserver/scripts/test*.sh` 现在默认 `cmake -B /build`(`/build` 是容器内路径,不在任何挂载里)。此前的 `/src/build` 会往工作区造一份 ~301 MB 的 `imserver/build`(`git status` 脏、磁盘被吃),更坏的是这份**增量产物会被后面的 e2e / 集成门禁当缓存复用**,「该干净构建的时候没干净」。要复用就显式给同一个 `IM_BUILD_DIR` 并挂卷(`-e IM_BUILD_DIR=/build-cache -v im-build:/build-cache`)。**注意 `docs/standards/cpp.md` 与 `docs/ops/imserver.md` 里还有写 `-B /src/build` 的单条用例调试命令**(docs 栈,另一单收口),照抄会在工作区里重新造出 build 目录 —— 把那两条命令的 `-B` / `--test-dir` 换成同一个 `IM_BUILD_DIR` 即可。

## 聊天图片签名(2026-10-26)

- **生产 nginx 没有 `secure_link` 模块**:宝塔的编译参数只有 `--with-http_auth_request_module`。照抄网上的 `secure_link` 配置会在 `nginx -t` 报 unknown directive;正确做法是 `auth_request` → Django `GET /api/v1/im/images/auth`(见 `imserver/deploy/nginx-media-sign.conf`)。
- **签名必须在读时生成**:把带签名的 URL 写进 `im_message.body`,24h 后历史消息会永久 403。imserver 落库前统一 `MediaSigner::canonical()` 去掉 query,推送/历史/会话列表再现签;`body.image.url` 里出现 `?e=&s=` 说明写时规范化被绕过了。
- **两端密钥不一致 = 所有聊天图片 403**:先比对 Django `.env` 与容器环境里的 `IM_MEDIA_SIGN_SECRET`(以及 `IM_MEDIA_SIGN_TTL`),再去查 nginx —— 其它图片(头像/广场)正常、只有 `/media/chat/` 403,基本就是这里。
- **签名 URL 每小时稳定**:`e` 按整点对齐 + TTL,所以同一小时内同一张图的 URL 不变(浏览器缓存有效),但**不要把它持久化到客户端数据库**——超过 24h 就会 403,重进聊天页拉历史即可刷新。
- **清理命令默认 dry-run**:定时任务必须显式 `--apply`;删文件不可逆,第一次先跑不带 `--apply` 看汇总。清理后图片 404、聊天显示占位是预期行为。
- **nginx `alias` 会吃掉 location 前缀(2026-10-26 部署实测)**:`location ^~ /media/chat/ { alias .../media/; }` 会把 `/media/chat/` 整段替换掉,实际去找 `media/2026/10/x.jpg` —— 验签通过但 404。alias 必须写成 `.../media/chat/`。另外别用 `sed s#media/#media/chat/#` 批量替换:通用 `location ^~ /media/` 的 alias 会被一起改掉,用户头像与广场图立刻全 404。
- **上传落盘路径别重复拼 `chat/年/月`(2026-10-26 部署实测)**:`ChatImage.file` 的 `upload_to` 已经是 `chat/%Y/%m/`,视图里再传 `chat/{month}/{stem}.jpg` 会落成 `media/chat/2026/10/chat/2026/10/x.jpg`;测试只断言了前缀所以没红。正确写法是只给文件名,并用 `assertRegex(image.file.name, r"^chat/\d{4}/\d{2}/...")` 兜住。

## 聊天语音(2026-10-27)

- **语音上传 503 + `50302` 现在只有一种成因 = 服务器没装 ffmpeg**(2026-11-16 M-3 起):转码槽被别的上传占着**不再回 503**,而是回 `202 + status=pending`,由 Celery worker 排队转码,客户端轮询 `GET /im/voices/{id}`(聊天语音)或 `GET /users/me/voice`(资料语音)。看到「客户端一直拿到 `pending` 不变 `ready`」先查 worker 有没有起、`bulk` 队列有没有积压:`python manage.py voice_transcode_cleanup` 默认 dry-run 能看出攒了多少残骸。
- **语音上传 503 + `50302` = 服务器没装 ffmpeg**:`shutil.which("ffmpeg")` 或 `ffprobe` 任一缺失就 fail closed(不静默降级,避免 Web 的 webm 存进去后 iOS 播不了)。先 `ffmpeg -version && ffprobe -version`;宝塔软件商店或 `apt install ffmpeg` 安装后无需重启 Django。
- **语音文件被当孤儿删掉**:`im_media_cleanup` 的孤儿扫描以「库里 known 集合」判断,新增语音后**必须**把 `ChatVoice.file` 并进 `known`;漏了会在 24 小时宽限期后把正常语音全删掉(图片已有同款坑)。`test_orphan_scan_keeps_known_voice` 专门兜这个。
- **统一转 m4a 是跨端播放的前提**:Chrome/Firefox 的 `MediaRecorder` 出 webm/opus,iOS 的 AVPlayer 播不了;服务端 ffmpeg 统一转 AAC 后存储格式唯一。**不要**改成「原样存」——Web→App 的语音会静默无声。
- **时长以 ffprobe 为准**:客户端 `duration_ms` 只用来交叉校验(差 >2 秒拒绝),否则改个请求就能把 10 分钟音频塞进来。App 的 `record` 与 Web 的 `performance.now()` 在正常路径上都只差几百毫秒。
- **`upload_to` 已含 `chat/voices/%Y/%m/`**:与图片一样,保存时只传文件名,否则会落成嵌套的 `chat/voices/2026/10/chat/voices/2026/10/...`。
- **语音上传 400「只支持 M4A/AAC/WebM/OGG」的两种真因(2026-10-27 上线实测)**:① App 用 Dio 的 `MultipartFile.fromBytes` 传 `.m4a`,mime 包查不到该扩展名 → 实际发的是 `application/octet-stream`;② Web 的 `Blob.type` 是 `audio/webm;codecs=opus`,服务端精确匹配白名单会拒。修复:服务端 `voice.base_content_type()` 先按 `;` 截断再小写;App 显式 `contentType: DioMediaType('audio','mp4')`;Web 构造 Blob 时 `type: mimeType.split(';')[0]`。**mock 测试发现不了**,必须用真实客户端或 `curl -F "file=@x.m4a;type=audio/mp4"` 验一次。

## 资料语音签名(2026-11-16,第五轮审计 L-7 的 backend 半边)

- **签名与强制已同批上线(2026-11-21)**:Django 自 2026-11-16 起对 `voice.url` 发带 `e`/`s` 的限时地址,`/media/voices/` 也在 `im/media_sign.py::SIGN_PATH_PREFIXES` 里;生产 nginx(宝塔形态,`/www/server/panel/vhost/nginx/chat.shiliu153.cn.conf`)的 `location ^~ /media/voices/` 到 2026-11-21 才补上 `auth_request`,同一天后端也升到带签名的版本,于是裸 URL 从「能下载」变成 **403**(实测:裸 / 篡改 / 过期 403,有效签名 200)。**顺序错了会出事**:只补 nginx 而代码还是旧版(不签发 `e`/`s`)时,所有资料语音会立刻 403 —— 我们 2026-11-21 就是这样试出来的,当场回滚后才随新版本一起上。验收要分开看:后端能自证「签名对/过期/篡改 403」,「无签名 403」要 nginx 收口之后才成立
- **白名单只有一处,别加第二套判定**:可签/可验的前缀在 `SIGN_PATH_PREFIXES`(`/media/chat/` + `/media/voices/`),`media_sign.verify` 与视图 `im/views.py::image_auth` 都走 `is_signable_path()`。新增一类需要签名的媒体时**只改这个集合**,不要在视图里再写 `path.startswith(...)` —— 两套判定迟早不一致,表现是「签得出、验不过」或「把资料图/广场图放进来」。
- **资料语音与聊天语音是两件事**:资料语音(`users.ProfileVoice`,`/media/voices/`)签名在**响应时**由序列化器 `ProfileVoiceSerializer.get_url` 现签,不进库、不需要请求上下文;聊天语音(`im.ChatVoice`,`/media/chat/voices/`)在 `im/views.py::upload_voice` 与 `ChatVoice.signed_file_url` 里签。两处都调 `media_sign.sign_url`,别把 URL 写进库 —— 过期后历史录音会永久 403。

## 会话版本与配对校验(2026-10-28)

- **旧 token 重连 40101 = 会话版本没同步**:token 里的 `sv` 必须等于 `im_user.session_version`。同步有两条路径:登录后的 Celery 任务 `sync_session_version`,以及 `POST /im/user_sig` 里签发前的同步调用(失败直接 503,不签发)。排查顺序:Django 日志里 `set_session_version` 是否失败 → `im_user.session_version` 是否是旧值 → token 是否带 `sv`(老 token 的 `sv=0`,过渡期放行)。
- **所有消息 40302「无法发送」= 没跑 `im_sync_pairs`**:H4 之后 imserver 只允许 `im_pair` 里的两人互发。上线新版本后必须立刻 `python manage.py im_sync_pairs`(幂等,可反复跑);本地手测/造数也要先配对,`im_send` 不再能对任意 uid 代发。
- **收件人必须先存在**:发送时不再 `ensure(to)` 建行;给不存在的 uid 发消息返回 42201,不会产生 `im_user` 垃圾行。测试里用 `_support.ensure()` / `auth()` 先建号。
- **系统通知豁免配对**:`from=0` 的灰条/系统通知不查 `im_pair`,但收件人仍必须存在。
- **`known_` 缓存与测试清库**:DB 测试 `reset()` 删完 `im_user` 后必须 `users().clear_cache()`,否则 `ensure()` 以为用户还在、跳过插入,后续 `get()` 查不到行(2026-10-28 实测踩到,表现为系统通知 42201)。
- **迁移 SQL 注释里不能有分号**:`imserver/src/migrate.cpp` 的 `apply_sql` 按 `;` 粗暴切分,注释里出现 `;` 会把后半行当 SQL 执行,报 `You have an error in your SQL syntax`。注释用中文句号或换行,别用分号。

## 入口防护:L9(2026-10-28)

- **绕过 nginx 直连 9100 也伪造不了 `X-Real-IP`**:只有直连对端命中 `IM_TRUSTED_PROXIES`(默认 `127.0.0.1,::1`,支持 CIDR)时才采信这个头,否则一律用真实对端地址;头里是 `1.2.3.4, 5.6.7.8` 这种拼接串也回退。排查「同一 IP 连接数/鉴权限流不符合预期」时,先确认 nginx 与 imserver 是否同机(同机走回环,天然可信),再看这个列表,别只盯 nginx 配置。压测脚本 `bench_ws.py` 直连回环伪造多 IP 仍然有效。
- **`IM_ALLOWED_ORIGINS` 不配 ≠ 全放行**:没配白名单时按同源兜底(`Origin` 的 host[:port] 必须等于 `Host` 头),跨站页面在 WS 握手阶段被 `403 40301 origin not allowed` 拒掉;原生 App 不发 `Origin`,仍放行。站点换域名/上 HTTPS 后要同步改这个值,否则浏览器 WS 会直接握手失败(前端表现是「连不上聊天」,不是 401)。
- **监听 `0.0.0.0` 会直接启动失败**:`IM_LISTEN_WS`/`IM_LISTEN_HTTP` 是非回环地址时必须显式 `IM_ALLOW_PUBLIC_BIND=1`。这是防止部署时手滑把 9101 内部接口(HMAC + 回环保护)暴露到公网的最后一道闸;容器与测试脚本都用 `127.0.0.1`,不受影响。
- **「内部接口只允许回环」在容器里不成立**(2026-11-03,H-1):Compose 部署时 Django 从 `172.28.0.x` 访问 `imserver:9101`,源地址不是回环,旧逻辑让 `/internal/*` 全 403 —— 表现是 `user_sig` 503、配对/封禁/踢人静默失败、发消息 40302「聊天全挂」。现在来源判定改为 `IM_INTERNAL_ALLOW`(默认 `127.0.0.1,::1`,支持 CIDR),**HMAC 照旧校验**;容器部署写 compose 子网。救火时千万别直接删掉来源校验或把 9101 发布到宿主机。
- **e2e 的共享实例认证桶是 1000/100000,不是生产默认值**:`scripts/test_http.sh` 为了让几十条 WS 握手互不拖累,把 `IM_AUTH_RATE`/`IM_AUTH_BURST` 抬上去了(#701),所以**别拿共享实例验证「桶会拦」** —— 那个口径下永远拦不住。「每 IP 认证桶真的回 42901」由 `scripts/test_auth_rate.sh` 另起的低阈值实例(`IM_AUTH_BURST=3`,端口 19200/19201)钉住,它跑完即杀,不碰共享实例;改动这个用例后务必做一次反向验证(`IM_AUTH_TEST_RATE=1 IM_AUTH_TEST_BURST=60` 跑必须红;阈值走独立变量名,别读共享实例已导出的 `IM_AUTH_RATE`/`IM_AUTH_BURST`),否则很可能写出一条恒绿断言。认证桶只在 WS `auth` 帧上,`/im/api/*` 没有这一层。
- **`auth_buckets_` / `profiles_` 有上限**:前者 2 万条(先淘汰 10 分钟空闲桶,再整体清空),后者 10 万条;整体清空只丢一个限流窗口,日志里会出现 `auth_buckets_reset`,属于预期兜底,不是故障。启动日志里的 `trusted_proxies_empty` 则相反 —— 说明可信代理被显式置空,nginx 反代时全站会挤在 `127.0.0.1` 一个 key 上,单 IP 连接数/鉴权限流会误伤正常用户。

## 第二轮安全整改(2026-10-29)

- **HTTP `/im/api/*` 与 WS 同口径校验会话版本**:`HttpApi::authenticate()` 在验签、过期、封禁键之外,还要比对 token 的 `sv` 与 `im_user.session_version`,判定收敛到 `auth/token.cpp::session_version_matches()` 一处。`sv=0` 是 2026-10-28 之前签发的旧 token,过渡期放行(最多 24 小时自然过期)。**只修 WS 不修 HTTP 等于没修** —— 被顶下线的旧设备仍能用旧 token 翻全部历史与搜索,验收要分别打 WS 和 `/im/api/conversations`。
- **HTTP 读接口按账号限流**:`RateTable read_table_{2.0, 40.0}`(120/min、burst 40)覆盖 `/conversations` 与 `/messages`,`search_table_{1.0, 20.0}` 保留更严的独立桶;超限 429 + `42901`。`RateTable` 有 4096 条上限,先淘汰 10 分钟空闲 key,仍满则整体清空并记 `rate_table_reset` —— 只丢一个限流窗口,不会跟着任意 uid 涨内存。
- **`parse_uid` 必须整串数字**:`std::stoull("12abc")` 会成功返回 12,`u12abc` 于是被当成 uid 12。现在要求 `u` 之后全是 ASCII 数字且长度 ≤20,`handle_send` 也复用它,不合法统一 42201。新增用例在 `tests/integration/test_internal.py`。
- **`IM_MEDIA_SIGN_SECRET` 缺失只告警不 fatal**:本地/测试不配也能跑,但生产漏配会让图片/语音 URL 不带签名,经 nginx 验签后全部 403。启动日志出现 `media_sign_disabled` 就是漏配,不是普通 warning。

## 多端在线(2026-11-08,批次 K)

- **`self_read` 不是「对端已读」,混用就是假已读**:多端之后一个账号可以同时有 `app` 与 `web` 两条连接,「**我**在另一台设备上读到 seq」用独立下行帧 `self_read` 同步(收帧人 = 我自己的其他端,不含发起的那条)。收帧端只清自己这边的未读,`peerReadSeq` **一律不动**。下行 `read` 帧的语义是「**对端**读到 seq」,发给自己的另一台设备会被读成「对方已读」—— 表现为对方红点莫名消失、自己的未读不动。两个帧必须同时发:`read` 只给对端,`self_read` 只给自己的其他端(`ws_server.cpp::handle_read`)。
- **删会话不通知对方,只同步自己的其他端**:`conversation_delete` 是**按 uid 的软删**(`im_conversation_state` 每个 owner 一行),所以另一端必须靠 `conversation_deleted` 帧把列表里的这条移除;而这个帧**只发给本人的其他端**,绝不发给对方 —— 删会话是单方行为,对方不该知道,更不该因此丢记录。别图省事用 `send_to`(那是按 uid 扇出全部端),用 `SessionRegistry::send_to_other_clients`。
- **`self_read` 的 seq 必须是回读实库后的值**:与下行 `read` 同口径(`GREATEST` 语义),拿请求里带的 seq 会让乱序/重复的旧帧把另一端的已读位置推回去。
- **会话版本按端存**:`im_device_session(user_id, client_type, version)`,token 的 `sv` 只与**本端**那一行比(`ct` 缺省按 `app`);某个端从没登录过 = 没有那一行 = 带 `sv` 的 token 一律 40101。`im_user.session_version` 只是回退兜底,别再拿它排查 40101。

## 语音通话 `call_*` 信令(2026-12-31,批次 1)

- **旧 `IM_MAX_FRAME=8192` 装不下带候选的 SDP**:offer/answer 带 ICE 候选后很容易超过 8192 字节;imserver 代码默认已在 `config.h` 提到 `65536`,但 `.env` 里显式写的 `IM_MAX_FRAME=8192` 会覆盖默认值 —— 表现是通话在 offer/answer 阶段帧读取失败/断连(连带其它 WS 帧)。生产 `/www/server/imserver/imserver.env` 已改 `65536`(见 [voice-call.md](../ops/voice-call.md) §4.2);单条 `call_signal.signal` 另有 `IM_CALL_SIGNAL_MAX_BYTES=16384` 上限,超限静默丢弃。
- **绑定连接用 `session_id`,不要用 `(uid, client_type)`**:同账号可以 App+Web 同时在线,同端重连后 `(uid, client_type)` 相同但 `session_id` 已变。`call_invite` 绑定主叫发起连接,`call_accept` 绑定第一个成功接听的连接;`call_cancel`/`call_end`/`call_signal` 只接受绑定连接,被叫其它设备只收 `answered_elsewhere`。`on_close` 必须先 `registry_.unregister(...)` 再 `calls_.on_disconnect(uid, session_id)`（`ws_server.cpp` 已按此顺序）,否则 ringing 时判断不出「被叫已无支持通话连接」;更不要按 `uid` 扇出控制结果,会把同账号另一台设备一起误伤。
- **能力在 `auth` 握手时声明,漏声明就收不到来电**:`auth.data.capabilities` 必须含 `call_audio`(App/Web 已默认带);未声明/老版本/非数组的连接不会被响铃(邀请返回 `42201`「对方不在线或版本不支持语音通话」),自己发 `call_invite` 也回 `42201`「当前客户端不支持语音通话」。能力只在 auth 帧解析,重连/换端要重新声明;未知能力值忽略。
- **`call_signal` 无 `id`、不 ack、失败静默丢弃**:服务端只在通话已 `accepted` 且发送方是绑定连接时把 `signal` 单播给对端;非对象、`signal` 序列化超 `IM_CALL_SIGNAL_MAX_BYTES`、发送过频(20 帧/秒突发 40)、通话不存在/未接听/发送方非绑定连接一律静默丢弃,不回错误帧。五个控制帧(`call_invite`/`call_accept`/`call_reject`/`call_cancel`/`call_end`)才带 `id` 并等 ack;失败错误帧带同一个 `id` 时客户端只失败对应请求。所以客户端要等 `call_answered` / `call_accept` 的 ack 后再发 offer/answer/candidate(提前发的信令到服务端会被丢),并自己缓存早到的对端信令。
