---
状态: 生效中
复核: 每次接口变更时
---

# 感情 bot

> 本分册记录「感情 bot」的用户侧接口。**一个用户同时只有一个进行中的 bot**,所以路径里不带 id。
>
> **消息不走这里**:聊天必须走 IM WS(与真人会话同一条链路),否则同一段对话会有两套落库路径,历史 / 未读 / 引用全会打架。因此**没有** `POST /bots/{id}/messages`,这条要一直保持。

---

## 1. 发现页推荐

### 1.1 获取推荐卡片

> `GET` `/api/v1/bots/recommended` · 需要鉴权

**接口描述**

未绑定时返回「今天推荐的那个人」的预览;已绑定时直接返回当前实例(不换人)。

- 推荐按 `Preference.target_gender` 与年龄区间过滤原型;没有可用原型时返回 `403` + `40303`;
- 预览里的名字 / 城市 / 职业 / 年龄 / 头像由 `hash(用户 id + 日期 + 原型代号)` 抽样,
  **同一天内稳定**,所以「点开卡片看到谁,进去就是谁」;
- 「换一个」把已经看过的原型代号用逗号拼进 `skip`,换的是推荐,不建绑定;
- `online` 表示模型当前可用(可用即在会话列表里显示在线),与心跳无关。

**请求参数**(Query)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| skip | 否 | String | 已看过的原型代号,逗号分隔,最多 32 个 |

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| bound | Boolean | 是否已绑定 |
| preview | Object | 未绑定时返回:推荐卡片(见下) |
| preview.persona_slug | String | 原型代号,绑定时原样带回 |
| preview.name | String | 实例化出来的名字 |
| preview.gender | String | `female` / `male` |
| preview.age | Integer | 实例年龄(原型基准 ±1) |
| preview.city | String | 实例城市(用户城市的邻居,刻意不含用户所在城市) |
| preview.occupation | String | 实例职业 |
| preview.avatar_url | String | 头像地址;可能为空,客户端用默认头像 |
| preview.tagline | String | 一句话简介 |
| preview.online | Boolean | 模型可用即 true |
| instance | Object | 已绑定时返回:当前实例(见下) |
| instance.user_id | Integer | bot 的账号 id(同时是 IM 会话对端) |
| instance.name | String | 昵称 |
| instance.city | String | 城市 |
| instance.occupation | String | 职业 |
| instance.avatar_url | String | 头像地址 |
| instance.session_id | Integer | 当前会话 id;没有会话时为 `null` |

**请求示例**

```
GET /api/v1/bots/recommended?skip=xiaoman
```

**响应示例**

```json
{"bound": false,
 "preview": {"persona_slug": "xiaoman", "name": "林夏", "gender": "female",
             "age": 25, "city": "绍兴", "occupation": "绘本作者",
             "avatar_url": "https://chat.shiliu153.cn/media/bot/avatars/xiaoman-1.webp",
             "tagline": "一个愿意听你说话的树洞", "online": true}}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40303 | 一个可用原型都没有(`bot_seed` 还没跑) |

---

## 2. 绑定

### 2.1 绑定一个 bot

> `POST` `/api/v1/bots/bind` · 需要鉴权

**接口描述**

创建 bot 账号、资料、实例与绑定,并同步建立 IM 账号与聊天权限;提交后排开场白。

- **幂等**:已有进行中的绑定时返回 `200` 与同一个实例,不会换人;
- 整笔在一个事务里:库写入、IM 账号创建、IM 配对任一失败都回滚并返回 `503`,客户端可重试;
- bot 账号永远不登录(拿到 WS 会话会让「离线事件」触发链路失效)。

**请求参数**(Body,`application/json`)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| persona_slug | 是 | String | 来自 `preview.persona_slug` |
| preview_date | 否 | String | 预览那天的日期(`YYYY-MM-DD`);不传按今天,用于跨零点仍绑定同一个人 |

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| bound | Boolean | 固定 `true` |
| user_id | Integer | bot 的账号 id |
| name | String | 昵称 |
| city | String | 城市 |
| occupation | String | 职业 |
| avatar_url | String | 头像地址 |
| session_id | Integer | 第一段会话 id |

**请求示例**

```json
{"persona_slug": "xiaoman"}
```

**响应示例**

```json
{"bound": true, "user_id": 37, "name": "林夏", "city": "绍兴",
 "occupation": "绘本作者",
 "avatar_url": "https://chat.shiliu153.cn/media/bot/avatars/xiaoman-1.webp",
 "session_id": 9}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40303 | 原型不存在 / bot 当前已下线 |
| 503 | 503 | IM 服务不可用(整笔已回滚,可重试) |

### 2.2 结束当前会话

> `DELETE` `/api/v1/bots/bind` · 需要鉴权

**接口描述**

把绑定置为已结束,并异步解除 IM 配对。之后的用户消息不再触发任何轮次。

- `purge=1`:同时清空记忆 —— 既清 Qdrant 里的长期记忆点(层 C),也把该绑定留下的
  **跨会话摘要**(层 B)一并清空,与「清空记忆」接口同一口径(三层定义见 §4)。删除意图与状态
  变更**同一事务**写进清空待办表,提交后同步删一次;删不掉(存储暂时不可用)也**不影响本接口**:
  一律 204,待办行留 `pending` 由后台任务重试,不会出现「解绑成功但记忆永远删不掉」;
- `retire=1`:同时退休这个实例,它的名字随后可被其他人复用。

**请求参数**(Query)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| purge | 否 | Boolean | 是否同时清空记忆 |
| retire | 否 | Boolean | 是否同时退休实例 |

**响应参数**

无(204 无内容)。

**请求示例**

```
DELETE /api/v1/bots/bind?retire=1
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |

---

## 3. 开关与状态

### 3.1 查询记忆 / 主动消息开关(真值)

> `GET` `/api/v1/bots/binding` · 需要鉴权

**接口描述**

只读返回当前会话的两个开关的真值与绑定状态。客户端读开关用它,**不要**再用「空 body 的
`PATCH`」冒充读(那是写语义)。

- **纯读**:不写库、不排任何任务;`status` 取 `BotBinding.status` 原值(`active` / `paused` / `closed`);
- 没有进行中的绑定 → `403` + `40304`,与 `GET /bots/memories` 同口径;
- 响应比 `PATCH` 多一个 `status`;`PATCH` 的入参与响应都**没有**变。

**请求参数**

无。

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| memory_enabled | Boolean | 当前是否允许长期记忆 |
| proactive_enabled | Boolean | 当前是否允许主动消息 |
| status | String | 绑定状态:`active` / `paused` / `closed` |

**请求示例**

```
GET /api/v1/bots/binding
```

**响应示例**

```json
{"memory_enabled": true, "proactive_enabled": true, "status": "active"}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |

### 3.2 修改记忆 / 主动消息开关

> `PATCH` `/api/v1/bots/binding` · 需要鉴权

**接口描述**

只允许改两个开关,两个字段都可以单独提交。

- 关掉记忆(`memory_enabled=false`):**不再生成新摘要、不再注入已有摘要、不再检索与抽取长期
  记忆**;最近几轮对话照常带上(那不属于「记忆」,三层划分见 §4);
- 关掉只影响「用不用」,**不删任何已有数据**:摘要在重新打开后照旧可用,长期记忆仍可用 §4.1 查看;
  删除只走 `DELETE /bots/memories`(§4.3)或解绑 `?purge=1`(§2.2);
- **每次真的改了记忆开关都留一条审计**(谁、何时、改成什么),提交与当前值相同时不写行
  —— 客户端重试不会把审计刷成噪音;审计只给运营排查用,接口本身不返回;
- 关掉主动消息:不再发「6 小时没回」的问候。

**请求参数**(Body,`application/json`)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| memory_enabled | 否 | Boolean | 是否允许长期记忆 |
| proactive_enabled | 否 | Boolean | 是否允许主动消息 |

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| memory_enabled | Boolean | 当前是否允许长期记忆 |
| proactive_enabled | Boolean | 当前是否允许主动消息 |

**请求示例**

```json
{"memory_enabled": false}
```

**响应示例**

```json
{"memory_enabled": false, "proactive_enabled": true}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |

### 3.3 查询状态

> `GET` `/api/v1/bots/status` · 需要鉴权

**接口描述**

返回绑定态、在线状态与是否正在生成回复。

- `online` 读的是「模型可用」集合:模型挂了 bot 就显示离线,恢复后自动变回在线;
- `reply_pending` 表示有一条轮次还在生成中(客户端可据此显示「正在输入」)。

**请求参数**

无。

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| bound | Boolean | 固定 `true` |
| online | Boolean | 模型可用即在线 |
| reply_pending | Boolean | 是否正在生成回复 |
| session_id | Integer | 当前会话 id;没有会话时为 `null` |

**请求示例**

```
GET /api/v1/bots/status
```

**响应示例**

```json
{"bound": true, "online": true, "reply_pending": false, "session_id": 9}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |

---

## 4. 记忆

> 记忆分**三层**,只有后两层算「记住你以前说过什么」,也只有后两层受记忆开关控制(口径见
> 设计与决策 `docs/superpowers/archive/specs/2026-12-11-s9-memory-switch-semantics-design.md` §2.1)。
> 下文的「记忆」默认指层 C(长期记忆),它的正文只存在 Qdrant 文档库里,**MySQL 里没有长期记忆
> 内容**(设计稿 §0.2)。路径里依然不带 bot id(一个用户同时只有一个 active bot)。列表、单条
> 删除与清空都是**立即生效**的:下一轮生成时就读不到它了。

### 4.0 三层划分与开关的边界

| 层 | 内容 | 存在哪 | 受 `memory_enabled` 控制 |
|---|---|---|---|
| **A 当前会话上下文** | 最近若干轮对话原文(条数取 `BOT_CONTEXT_TURNS`,只取已发出的轮次) | MySQL(`BotTurn`) | **否** —— 不给它就没法接话,这是「当前对话」而不是「记住你」 |
| **B 跨会话摘要** | 上一次会话的 120–200 字摘要(最多两条) | MySQL(`BotSession.summary`) | **是** |
| **C 长期记忆** | 画像与事实点(名字、城市、她在意的事……) | Qdrant | **是** |

- 开关关掉后的即时效果:`memory_enabled=false` ⇒ **不生成**新摘要(会话结束时摘要任务入口即返回)、
  **不注入**已有摘要、**不检索也不抽取**长期记忆;层 A 照常,所以关掉记忆之后 bot 仍然接得住
  当前这段对话;
- 开关只管「用不用」,**不删既有数据**:层 B / C 都还在库里,重新打开就又能用。删除只走两条路 ——
  `DELETE /bots/memories`(§4.3,也含它清掉的摘要)或解绑 `?purge=1`(§2.2);
- 摘要在关掉期间**不回填**:那段时间结束的会话 `summary` 保持空,重新打开也不会补生成;
- 每次真的改了开关都留一条审计(见 §3.2),`memory_enabled` 的历史变更可查 —— 这是「用户说他
  关过记忆,那时摘要还在跑吗」这类争议的依据。

### 4.1 记忆列表

> `GET` `/api/v1/bots/memories` · 需要鉴权

**接口描述**

按写入时间倒序返回当前会话的长期记忆,游标分页。

- 只返回 `id / kind / content / salience / pinned / created_at`,**不返回**内部打分、来源消息 id 与向量;
- `content` 在入库前已打码(手机号 → `[手机号]`、身份证 → `[身份证]`、详细住址 → `[住址]`);
- `pinned=true` 的记忆是用户明确要求「记住」的事,不参与裁剪,永远进 prompt;
- 用户关掉记忆(`PATCH /bots/binding {"memory_enabled": false}`)后不再抽取也不再检索、
  跨会话摘要也不再生成与注入,但**已有记忆保留**,仍可用这几个接口查看与删除(三层口径见 §4.0)。

**请求参数**(Query)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| limit | 否 | Integer | 每页条数,默认 20,上限 100 |
| cursor | 否 | String | 上一页返回的 `next_cursor`,原样回传;首页不传 |

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| items | Array | 记忆列表,按写入时间倒序 |
| next_cursor | String | 下一页游标;没有更多时为 `null` |

**请求示例**

```
GET /api/v1/bots/memories?limit=20
```

**响应示例**

```json
{"items": [{"id": "6f3d1c2e-8a4b-4c1d-9f70-2b1e5a7c9d10", "kind": "fact",
            "content": "她叫林夏,在杭州做设计", "salience": 4, "pinned": true,
            "created_at": "2026-12-06T10:00:00+08:00"}],
 "next_cursor": null}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |
| 503 | — | 记忆存储(Qdrant)暂时不可用,可稍后重试 |

### 4.2 删除一条记忆

> `DELETE` `/api/v1/bots/memories/{memory_id}` · 需要鉴权

**接口描述**

删掉一条记忆,下一轮生成时就读不到它了。删除**不影响对话记录**(`BotTurn` 是另一条保留策略)。

- `memory_id` 是**字符串**(Qdrant 点 id,UUID),不要解析成数字;
- 删别人的或不存在的 id 都返回同一个 `40404` —— 分开回会变成「这个 id 存在」的信息泄漏。

**请求参数**(Path)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| memory_id | 是 | String | 记忆 id(4.1 返回的 `id`) |

**请求示例**

```
DELETE /api/v1/bots/memories/6f3d1c2e-8a4b-4c1d-9f70-2b1e5a7c9d10
```

**响应参数**

无响应体(204)。

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |
| 404 | 40404 | 记忆不存在或不属于当前用户 |
| 503 | — | 记忆存储(Qdrant)暂时不可用,可稍后重试 |

### 4.3 清空记忆

> `DELETE` `/api/v1/bots/memories` · 需要鉴权

**接口描述**

清空当前会话的**全部**长期记忆(含画像点)与**跨会话摘要**(层 B / C,定义见 §4.0)。
不可恢复;对话记录(层 A)不受影响。

- 只清当前这个 binding 的记忆点与摘要,不碰该用户其它历史绑定留下的记忆;
- 摘要只清文本、不删会话行 —— 聊天记录本身仍按自己的保留策略走;
- 解绑时也可以带 `?purge=1`(`DELETE /bots/bind?purge=1`)一并清空;
- **一条都没有时也返回 204**(「删了 0 条」不是失败);**存储不可用一律 503**,不会先用 204
  假装成功 —— 删除意图同时写进待办表,后台重试到删掉为止。

**请求参数**

无。

**响应参数**

无响应体(204)。

**请求示例**

```
DELETE /api/v1/bots/memories
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |
| 503 | — | 记忆存储(Qdrant)暂时不可用,可稍后重试(删除意图已落库,后台会重试) |

---

## 5. 质量反馈

> 对**某一轮** bot 回复点赞 / 点踩。这是 P3「情绪阶梯调优」唯一的数据来源,而接口本身
> **只写一行 `BotFeedback`**:不调模型、不排任务、不改变 bot 当前行为(调优是按数据之后做)。

### 5.1 对某一轮点赞 / 点踩

> `POST` `/api/v1/bots/feedback` · 需要鉴权

**接口描述**

- **幂等键是「轮次 + 用户」**:同一用户对同一轮重复提交是**更新**那一行(改 `rating` /
  `reason`),不会堆重复行;新建与更新都返回 `200`,客户端不必为「是不是第一次」写分支;
- 只能评价**用户已经收到回复**的轮次(`sent` / `skipped`);`deferred` / `failed` /
  `superseded`(以及还没回的 `pending` / `generating`)返回 `422` + `42201`;
- 别人的 `turn_id` 与不存在的 `turn_id` 返回**同一个** `404` + `40404`,连文案都一样 ——
  分开回就变成「这个 id 存在」的信息泄漏;
- 只写库:不调模型、不排任务,也不影响这一轮的内容与之后的回复。

**请求参数**(Body,`application/json`)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| turn_id | 是 | Integer | 轮次 id(IM 消息扩展字段里的那一轮) |
| rating | 是 | String | `up`(有用)/ `down`(没用) |
| reason | 否 | String | 原因,≤200 字;通常只在点踩时写 |

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| ok | Boolean | 固定 `true` |
| rating | String | 落库后的评价:`up` / `down` |

**请求示例**

```json
{"turn_id": 37, "rating": "down", "reason": "答非所问"}
```

**响应示例**

```json
{"ok": true, "rating": "down"}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 403 | 40304 | 当前没有进行中的绑定 |
| 404 | 40404 | 轮次不存在,或不属于当前用户(两者不区分) |
| 422 | 42201 | `rating` 不是 `up` / `down`;或那一轮用户还没收到回复 |

---

## 6. 轮次映射

> 把「这条 bot 消息」对到「哪一轮」:客户端只有 IM 消息里的 `msg_id`,而
> `POST /bots/feedback` 要的是 `turn_id`。这个接口**只读、只做 id 映射** ——
> 不返回任何消息内容(原文已经在 IM 历史里,这里再给一份等于多开一条隐私出口)。

### 6.1 可评价轮次列表

> `GET` `/api/v1/bots/turns` · 需要鉴权

**接口描述**

按创建时间倒序返回当前会话**可以评价**的轮次,游标分页。

- 只返回 `bot_msg_id` 非空、且状态是 `sent` / `skipped` 的轮次 —— 与 §5.1 是
  **同一份白名单常量**:列表里出现的一定点得动,不出现的一定点不动;
- `rating` 是**当前用户**对这一轮的评价(`up` / `down`),没评价过为 `null`;
  别人的评价既不会回填到这里,也不会让同一轮在列表里出现两次;
- 不返回 `user_text` / `bot_text`:内容以 IM 历史为准;
- 聊天页会反复调这个接口,服务端用**一次查询**(轮次左连接当前用户的评价)取回整页,
  翻页不会变成逐行回表。

**请求参数**(Query)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| limit | 否 | Integer | 每页条数,默认 50,上限 200 |
| cursor | 否 | String | 上一页返回的 `next_cursor`,原样回传;首页不传 |

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| items | Object[] | 可评价轮次,按创建时间倒序;元素结构见下表 |
| next_cursor | String | 下一页游标;没有更多时为 `null` |

`items[]` 字段:

| 参数名称 | 类型 | 描述 |
|---|---|---|
| turn_id | Integer | 轮次 id,原样传给 `POST /bots/feedback` |
| bot_msg_id | Integer | bot 那条 IM 消息的 id(客户端拿它找气泡) |
| rating | String | 当前用户对这一轮的评价:`up` / `down`;没评价过为 `null` |
| status | String | 轮次状态:`sent` / `skipped`(只有这两种会出现在这里) |

**请求示例**

```
GET /api/v1/bots/turns?limit=50
```

**响应示例**

```json
{"items": [{"turn_id": 12, "bot_msg_id": 345, "rating": "up", "status": "sent"},
           {"turn_id": 11, "bot_msg_id": 340, "rating": null, "status": "skipped"}],
 "next_cursor": "MjAyNi0xMi0wNlQxMDowMDowMC4wMDAwMDArMDA6MDB8MTE"}
```

**错误码**

| HTTP | 业务码 | 场景 |
|---|---|---|
| 400 | — | `cursor` 不是本接口返回的游标(统一错误信封,按第一页重新拉) |
| 403 | 40304 | 当前没有进行中的绑定 |

---

### 6.2 申请只读日历授权

> `POST` `/api/v1/bots/mcp/requests` · 需要鉴权

新版客户端收到 IM 发送确认后立即登记 `{"msg_id":"123","bot_user_id":42}`，成功返回 204。
只登记消息编号和搭子账号。未登记、登记晚于聚合或混有旧客户端消息的轮次只使用本地能力。
服务启用且用户明确询问中国大陆某日是否为法定节假日时，后端从本轮原文提取地区和日期。

**请求参数**(Body)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| msg_id | 是 | String | IM 回执中的十进制消息编号 |
| bot_user_id | 是 | Integer | 当前搭子的账号编号 |

### 6.3 查询日历授权

> `GET` `/api/v1/bots/mcp` · 需要鉴权

返回当前绑定的 `bot_user_id`、待确认列表 `requests`（每项含 `id/provider/region/date/expires_at`）、
可撤销列表 `grants`（每项含 `id/provider/once`）和最近一次查询反馈 `last_call`（无记录为空字符串）。
卡片五分钟有效，客户端回到前台时重新查询。无有效绑定返回 404。

**响应参数**

| 参数名称 | 类型 | 描述 |
|---|---|---|
| bot_user_id | Integer | 搭子账号编号 |
| enabled | Boolean | 当前绑定是否开启远程工具，关闭时停止登记；仍有待处理申请或授权时继续刷新，便于另一端撤销 |
| requests | Object[] | 待确认的申请 |
| grants | Object[] | 可撤销的授权 |
| last_call | String | 最近一次调用反馈 |

### 6.4 提交授权决定

> `POST` `/api/v1/bots/mcp/requests/{request_id}/decision` · 需要鉴权

请求体 `{"choice":"once"}` 仅授权原轮次和原参数。`always` 对当前搭子、服务和数据范围持续有效，
`deny` 终止本次申请。成功返回 204，允许后由后台恢复原轮次。已处理、过期或服务变化返回 409，
不属于当前绑定返回 404。客户端不能传入替代参数。

**请求参数**(Path + Body)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| request_id | 是 | Integer | 路径中的申请编号 |
| choice | 是 | String | 请求体中的授权决定 |

### 6.5 撤销授权

> `DELETE` `/api/v1/bots/mcp/grants/{grant_id}` · 需要鉴权

**请求参数**(Path)

| 参数名称 | 必填 | 类型 | 描述 |
|---|---|---|---|
| grant_id | 是 | Integer | 授权编号 |

撤销单次或持续授权，成功及重复撤销均返回 204，其他绑定的记录返回 404。
已发送的数据无法追回。撤权后不再使用旧授权读取缓存、外呼或补发查询结果。

## 7. 行为口径(读接口前先看这一节)

这几条决定了「接口之外会看到什么」,不理解它们会在联调时误判成 bug。

- **聊天没有 HTTP 接口**:用户发消息走 IM WS,bot 的回复也是 IM 消息(1–3 条气泡,
  带打字延迟)。所以这里**没有** `POST /api/v1/bots/{id}/messages` —— 加了就会让同一段
  对话有两套落库路径,历史 / 未读 / 引用全部打架。
- **在线 = 模型可用**:`online` 跟随模型健康探针(60 秒一次),与心跳无关。模型挂掉时
  bot 显示离线,此时用户发的消息会在模型恢复后**合并补发**(24 小时内),不是逐条补。
- **危机与试探优先于人设**:命中自伤 / 伤人词表时不调模型,直接发固定文案;用户试探
  「你是不是 AI」类问题时按固定模板挡回。这两条路径下的回复内容与模型无关。
- **记忆存在 Qdrant、不在 MySQL**:列表 / 删除 / 清空都直接读写 Qdrant 文档库(设计稿 §0.2),
  MySQL 里只有轮次、会话、用量与审计。Qdrant 不可用时这三个接口返回 **503**(不阻断聊天:
  bot 只是「这次想不起来」)。质量反馈见 §5(`POST /bots/feedback`)。

---

## 8. 业务码汇总

| HTTP | 业务码 | 名称 | 场景 |
|---|---|---|---|
| 403 | 40303 | `BOT_DISABLED` | bot 不存在、已下线,或一个可用原型都没有 |
| 403 | 40304 | `BOT_NOT_BOUND` | 还没有建立会话,却读 / 写开关、查状态或访问记忆 |
| 404 | 40404 | `BOT_MEMORY_NOT_FOUND` | 记忆 / 轮次不存在或不属于当前用户(两者不区分) |
| 422 | 42201 | `INVALID_PARAM` | 参数取值不合法(通用码):反馈的 `rating` 非法,或那一轮还没回复 |

模型不可用、记忆存储不可用**都不占业务码**:前者表现为 `online=false`(bot 显示离线)与轮次
进入 `deferred`;后者是 `503`(纯 HTTP 语义,可重试)。
