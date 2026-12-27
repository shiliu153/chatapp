# HTTP、登录与多端会话 · 面试题

[返回题库](README.md) · Q151–Q200 · 先口述，再展开答案核对。

## HTTP 语义

对照阅读 [docs/api/conventions.md](../../../docs/api/conventions.md) · [chatapp/config/params.py](../../../chatapp/config/params.py)

### Q151 GET 的安全语义允许记录访问日志吗？

<details>
<summary>参考答案</summary>

允许。安全方法表达调用者没有请求改变业务状态，服务端仍可进行日志记录和计量等附带操作。

</details>

### Q152 幂等是否要求每次响应完全一样？

<details>
<summary>参考答案</summary>

看相同请求重复执行后预期的服务端效果。删除一次成功，再删提示不存在，资源仍只被删除一次。

</details>

### Q153 POST 超时能直接判定创建失败吗？

<details>
<summary>参考答案</summary>

超时只说明没有及时收到结果。服务端可能已提交，可先按业务标识查询，或按接口约定携带同一幂等键重试。

</details>

### Q154 PUT 和 PATCH 如何表达资料修改？

<details>
<summary>参考答案</summary>

PUT 通常描述目标资源的完整替换，PATCH 描述局部修改。是否能重试还要看具体修改指令。

</details>

### Q155 Content-Type 和 Accept 分别描述什么？

<details>
<summary>参考答案</summary>

前者说明当前消息体的格式，后者表达客户端期望接收哪些响应格式。上传表单仍可要求返回 JSON。

</details>

### Q156 上传 multipart 时为什么需要 boundary？

<details>
<summary>参考答案</summary>

一个请求体内可能同时有文件和文本字段，解析器通过边界分段。让客户端库生成匹配的请求头和请求体。

</details>

### Q157 401 和 403 在客户端应如何区分？

<details>
<summary>参考答案</summary>

401 先判断会话是否可恢复，403 应展示当前操作受限的原因。重复刷新通常无法解决权限不足。

</details>

### Q158 遇到 429 应怎样安排下一次请求？

<details>
<summary>参考答案</summary>

优先使用服务端提供的 Retry-After，禁用重复点击并安排有上限的延迟。立即循环重放会加重拥塞。

</details>

### Q159 304 的前提是什么？

<details>
<summary>参考答案</summary>

客户端已有缓存表示并发送了条件请求，服务端判断表示未变化。客户端复用缓存内容，无需重新下载整个资源。

</details>

### Q160 网关报 504 但服务日志显示成功可能吗？

<details>
<summary>参考答案</summary>

网关等待达到上限后先返回，后端可能继续执行并提交。关联请求时间线和业务记录才能确定最终结果。

</details>

## 账号与准入

对照阅读 [chatapp/accounts/pins.py](../../../chatapp/accounts/pins.py) · [chatapp/accounts/services.py](../../../chatapp/accounts/services.py) · [chatapp/accounts/allowlist.py](../../../chatapp/accounts/allowlist.py)

### Q161 准入名单和 PIN 分别证明什么？

<details>
<summary>参考答案</summary>

名单决定哪些号码有资格登录，独立 PIN 用于核验当前登录者提供的凭证。只知道准入号码仍缺少证明。

</details>

### Q162 为什么接口名里还有 sms 却不能直接说在发短信？

<details>
<summary>参考答案</summary>

路径保留历史兼容语义。实际准入方式由服务层判定，面试时要说明当前使用的凭证和调用分支。

</details>

### Q163 PIN 明文在哪个阶段可见？

<details>
<summary>参考答案</summary>

生成时一次性交给调用方，持久化保存用于验证的哈希。忘记后走重置流程，不能从记录中读取原值。

</details>

### Q164 PIN 校验为什么集中在 check_code？

<details>
<summary>参考答案</summary>

登录视图共用同一套准入判断、失败计数和锁定逻辑，避免新增入口遗漏某个检查。

</details>

### Q165 重置 PIN 后已经登录的设备怎么办？

<details>
<summary>参考答案</summary>

项目会推进该账号所有端的会话版本并安排 IM 撤销。仅更改凭证本身不会自动结束已有连接。

</details>

### Q166 为什么名单缓存要区分启用和停用记录？

<details>
<summary>参考答案</summary>

明确停用与没有配置该号码是两种状态。若只缓存启用项，回退到其他来源时可能忽略停用决定。

</details>

### Q167 名单缓存内容无法通过完整性检查时如何处理？

<details>
<summary>参考答案</summary>

丢弃该快照，按未命中路径回查数据库并尝试重新填充。缓存异常本身不能成为准入依据。

</details>

### Q168 运营修改名单时审计需要回答什么？

<details>
<summary>参考答案</summary>

要能追溯谁在什么时候对哪个对象做了什么操作。使用受控标识关联记录，避免把凭证明文写入流水。

</details>

### Q169 账号 ID 和资料 ID 有什么区别？

<details>
<summary>参考答案</summary>

前者标识登录主体，后者标识 Profile 记录。读取个人资料响应时，业务账号取 user_id，不能假定两者数值相等。

</details>

### Q170 为什么业务用户和 IM 用户之间要有固定映射？

<details>
<summary>参考答案</summary>

服务间需要稳定引用同一个主体。项目按账号 ID 生成带 u 前缀的 IM 标识，昵称变化不会改变会话归属。

</details>

## 令牌与刷新

对照阅读 [chatapp/accounts/tokens.py](../../../chatapp/accounts/tokens.py) · [chatapp/accounts/views.py](../../../chatapp/accounts/views.py) · [docs/api/auth.md](../../../docs/api/auth.md)

### Q171 access 和 refresh 分开有什么意义？

<details>
<summary>参考答案</summary>

业务请求携带短期 access，refresh 用于换发凭证。服务端可在续期时单独执行轮换和会话检查。

</details>

### Q172 JWT 的三段各承载什么？

<details>
<summary>参考答案</summary>

项目采用的签名令牌包含头部、声明载荷和签名。解码可以查看声明，接受身份前还需完成令牌验证。

</details>

### Q173 令牌里的用户编号为什么要核对类型？

<details>
<summary>参考答案</summary>

项目业务 JWT 的 user_id 是字符串，接口其他位置可能给整数。映射缓存和比较当前用户时要统一类型。

</details>

### Q174 为什么签名有效也可能登录失效？

<details>
<summary>参考答案</summary>

令牌可能已经过期、用途不符，或对应端的会话版本已经变化。项目认证会核对当前版本。

</details>

### Q175 每次鉴权还要查会话，JWT 有什么代价？

<details>
<summary>参考答案</summary>

保留了携带身份声明的方便性，也引入了状态读取成本。换来的能力是主动撤销同端历史会话。

</details>

### Q176 刷新令牌轮换做了什么？

<details>
<summary>参考答案</summary>

成功续期会发出新 refresh，原 refresh 进入黑名单。客户端需要把新凭证和 access 配套使用。

</details>

### Q177 并发标签页为何可能导致一次正常刷新被拒？

<details>
<summary>参考答案</summary>

多个页面可能同时使用同一个旧 refresh。先完成的请求触发轮换，后到请求看到的已经是黑名单状态。

</details>

### Q178 宽限缓存如何处理这种重复刷新？

<details>
<summary>参考答案</summary>

以旧令牌的 jti 关联轮换结果，在限定时间内经校验后复用已签发的新 refresh，减少重复轮换冲突。

</details>

### Q179 Web 与 App 的刷新响应有何不同？

<details>
<summary>参考答案</summary>

Web 通过 Cookie 更新 refresh，响应体给 access。App 从响应体接收新凭证并由客户端保存。

</details>

### Q180 刷新接口为什么也检查会话版本？

<details>
<summary>参考答案</summary>

如果只在普通 API 检查，已下线客户端可能继续尝试续期。续期入口要拒绝已经失效的端会话。

</details>

## 多端登录

对照阅读 [chatapp/accounts/device_session.py](../../../chatapp/accounts/device_session.py) · [chatapp/accounts/authentication.py](../../../chatapp/accounts/authentication.py) · [chatapp/im/views.py](../../../chatapp/im/views.py)

### Q181 好巧允许的多端在线规则是什么？

<details>
<summary>参考答案</summary>

同一账号可同时保有 App 与 Web 会话。同类端再次登录会推进该端版本，使旧会话失效。

</details>

### Q182 为什么全账号只存一个会话版本不够？

<details>
<summary>参考答案</summary>

若手机和网页共用版本，网页重新登录会连带让手机失效。按账号与端类型记录版本才能独立撤销。

</details>

### Q183 X-Client 与 ct 在哪个阶段起作用？

<details>
<summary>参考答案</summary>

登录签发时识别客户端类型并写入 ct。后续认证和 IM 签发读取已验证令牌的 ct，避免请求头变化造成漂移。

</details>

### Q184 旧客户端没有端类型时怎样兼容？

<details>
<summary>参考答案</summary>

按项目兼容规则缺省为 app。迁移时还需保证旧版本能与对应会话记录衔接，避免老设备集中失效。

</details>

### Q185 业务令牌和 IM 令牌中的版本字段叫什么？

<details>
<summary>参考答案</summary>

业务 JWT 用 session_version，IM 令牌用 sv。两者都要结合 ct 理解，不能跨端比较大小。

</details>

### Q186 App 版本为 7、Web 为 3，Web 再登录会怎样？

<details>
<summary>参考答案</summary>

假设只有本次正常递增，Web 变成 4，App 仍为 7。携带旧 Web 版本的请求会遇到会话冲突。

</details>

### Q187 为什么 40101 不宜按 access 到期处理？

<details>
<summary>参考答案</summary>

它表明当前会话版本已经失效。客户端应结束旧会话并提示重新登录，继续刷新只会重复失败。

</details>

### Q188 下线后为何保留 DeviceSession 行？

<details>
<summary>参考答案</summary>

保留行可延续版本历史，用 logged_out_at 标示该端已退出。删行导致版本回退时，旧令牌可能再次匹配。

</details>

### Q189 设备列表最近活跃和个人在线点能互相推导吗？

<details>
<summary>参考答案</summary>

设备列表按端记录登录或刷新时间，在线点依据账号近期认证活动。两个指标的事件来源和统计范围不同。

</details>

### Q190 退出全部设备为什么需要逐端同步版本？

<details>
<summary>参考答案</summary>

两个端的版本可能相差很大。把同一个版本写给所有端，可能导致下次登录时业务版本与 IM 记录对不上。

</details>

## 跨端故障定位

对照阅读 [chatapp/im/tasks.py](../../../chatapp/im/tasks.py) · [chatapp/accounts/test_logout_revocation.py](../../../chatapp/accounts/test_logout_revocation.py) · [docs/pitfalls/backend.md](../../../docs/pitfalls/backend.md)

### Q191 为什么只断开旧 WebSocket 还不够？

<details>
<summary>参考答案</summary>

旧 IM 令牌可能尚未到期。还要推进并同步对应端版本，让旧凭证无法重新建立有效会话。

</details>

### Q192 IM 签发前为什么要先处理待踢的旧连接？

<details>
<summary>参考答案</summary>

如果新连接先建立，随后按端清理可能连新连接一起断开。项目先同步版本，按需踢旧会话，再签发。

</details>

### Q193 待踢标记为何也包含端类型？

<details>
<summary>参考答案</summary>

手机和网页可能先后请求 IM 凭证。共享标记会让先到的端消费另一端的待办，导致误踢或漏踢。

</details>

### Q194 退出时为何不能只拉黑传来的 refresh？

<details>
<summary>参考答案</summary>

同一会话可能已经通过轮换拿到新 refresh。推进端版本可让这批旧会话派生的令牌一起失效。

</details>

### Q195 退出收到刚轮换掉的令牌该怎么识别？

<details>
<summary>参考答案</summary>

项目在退出路径校验令牌并尽力提取账号和端信息，区分识别待撤销会话与允许续期这两个动作。

</details>

### Q196 退出请求没有可用凭证为什么仍能返回 204？

<details>
<summary>参考答案</summary>

客户端期望清除本地登录状态，服务端可清 Cookie 并结束请求。此时不能据此声称已定位并撤销某个远端会话。

</details>

### Q197 网页登录后手机 IM 掉线先查什么？

<details>
<summary>参考答案</summary>

对照两端的 ct、各自版本、待踢标记和踢人范围。若手机业务 API 正常，优先排查 IM 同步路径。

</details>

### Q198 REST 已退出但旧连接仍收消息怎样定位？

<details>
<summary>参考答案</summary>

分别检查业务版本是否推进、撤销任务是否执行、IM 是否写入版本并关闭旧连接，区分投递延迟与断连遗漏。

</details>

### Q199 怎么测试请求头与令牌端类型矛盾的情况？

<details>
<summary>参考答案</summary>

用 Web 会话配一个不同端的测试请求头，验证认证与 IM 签发仍使用 Web 版本，并断言 App 未被踢。

</details>

### Q200 怎样验证一次退出覆盖并发刷新的结果？

<details>
<summary>参考答案</summary>

先保留旧令牌，完成轮换，再用旧凭证发起退出。对新 access 和新 refresh 分别验证失效，同时检查另一端仍可用。

</details>
