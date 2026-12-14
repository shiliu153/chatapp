"""全局业务码目录:前 3 位与 HTTP 状态码一致,后 2 位为序号。

新增码前先在本文件查重:同一段「HTTP 前缀 + 序号」只允许出现一次,
否则客户端按 code 分支时会把两种语义混在一起(如把「撤销失败」显示成「验证码已过期」)。
"""

SESSION_CONFLICT = 40101          # 单设备登录冲突
SMS_CODE_EXPIRED = 40001          # 验证码过期/不存在
SMS_CODE_WRONG = 40002            # 凭证(PIN)不正确
# 批次 O(滑卡增强):撤销滑卡失败。不复用 40001(验证码过期)/ 40002(凭证不正确)。
SWIPE_UNDO_UNAVAILABLE = 40003    # 滑卡撤销:没有可撤销的那一次(超时 / 已配对 / 无记录)
# 端类型只能是 app / web(`DELETE /api/v1/devices/{client_type}`)。**一码一义**:
# 不复用 40001(验证码过期)、40002(凭证不正确),也不占批次 O 的 40003(无可撤销滑卡)。
INVALID_CLIENT_TYPE = 40004
SMS_SEND_TOO_FREQUENT = 42901     # 重发间隔未到
SMS_TOO_MANY_ATTEMPTS = 42902     # 错误次数过多被锁
SWIPE_LIKE_QUOTA_EXCEEDED = 42904 # 每日喜欢额度已用完
SMS_SERVICE_UNAVAILABLE = 50301   # 短信任务入队失败
PHONE_NOT_ALLOWED = 40301         # 封闭测试:号码不在受邀白名单内
# 感情 bot(P0):bot 不存在 / 已下线 / 没建立会话。**一码一义**:
# 不复用 40301(准入白名单)、也不占 40302(那是 imserver 的「未配对」,不归 Django 发)。
BOT_DISABLED = 40303              # bot 不存在或已下线(退休 / 全局 kill switch)
BOT_NOT_BOUND = 40304             # 还没建立会话,却访问记忆/状态
CHAT_VOICE_UNAVAILABLE = 50302    # 服务器缺 ffmpeg/ffprobe,语音上传暂不可用
STORAGE_QUOTA_EXCEEDED = 41301    # 单账号媒体存储配额已满
INVALID_PERIOD = 40005            # 使用报告的 period 取值非法(只允许 week/month/year)
# 准入 PIN(报告 S1):该号码还没有 PIN,且固定码的迁移窗口已经关闭 —— 发码入口与校验
# 入口都回它。**一码一义**:不复用 40001(验证码已过期,那是「重发一次就好」),
# 也不复用 40002(凭证错误,那是「再试一次」);这一条对客户端的意思是「找运营要 PIN」,
# 重试与重发都没有用。
ADMISSION_PIN_NOT_ISSUED = 40006
# 上传幂等(`Idempotency-Key`):同一个 key 的上一次上传还在处理中。**一码一义**:
# 不复用 42901(重发太快,那是按额度限流),也不占 50302(缺 ffmpeg)。
# 409 = 请求与资源当前状态冲突,客户端拿**同一个 key** 退避重试即可(见 config/idempotency.py)。
UPLOAD_IN_FLIGHT = 40901
# 感情 bot(P0):记忆不存在,或不属于当前用户(记忆点存 Qdrant,id 是点 id)。
# 删除一条已被裁掉的记忆时返回它,而不是 404 兜底 —— 客户端要能区分「记忆没了」
# 与「路径写错了」。
# **同一个码也用于 `POST /api/v1/bots/feedback` 的「轮次不存在 / 不属于你」**:
# 两者是同一句语义「bot 侧的这条对象对你不可见」,而且都不区分「不存在」与「是别人的」——
# 分开回就变成「这个 id 存在」的信息泄漏。
BOT_MEMORY_NOT_FOUND = 40404
# **通用的「参数不合法」码**(422):请求形状对,但取值或所指对象不允许这么用。
# 首个用户是 `POST /api/v1/bots/feedback`(rating 不是 up/down、turn 指向的轮次用户
# 根本没收到回复),两处共用一码 —— 客户端处理完全一样:提示「这个操作不成立」,不重试。
# **一码一义**指不复用别的语义(40001 / 40004 / 40901 都另有含义);后续接口若只是
# 「参数取值不合法」,直接复用这一个,不要再造 42202、42203。
INVALID_PARAM = 42201
