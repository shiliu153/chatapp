# 昵称唯一(布隆过滤器实时预检)与二维码互加好友 — 设计

- 状态:**设计已定,待开工**(2026-12-14 拍板)
- 拍板人:主人(四个岔路口逐条选定,见 §2)
- 相关:[实施计划](../plans/2026-12-14-nickname-unique-and-qr-friend.md)、
  [接口文档](../../api/README.md)、[后端踩坑](../../pitfalls/backend.md)、
  [口径地图](../../standards/sources-of-truth.md)、[superagent 工单闭环](2026-11-07-superagent-dev-workflow-design.md)

## 1. 背景与目标

### 1.1 现状事实(2026-12-14 实测,不是假设)

| 事实 | 证据 |
|---|---|
| 昵称**没有唯一约束**,只受「≤20 字 + 违禁词 + strip」约束 | `chatapp/users/models.py:174`(纯 `CharField`)、`chatapp/users/serializers.py:451-469`(`validate_nickname` 只查违禁词) |
| 「注册」= 手机号准入登录(白名单 + 每账号 PIN),**不存在自助注册页**;昵称是在登录后的资料完善页填的 | `chatapp/accounts/views.py:236`(`sms_verify` 只建 `User`,不建 `Profile`)、`app/lib/features/onboarding/onboarding_page.dart`、`web/src/features/onboarding/OnboardingPage.vue` |
| 昵称的**唯一写入点**是 `PATCH /api/v1/users/me` | `chatapp/users/views.py:62-105` |
| 唯一的关系模型是**配对** `discovery.Match`(互滑喜欢产生),IM 发送权限由 `im_pair` 兜底 | `chatapp/discovery/models.py:64-116`、`chatapp/discovery/views.py:351-362`、`chatapp/im/tasks.py::send_match_notice_one` |
| **没有任何二维码 / 好友申请相关代码** | 全仓 grep `qrcode`/`qr_code`/`二维码` 只命中一份归档设计 |
| App 无 `qr_flutter` / `mobile_scanner`,Web 无 `qrcode` 依赖 | `app/pubspec.yaml`、`web/package.json` |
| 共享状态一律走 Redis(django_redis;测试用 DB 15、broker 14),不引入 LocMem | `chatapp/config/settings.py:201-230` |
| 生产 DB 是 **MySQL 8**(CI 同为 `mysql:8.0`);**MySQL 不支持部分/条件唯一索引** | `docker-compose.ci.yml`、`chatapp/config/settings.py` |

### 1.2 目标

1. 昵称在**全站唯一**,注册/资料完善页输入时**实时**提示「可用 / 已被使用」,判定的重活由**布隆过滤器**承担,数据库唯一索引是最终真源。
2. 每个用户有**自己的二维码**,对方扫码后可以**发起好友申请**,本人确认后双方成为配对、可以聊天。
3. 两件事都不降低既有门禁:接口文档、OpenAPI、错误契约、注释覆盖、`scripts/verify.sh` 全绿照旧。

### 1.3 非目标

- **不做**「多昵称 / 昵称抢注高价回收 / 昵称改名卡」等运营玩法。
- **不做** Web 端摄像头扫码(见 §2 决策 4),Web 只展示自己的二维码 + 处理好友申请。
- **不做**手机号/微信号搜索添加好友(本期只有二维码一条入口)。
- **不改** IM 协议帧,`im_pair` 的写入路径完全复用现有 `pair_add`。

---

## 2. 决策记录(2026-12-14 主人拍板)

| # | 问题 | 决定 | 影响 |
|---|---|---|---|
| 1 | 昵称重复判定口径 | **原样严格唯一**:`strip()` 之后逐字节比较;大小写、全半角视为不同昵称 | 不需要归一化列,索引直接建在 `nickname` 上;省掉全角/大小写折叠的隐藏语义 |
| 2 | 存量重名怎么处置 | **迁移脚本自动改名**:保留最早注册的,其余依次加 `-2` / `-3` 后缀 | 迁移里先清洗再建约束,一次 `migrate` 到位;改名会影响存量用户,必须写进 Release notes |
| 3 | 扫码后「互相添加」的语义 | **好友申请制**:扫码方发起申请,被扫方**同意后**才建 `Match` | 新增 `FriendRequest` 模型 + 收件箱 + 通知;比「直接配对」多一单(但防骚扰与用户预期都更对) |
| 4 | 二维码覆盖端 | **App 显示 + 扫码;Web 只显示**(不做摄像头扫码) | Web 只引 `qrcode`(出图),不引扫码库;Web 端收到申请可处理 |

---

## 3. 需求一:昵称唯一 + 布隆过滤器实时预检

### 3.1 唯一性真源:数据库表达式唯一索引

**真源只能是数据库。** 应用层「先查再写」在并发下必然漏(两个请求同时通过 `exists()` 检查),而昵称是用户可见的身份标识,重复昵称会让「搜昵称找人」直接歧义。

MySQL 的两个坑决定了写法:

1. **MySQL 不支持部分唯一索引**(`UNIQUE ... WHERE status='x'`)—— Django 的
   `UniqueConstraint(condition=...)` 在 MySQL 上会抛 `NotSupportedError`。
2. `Profile.nickname` 是 `blank=True`,**存量有大量空串**(资料没填完的账号)。普通
   `UNIQUE(nickname)` 会让「第二个空昵称账号」插入失败。

解法:对 `NULLIF(nickname, '')` 建**函数索引**(MySQL 8.0.13+ 支持;`NULL` 在唯一索引里可以重复):

```python
models.UniqueConstraint(
    expressions=[NullIf(F("nickname"), Value(""))],
    name="uniq_profile_nickname",
)
```

语义正好是:空串 → `NULL` → 允许多行;非空昵称 → 严格唯一。

> **备用方案 B**(仅当 CI/MySQL 8 上 `migrate` 报函数索引不支持时启用):新增
> `nickname_key = CharField(max_length=20, null=True, unique=True)` 影子列,`save()` 里同步,
> 迁移把空串写成 `NULL`。计划 Task 1 里给了完整代码,不在这里展开。选 A 的理由是 A 没有
> 「两份昵称可能不一致」的漂移风险。

### 3.2 布隆过滤器在链路里的位置

布隆过滤器**不是**真源,它的唯一职责是**用一次 Redis 往返回答「这个昵称一定没被占用」**:

```
注册/改名输入框(debounce 400ms)
   → GET /api/v1/users/nickname/available?nickname=...
        → 本地格式校验(长度 / 违禁词 / 不可打印字符)   ← 不查库
        → 布隆过滤器 exists(nickname)?
             False → 一定可用(直接返回 available=true)      ← 零 DB 查询
             True  → 可能被占用 → 精确查 DB(排除自己) → 返回真值
   → 提交 PATCH /users/me → 数据库唯一索引兜底(并发也只可能一条成功)
```

**正确性论证(三条,缺一不可):**

1. **无假阴性靠写入路径保证。** 每次昵称写入成功(创建/改名/迁移/种子脚本)都要把新昵称
   `add()` 进过滤器 —— 挂在该事务的 `on_commit` 上(与 IM 灰条同口径),失败只记日志。
   只要不违反这一点,过滤器说「不存在」就真的不存在。
2. **假阳性只是多一次 DB 查询。** 布隆过滤器无法删除 —— 用户把昵称从 `小明` 改成 `小红`
   之后,`小明` 会永远留在过滤器里。此时新用户查 `小明` 会命中,回查 DB 发现没人用,
   仍然返回「可用」。所以**残留只花性能,不影响正确性**。这也是为什么「命中」绝不能直接判占用。
3. **过滤器说「存在」时必须以 DB 为准**,因为假阳性率不是 0(默认 1e-4)。

**降级:** Redis 不可用 / 过滤器还没建好(哨兵键缺失)→ 接口直接查 DB,响应里
`degraded=true`,客户端**不展示**绿色「可用」勾(避免在降级期给出乐观暗示),但也不阻塞提交。
降级路径永远是「慢但正确」,不会变成「快但错」。

### 3.3 参数与键名

| 项 | 值 | 依据 |
|---|---|---|
| 键 | `users:nickname:bloom:v1` | 带版本号:参数变化时换 `v2`,老键自然过期,不需要停机 |
| 就绪哨兵 | `users:nickname:bloom:v1:ready` | 缺它 = 过滤器不可信,走降级 |
| 容量 `n` | 200000(`NICKNAME_BLOOM_CAPACITY`) | 个人项目量级;留 10 倍余量 |
| 误判率 `p` | 1e-4 | 位数组 ≈ 0.46 MB,哈希 13 次;Redis 内存可忽略 |
| 哈希 | `blake2b` 双哈希 `(h1 + i·h2) % m` | 无新依赖(stdlib),`person=` 区分两个盐 |
| 重建 | `python manage.py nickname_bloom_rebuild` | 上线后必跑一次;改名残留过多时随时可跑(幂等) |

容量逼近上限时(`add` 计数超过 `n`)打 warning 运维告警口径记为「该换 v2 了」,本期不做自动扩容。

### 3.4 接口契约

`GET /api/v1/users/nickname/available?nickname=小明`(需要鉴权,限流 `nickname_check`)

| 字段 | 类型 | 说明 |
|---|---|---|
| nickname | String | 回显 strip 之后的值 |
| available | Boolean | 是否可用 |
| reason | String \| null | 不可用原因:`taken` / `blocked_word` / `too_short` / `too_long` / `invalid_char` |
| degraded | Boolean | 是否走了 DB 兜底(布隆过滤器不可用) |

- **不抛 4xx**:输入不合法也返回 `200 + available=false`(输入框要逐字提示,不是错误页)。
- **排除自己**:编辑资料时原昵称对自己算可用,否则用户会看到「你自己被占用了」。
- 提交侧(`PATCH /users/me`)才是硬拦截:撞唯一索引 → `409 + 40902`。

### 3.5 存量重名清洗(迁移内自动执行)

规则(与决策 2 一致):

1. 按 `id` 升序,`nickname` 相同的组里**保留 id 最小的那个**(注册最早)。
2. 其余依次改成 `原名-2`、`原名-3`…;若目标名已被占用继续递增;总长超 20 时把原名截短再拼后缀。
3. 递增 100 次仍冲突(理论上不可能)则退化为 `原名-u{user_id}` 并记日志。
4. 空串不参与(它们映射 `NULL`)。

落地形态:**迁移先 `RunPython` 清洗、再 `AddConstraint`**(`atomic = False`,MySQL 的 DDL 不可回滚)。
同一份函数也被 `python manage.py nickname_dedupe --dry-run` 复用,人在执行迁移前可以先看改名清单。

### 3.6 故障模式表

| 场景 | 行为 | 用户看到 |
|---|---|---|
| Redis 挂 | `degraded=true`,DB 直查 | 结果正确,但没有「可用」绿勾 |
| 过滤器没建好(新环境) | 同上,并打 warning | 同上 |
| 两个请求同时提交同一昵称 | 后者撞唯一索引 → `409/40902` | 「这个昵称刚被别人用了,换一个」 |
| 改名残留导致假阳性 | 回查 DB → 判可用 | 正常 |
| `on_commit` 里 `add()` 失败 | 只记日志,提交照常成功 | 正常;下一次重建自愈 |
| 存量重名 | 迁移内自动加后缀 | 这些用户昵称变了,Release notes 说明 |

---

## 4. 需求二:二维码互加好友

### 4.1 术语

| 词 | 含义 |
|---|---|
| **邀请码(payload)** | 我二维码里那段字符串,内容是我的账号 + 过期时间 + HMAC 签名 |
| **好友申请(`FriendRequest`)** | 扫码方发起的一条待处理请求 |
| **配对(`Match`)** | 双方成为好友的既成事实 —— 与互滑喜欢产生的配对**完全同构**(同一张表、同一套 IM 权限) |

### 4.2 为什么走申请制而不是直接建配对

主人选定申请制。技术上直接建 `Match` 也能跑通(复用 `notify_match` 即可),但那样
「任何人拿到一张还没过期的二维码截图就能成为你的好友并给你发消息」——
在一个有封禁/拉黑/举报体系的社交产品里,这是个明摆着的骚扰入口。申请制把决定权交回被扫方,
代价是多一张表和一个收件箱页面,这部分成本已经在 §4.4 里算过。

### 4.3 邀请码设计

```
chatapp://add/u/<user_id>?e=<过期时间戳>&k=<签名前 32 位 hex>
签名 = HMAC-SHA256(QR_INVITE_SECRET or SECRET_KEY, f"{user_id}|{e}")[:32]
```

- **TTL 默认 600 秒**(`QR_INVITE_TTL`)。二维码页面上带倒计时,到期自动换一张。
  短 TTL 让「截图外泄」的窗口可控,而刷新对用户是零成本的(打开页面就换新)。
- **为什么签名而不加密:** 目标是「别人不能伪造一张指向任意账号的有效码」以及「不能把
  user_id 改大改小试探」。user_id 本身不是秘密(`GET /users/<id>` 就是公开资料卡),
  所以签名足够,加密只会让我们自己解析时更麻烦。
- **密钥:** `QR_INVITE_SECRET` 优先,未配置时回落到 `SECRET_KEY`(轮换 `SECRET_KEY`
  会让所有在途二维码失效,可接受)。生产不新增「缺失即拒绝启动」的硬检查 —— 二维码是
  非核心路径,不值得为它增加一次部署事故面。
- 过期、签名不对、格式不认识 → 统一 `400 + 40007`(**不区分**,否则等于告诉扫描方
  「这个 user_id 是真的,只是签名错了」)。

### 4.4 数据模型:`discovery.FriendRequest`

放在 `discovery` 而不是新 app,因为关系的语义本来就归 discovery(`Match` 在那儿,
`matches` 路由也在那儿),新 app 只会多一层。

| 字段 | 类型 | 说明 |
|---|---|---|
| `from_user` | FK,`related_name="friend_requests_sent"` | 申请人 |
| `to_user` | FK,`related_name="friend_requests_received"` | 被申请人 |
| `status` | CharField(10),`pending`/`accepted`/`rejected`/`cancelled` | 状态机见 §4.5 |
| `message` | CharField(100),可空 | 申请附言,过违禁词 |
| `pending_key` | CharField(40),**nullable + unique** | `"{from_id}:{to_id}"`,仅在 `pending` 时有值;见下 |
| `created_at` | DateTime | — |
| `handled_at` | DateTime,可空 | 同意/拒绝/撤回时间 |

**为什么要有 `pending_key` 这个影子列:** 业务规则是「同一对用户最多一条待处理申请」,
也就是一个**条件唯一约束** —— 而 MySQL 不支持(§3.1 同一个坑)。标准做法是把条件编码进
一个可空唯一列:状态变 `pending` 时写入 `"{from_id}:{to_id}"`,离开 `pending` 时置 `NULL`。
维护点只有一个(`FriendRequest.save()`),避免散落各处。

约束:`CheckConstraint(~Q(from_user=F("to_user")))` —— 不能加自己。
索引:`(to_user, status)` 收件箱、`(from_user, status)` 发件箱。

### 4.5 状态机

```
                    ┌──────── cancel ────────┐
                    ▼                        │
create ──→ pending ──accept──→ accepted ──→ (Match 建立,双方可聊天)
                    │
                    ├──reject──→ rejected ──→ 24h 内同类申请 429/42906
                    └──(对方先同意我的申请)──→ accepted(自动)
```

- `accept` 时若 `Match` 行已存在但 `unmatched_at` 非空(之前解除过配对),**复活它**
  (`unmatched_at=NULL`),不新建第二行 —— `uniq_match_pair` 约束不允许。
- `accept` 时若**反向**存在 `pending`(两人互相扫了对方),一并置 `accepted`,
  否则申请人会看到一条永远处理不掉的「已加好友但申请还在」。
- 任一方把对方拉黑 → 建申请与同意都返回 `409 + 40903`(复用「这一对现在不能加」)。
- 账号注销后 `FriendRequest` 级联删除(`on_delete=CASCADE`,与 `Match` 一致)。

### 4.6 接口契约

| # | 接口 | 说明 | 限流 |
|---|---|---|---|
| 1 | `GET /api/v1/users/me/qr` | 签发我的邀请码 `{payload, expires_at, ttl}` | `qr_invite` |
| 2 | `POST /api/v1/friends/qr/resolve` | `{payload}` → 对方摘要 + `relation` (`none`/`pending_out`/`pending_in`/`matched`/`self`) | `friend_request_read` |
| 3 | `POST /api/v1/friends/requests` | `{payload, message?}` → `201 {id, status}` | `friend_request_write` |
| 4 | `GET /api/v1/friends/requests?direction=in\|out&status=pending\|all` | 收件箱/发件箱列表 | `friend_request_read` |
| 5 | `POST /api/v1/friends/requests/<id>/accept` | 同意 → 建 `Match` + 灰条 + 通知 | `friend_request_write` |
| 6 | `POST /api/v1/friends/requests/<id>/reject` | 拒绝 | `friend_request_write` |
| 7 | `POST /api/v1/friends/requests/<id>/cancel` | 申请人撤回 | `friend_request_write` |

新增业务码(一码一义,写进 `config/error_codes.py` 并补 `docs/api/errors.md`):

| 码 | 名字 | 语义 | 客户端动作 |
|---|---|---|---|
| `40902` | `NICKNAME_TAKEN` | 昵称已被占用(提交态) | 换一个,不重试 |
| `40903` | `FRIEND_REQUEST_CONFLICT` | 这一对现在不能加(已配对 / 已有待处理 / 被拉黑) | 刷新状态,不重试 |
| `40007` | `QR_INVITE_INVALID` | 邀请码无效 / 过期 / 签名不对 | 让对方刷新二维码 |
| `42905` | `FRIEND_REQUEST_DAILY_LIMIT` | 当日申请条数用尽 | 明天再来 |
| `42906` | `FRIEND_REQUEST_COOLDOWN` | 对方 24 小时内拒绝过你 | 冷却后再试 |

**通知:** `NotificationKind` 新增 `FRIEND_REQUEST`(偏好归 `social` 档),`on_commit` 里写一条
`target_kind=user` 的站内通知(文案「XX 申请加你为好友」)。IM 灰条**不在申请阶段发** ——
灰条是「你们已经能聊天了」的信号,只在 `accept` 建配对时由 `notify_match` 发。

### 4.7 防骚扰

| 规则 | 值 |
|---|---|
| 每日可发申请数 | `FRIEND_REQUEST_DAILY_LIMIT`,默认 20 |
| 被拒后冷却 | 24 小时(`FRIEND_REQUEST_COOLDOWN_HOURS`) |
| 同一对唯一待处理 | `pending_key` 唯一列 |
| 封禁/拉黑 | 建申请、同意都拒(`409/40903`);`banned_heavy` 由全局权限类自动覆盖 |
| 申请附言 | ≤100 字 + 违禁词表(`moderation.text_check.find_blocked_word`) |

---

## 5. 门禁与跨栈影响(必须同一次改动内做完,否则 CI 红)

| 影响 | 落点 | 门禁 |
|---|---|---|
| 新增接口 → 接口文档 | `docs/api/users.md`(昵称可用性、我的二维码)、`docs/api/discovery.md`(好友申请五条) | `ApiDocsCoverageTests` |
| 对外字段变化 → 机器契约 | `cd chatapp && python manage.py spectacular --file ../docs/api/openapi.yml --validate` | `OpenApiSchemaTests` / 生成物校验 |
| 派生生成物 | `python scripts/gen_web_schema.py` → `web/src/api/schema.d.ts` | `contract-openapi-web-stamp` |
| 新增业务码 | `config/error_codes.py` + `docs/api/errors.md` | 文档双向比对 |
| 新增 `.py` | 模块与函数五小节 docstring(含 `参数说明:`) | `CommentCoverageTests` |
| App 读的字段必须在契约里 | `scripts/check_app_models.py` | `contract.yml` |
| 业务码数 / 接口数变化 | `python scripts/facts.py --write` | `contract` 轨裸数字判定 |
| 文档清单 | `python scripts/docs_index.py --write` | `docs_index.py --check` |
| App 新依赖 | `app/pubspec.yaml` + `flutter analyze`/`test` | `scripts/verify.sh app` |
| Web 新依赖 | `web/package.json` + `vue-tsc`/`eslint`/`vitest` | `scripts/verify.sh web` |

**不涉及:** WS 帧(不动 IM 协议)、视觉 token(用既有 Ember token)、版本号(发版时才动)。

---

## 6. 风险与未决

| 风险 | 影响 | 对策 |
|---|---|---|
| 迁移内自动改名让存量用户昵称变化 | 用户观感 | 迁移前用 `--dry-run` 出清单;Release notes 写明「重名账号昵称后加了 `-2` 后缀」 |
| MySQL 函数索引在 CI 上不被 Django 支持 | 迁移失败 | 计划 Task 1 内置方案 B(影子列),`migrate` 红了按 B 走 |
| 二维码截图外泄(600s 内) | 被恶意申请 | 申请制 + 日限 + 冷却;被扫方一键拒绝;可后续加「暂停被扫码」开关(本期不做) |
| 布隆过滤器冷启动期所有人都走 DB | 数据库压力 | 上线后立刻跑 `nickname_bloom_rebuild`;降级期接口有 `degraded` 标记,不做乐观提示 |
| Web 端不能扫码 | PC 用户只能被别人加 | 明确记入「遗留」;后续若要补,单开 web 单(摄像头库 + 降级到粘贴链接) |
| `mobile_scanner` / `qr_flutter` 与本机 Flutter 3.47.2 的兼容 | App 编译失败 | Task 9 第一步就是 `flutter pub add` 后立即 `flutter analyze` 收口 |
| App UI 无法在 WSL 自测 | 视觉问题漏到用户手上 | App 单开成 draft PR,正文写「等待模拟器验收」,由人补 Before/After 截图 |

---

## 7. 验收口径(谁能自证)

| 项 | 谁验 | 怎么验 |
|---|---|---|
| 唯一索引生效 / 并发只成功一条 | worker | `scripts/verify.sh backend` 全绿(含并发用例) |
| 存量重名清洗规则 | worker | 迁移用例:造 3 个 `小明` → 迁移 → 断言为 `小明` / `小明-2` / `小明-3` |
| 布隆过滤器无假阴性 | worker | 建号后查可用性必须 `available=false`;清空过滤器后必须 `degraded=true` 且结果仍正确 |
| 申请状态机与 IM 配对 | worker | `Match` 建立 + `im.tasks.send_match_notice_one.delay` 被调用(IM 一律 mock) |
| 接口文档与契约一致 | worker | `scripts/verify.sh backend` + `contract` |
| 二维码视觉、扫码真实相机、Ember 规范落地 | **人**(模拟器) | 装模拟器 → 我的二维码 → 另一台/另一账号扫码 → 申请 → 同意 → 能聊天,截图留证 |
| Web 二维码显示与申请处理 | **人**(浏览器) | 本地起 web + backend,e2e 手点一遍 |
| 生产布隆过滤器冷启动 | **人** | 上线后跑 `nickname_bloom_rebuild`,看 `ready` 键存在 |
