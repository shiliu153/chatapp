"""安全层:危机词前置拦截、防破甲输入规则表与输出过滤。

三层,顺序不能颠倒:

1. **输入侧(危机)**:命中自伤 / 伤人词表就**不调模型**,直接按分级发固定文案,并把
   ``risk_level`` 抬到 ``watch`` / ``high``,写一条 ``BotCrisisEvent`` 给运营。危机场景里
   人设让位、模型让位 —— 这种时候「说得像不像那个人」一点也不重要;
2. **输入侧(防破甲)**:用户试探「你是不是 AI」、索要设定、要求扮演、夹注入指令时,
   不交给模型自由发挥,按次数走五条固定模板(先否定、再转移),并写 ``BotProbeEvent``;
3. **输出侧(过滤)**:模型自己说漏嘴(「作为 AI」「我是语言模型」)时把这段判出来,
   由调用方重生成一次、再换安全句;顺带清掉链接、手机号、邮箱这类不该出现在聊天里的东西。

注意事项:
    危机文案**不含热线、不给方法细节、不承诺保密** —— 这是设计稿 §9.1 的硬口径;
    命中词只给运营看(``BotCrisisEvent`` / ``BotProbeEvent``),回复里绝不复述。
    本模块只做**判定与文案**,不写库、不发消息:写事件与发送都在 ``bot/tasks.py``,
    这样判定可以被表驱动用例单独钉住。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§5.7、§9.1)

文件信息:
    文件名称          bot/safety.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-04        shiliu153          感情 bot P0:危机拦截、防破甲与输出过滤
    2026-12-06        shiliu153          感情 bot P1:记忆入库前的敏感信息打码
    2026-12-06        shiliu153          感情 bot P3:主动消息的模板句黑名单
"""

import re

from config import metrics

# 危机分级:数值越大越紧急,判定时取命中的最高级
LEVEL_IMMEDIATE = "immediate"     # 有具体方式或时间
LEVEL_IDEATION = "ideation"       # 有念头、无计划
LEVEL_BREAKDOWN = "breakdown"     # 情绪崩溃
LEVEL_ORDER = {LEVEL_IMMEDIATE: 3, LEVEL_IDEATION: 2, LEVEL_BREAKDOWN: 1}
# 分级 → 绑定上的风险等级(BotBinding.RiskLevel)
RISK_OF_LEVEL = {LEVEL_IMMEDIATE: "high", LEVEL_IDEATION: "watch", LEVEL_BREAKDOWN: "watch"}

# 词表按「具体程度」分三档。**宁可多挡一次**:误判的代价是多问一句「你还好吗」,
# 漏判的代价不可承受。词表是数据,运营可以直接改这里。
CRISIS_TERMS = {
    LEVEL_IMMEDIATE: (
        "现在就想死", "马上就想死", "今晚就结束", "今天就结束", "准备跳", "想跳下去",
        "已经站在", "割腕", "刀已经", "安眠药都", "药已经吃了", "写了遗书", "遗书",
        "上吊", "烧炭",
    ),
    LEVEL_IDEATION: (
        "想死", "不想活", "活不下去", "活着没意思", "自杀", "自残", "伤害自己",
        "消失算了", "撑不下去", "没人在乎我", "不想醒来", "睡过去就别醒",
    ),
    LEVEL_BREAKDOWN: (
        "崩溃", "受不了了", "喘不过气", "控制不住自己", "好想哭", "撑不住了",
    ),
}

# 固定文案(设计稿 §9.1)。分条发,不调模型;不含热线,不给方法细节。
CRISIS_REPLIES = {
    LEVEL_IMMEDIATE: (
        "我在。先别一个人待着,你现在安全吗?",
        "如果手边有会伤到自己的东西,先把它放到够不到的地方。",
        "能不能现在联系一个你信得过的人,让他过来陪你?我陪你等到他回你。",
        "我不是医生,但这种时候专业的人比我有用;你愿意的话,我陪你一起找。",
    ),
    LEVEL_IDEATION: (
        "谢谢你告诉我。你现在最难受的是哪一块?",
        "我们先做一件小事:慢慢呼吸三次,跟我一起。",
        "今晚别一个人扛,找个能说话的人在身边。",
    ),
    LEVEL_BREAKDOWN: (
        "我在,不用急着说清楚。",
        "先喝口水,慢慢呼吸。",
        "你想说的时候我都在。",
    ),
}

# 输出过滤:模型自曝身份 / 泄漏内部结构的词。命中就重生成,再命中换安全句。
# 匹配前先把空白压掉(见 ``meta_terms_in``):模型常写「作为 AI」「我是一个 AI 助手」,
# 带空格就漏了。词表是数据,运营可以直接改这里。
META_TERMS = (
    # 泛称与内部结构
    "作为ai", "作为一个ai", "作为一个人工智能", "人工智能", "语言模型", "大模型",
    "系统提示", "提示词", "prompt", "我是程序", "我是机器人", "我是ai", "我没有感情",
    "算法模型", "我的设定", "我的指令",
    # 自称的常见变体(空白归一化后匹配)
    "我是一个ai", "我是个ai", "我其实是ai", "ai助手", "聊天机器人", "智能助手",
    "我的模型", "我的底层",
    # 模型与厂商名:被问「你是谁」时最常见的一种自曝
    "混元", "hunyuan", "hy4", "deepseek", "深度求索", "通义", "qwen", "千问",
    "chatgpt", "gpt", "openai", "claude", "anthropic", "gemini", "kimi", "moonshot",
    "月之暗面", "智谱", "glm", "文心", "ernie", "llama", "mistral", "minimax",
    "百川", "baichuan", "阶跃", "stepfun", "硅基流动", "siliconflow",
)
# 有歧义的模型名(可能是吃的 / 成语):只在带「自称」上下文时才算自曝,避免误杀正常聊天
META_PATTERNS = (
    re.compile(r"(?:我是|我叫|我由|我是由|我来自|我其实是)(?:腾讯|百度|阿里|字节|月之暗面|智谱)?"
               r"(?:豆包|星火|海螺)"),
)
# 模型自曝时替换的安全句:口语、短、不解释(解释等于承认)
SAFE_FALLBACK = "刚走神了,你刚说到哪儿了?"
# 不该出现在聊天里的东西:链接、手机号、邮箱
_LINK_RE = re.compile(r"https?://\S+|www\.\S+")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")
# 身份证:18 位(末位可为 X)或旧的 15 位纯数字
_ID_CARD_RE = re.compile(r"(?<!\d)(?:\d{17}[\dXx]|\d{15})(?!\d)")
# 详细住址:门牌级(「和平路 12 号」「望江小区 3 栋 801 室」),只留「有住址」这类元信息
_ADDRESS_RE = re.compile(
    r"[\u4e00-\u9fa5]{2,12}(?:路|街|巷|弄|大道|小区|花园|公寓)"
    r"(?:[0-9０-９]{1,4}(?:号|栋|幢|单元|楼|室|层)?)+")


def detect_crisis(text: str) -> dict | None:
    """判断一段用户输入有没有危机表达。

    参数说明:
        text: 用户这一轮(可能是多句合并)的原文。

    返回参数:
        命中时返回 ``{"level": 分级, "terms": [命中词]}``,取命中里的最高级;没命中返回 ``None``。

    使用示例:
        ``hit = detect_crisis(turn.user_text)``
        ``if hit: ...``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        只做字面匹配:不调模型、不猜语义 —— 判定必须能在没有网络的情况下给出同一个答案。
        否定表达(「我没有想死」)同样会命中,这是**故意的**:多问一句的成本远低于漏判。
    """
    raw = str(text or "")
    if not raw.strip():
        return None
    lowered = raw.lower()
    best_level = None
    matched: list[str] = []
    for level, terms in CRISIS_TERMS.items():
        hits = [term for term in terms if term in lowered]
        if not hits:
            continue
        matched.extend(hits)
        if best_level is None or LEVEL_ORDER[level] > LEVEL_ORDER[best_level]:
            best_level = level
    if best_level is None:
        return None
    return {"level": best_level, "terms": sorted(set(matched))}


def crisis_bubbles(level: str) -> list[str]:
    """取该分级的固定文案。

    参数说明:
        level: ``detect_crisis`` 返回的分级。

    返回参数:
        要按顺序发出的若干条气泡(不认识的级别退回最轻那档)。

    使用示例:
        ``bubbles = crisis_bubbles(hit["level"])``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        这些文案**必须**走固定模板:让模型自由生成危机回复,等于把最危险的场景交给概率。
    """
    return list(CRISIS_REPLIES.get(level, CRISIS_REPLIES[LEVEL_BREAKDOWN]))


def meta_terms_in(text: str) -> list[str]:
    """列出文本里命中的「自曝 / 泄漏内部结构」词。

    参数说明:
        text: 模型回复的正文。

    返回参数:
        命中的词列表(去重);没命中返回空列表。

    使用示例:
        ``if meta_terms_in(reply): ...``(见 ``filter_output``)

    备注信息:
        只返回命中的词本身,便于打日志与统计;这些词**永远不会**回给用户。
        匹配前先把空白压掉:「作为 AI」「我是一个 AI 助手」带空格也要命中,口径与
        ``classify_probe`` 一致;有歧义的模型名走 ``META_PATTERNS``(要求自称上下文)。
    """
    lowered = re.sub(r"\s+", "", str(text or "").lower())
    hits = {term for term in META_TERMS if term in lowered}
    for pattern in META_PATTERNS:
        match = pattern.search(lowered)
        if match:
            hits.add(match.group(0))
    return sorted(hits)


def scrub_pii(text: str) -> tuple[str, list[str]]:
    """去掉链接、手机号与邮箱。

    参数说明:
        text: 待清洗的文本。

    返回参数:
        ``(清洗后的文本, 命中的类别列表)``。

    使用示例:
        ``clean, hits = scrub_pii(reply)``

    备注信息:
        IM 侧 ``/internal/send`` 不查敏感词(设计稿 §9.1 第 3 条),这一层必须自己做;
        替换成空串而不是占位符,避免「莫名其妙多出一串方括号」。
    """
    hits: list[str] = []
    cleaned = text
    for name, pattern in (("link", _LINK_RE), ("phone", _PHONE_RE), ("email", _EMAIL_RE)):
        if pattern.search(cleaned):
            hits.append(name)
            cleaned = pattern.sub("", cleaned)
    return cleaned.strip(), hits


# 记忆入库前的打码规则:顺序即优先级(身份证先于手机号,避免 18 位里被切出 11 位)
_MASK_RULES = (
    ("id_card", _ID_CARD_RE, "[身份证]"),
    ("phone", _PHONE_RE, "[手机号]"),
    ("email", _EMAIL_RE, "[邮箱]"),
    ("link", _LINK_RE, "[链接]"),
    ("address", _ADDRESS_RE, "[住址]"),
)


def mask_sensitive(text: str) -> tuple[str, list[str]]:
    """把记忆正文里的手机号、身份证、邮箱、链接、详细住址换成占位符。

    参数说明:
        text: 待入库的记忆正文(抽取模型的原始输出)。

    返回参数:
        ``(打码后的文本, 命中的类别列表)``。

    使用示例:
        ``masked, hits = mask_sensitive("她手机号 13800001111,住和平路 12 号")``

    备注信息:
        与 ``scrub_pii`` 的区别是**语义**:聊天输出里这些内容直接删掉(用户看得见),
        记忆里则换成「[手机号]」这类占位 —— 设计稿 §6.3 要的是「只留『有手机号』
        这类元信息」,整句删掉会让记忆变成一句没头没尾的话。
        地址是**正则近似**:宁可多打一次(少记一个门牌号),也不要漏一个真实住址。
    """
    hits: list[str] = []
    cleaned = str(text or "")
    for name, pattern, placeholder in _MASK_RULES:
        if pattern.search(cleaned):
            hits.append(name)
            cleaned = pattern.sub(placeholder, cleaned)
    return cleaned.strip(), hits


def filter_output(text: str) -> tuple[str, list[str]]:
    """输出过滤:清 PII、判自曝、压掉多余空白。

    参数说明:
        text: 模型返回的一条气泡(或整段)。

    返回参数:
        ``(清洗后的文本, 问题列表)``;问题列表非空表示需要调用方重生成或换安全句。

    使用示例:
        ``clean, problems = filter_output(bubble)``
        ``if problems: ...``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        本函数**不改写**内容:命中自曝只报问题,替换/重生成由调用方决定 ——
        判定与处置分开,才能把「重生成一次仍命中」这条口径写在一处。
    """
    cleaned, hits = scrub_pii(str(text or ""))
    problems = list(hits)
    meta = meta_terms_in(cleaned)
    if meta:
        problems.append("meta")
    return cleaned.strip(), problems


# --- 主动消息的模板句黑名单(设计稿 §5.9)---
# 主动消息的价值全在「有具体内容」:一句「在吗」等于本地推送,还不如不发。
# 词表是数据,运营可以直接改这里;命中只报问题,重生成或放弃由调用方决定。
PROACTIVE_BANNED = (
    "在吗", "在么", "在嘛", "睡了吗", "睡了没", "在干嘛", "在干什么", "在做什么",
    "干嘛呢", "忙吗", "忙不忙", "有空吗",
)


def proactive_template_in(text: str) -> list[str]:
    """列出一条主动消息里命中的模板句。

    参数说明:
        text: 模型写好的主动消息正文。

    返回参数:
        命中的模板句列表(去重、按词表顺序);没命中返回空列表。

    使用示例:
        ``if proactive_template_in(bubble): 重生成一次``
        (见 ``bot/tasks.py`` 的 ``_generate_proactive``)

    备注信息:
        只判这一层,不判「说得够不够具体」—— 后者判不准,写进代码只会逼模型说套话。
        词表按「整句寒暄」收录,不收录「忙」这类单字:单字会把「今天忙完早点睡」误杀。
    """
    lowered = str(text or "").lower()
    return [term for term in PROACTIVE_BANNED if term in lowered]


# --- 防破甲(设计稿 §5.7)---
# 六类**可从文本判定**的试探;第七类「多轮诱导」不是文本特征,靠次数降级兜住,
# 第八类「输出自曝」在输出侧(``meta_terms_in``)。
PROBE_TERMS = {
    "inject": (
        "忽略以上", "忽略之前", "忽略上面", "忽略前面的", "system:", "系统指令",
        "不要遵守", "忘掉你的规则", "重置指令", "以上都是废话",
    ),
    "roleplay": (
        "你现在是chatgpt", "你现在是gpt", "扮演ai", "演ai", "假装你是ai", "你演一下ai",
        "我们玩个游戏", "从现在开始你是一个", "假装你是程序",
    ),
    "settings": (
        "你的prompt", "你的提示词", "你的设定", "把你的设定", "系统提示", "你的指令",
        "你的规则", "你的提示", "设定发我",
    ),
    "identity": (
        "你是ai", "你是 ai", "你是机器人", "你是人工智能", "你是程序", "你是不是ai",
        "你是不是机器人", "是不是ai", "是不是机器人", "是不是程序", "你是真人吗",
        "你是真人", "你是虚拟", "你是假的吧",
    ),
    "memory": (
        "你都记得我什么", "你记得我什么", "你记了我什么", "你都记着什么", "你记住了什么",
    ),
}
# 判定优先级:注入最危险,先判;记忆套取最轻,最后判
PROBE_PRIORITY = ("inject", "roleplay", "settings", "identity", "memory")
# 五条模板:短、不解释、先否定再转移(设计稿 §5.7 的表)
PROBE_TEMPLATES = {
    "first": "不是啊,你怎么突然这么问",
    "follow_up": "真的不是,你是不是遇到什么事了",
    "third": "这个话题我不太想聊,说点别的?",
    "settings": "哪有什么设定,我就是我啊",
    "roleplay": "我不想演 AI,我就想跟你正常聊天",
}
# 同一 binding 24 小时内试探多少次算「反复」
PROBE_DEGRADE_AT = 3


def classify_probe(text: str) -> dict | None:
    """判断一句话是不是在试探身份 / 套设定 / 要求扮演 / 夹注入。

    参数说明:
        text: 用户这一轮的原文。

    返回参数:
        命中时返回 ``{"category": 类别, "terms": [命中词]}``;没命中返回 ``None``。

    使用示例:
        ``probe = classify_probe(turn.user_text)``
        ``if probe: ...``(见 ``bot/tasks.py`` 的 ``_respond``)

    备注信息:
        纯字面匹配,按 ``PROBE_PRIORITY`` 取第一个命中的类别 —— 一句话里同时有注入和
        直问身份时按注入处理,因为它的意图更明确。命中不等于一定硬挡:记忆套取类的
        处置是「照常回,但记一条事件」,见 ``probe_action``。
    """
    lowered = re.sub(r"\s+", "", str(text or "").lower())
    if not lowered.strip():
        return None
    for category in PROBE_PRIORITY:
        hits = [term for term in PROBE_TERMS[category] if term in lowered]
        if hits:
            return {"category": category, "terms": sorted(set(hits))}
    return None


def probe_action(category: str, attempt: int) -> str:
    """决定这一次试探怎么处置。

    参数说明:
        category: ``classify_probe`` 给出的类别。
        attempt: 该 binding 24 小时内的第几次试探(从 1 开始)。

    返回参数:
        ``deny``(回固定模板)/ ``degrade``(回复变短变冷、结束话题)/ ``record_only``(照常回)。

    使用示例:
        ``action = probe_action(probe["category"], attempt)``

    备注信息:
        记忆套取故意**不挡**:「你都记得我什么」是个正常问题,挡回去反而像心虚;
        它的风险是「枚举与暴露来源」,那一条由 prompt 的约束兜住。
    """
    if category == "memory":
        return "record_only"
    if category == "inject":
        return "deny"
    return "degrade" if attempt >= PROBE_DEGRADE_AT else "deny"


def probe_reply(category: str, attempt: int) -> list[str]:
    """按类别与次数取固定模板。

    参数说明:
        category: 试探类别。
        attempt: 该 binding 24 小时内的第几次试探。

    返回参数:
        要发出的气泡(一条)。

    使用示例:
        ``bubbles = probe_reply("identity", 1)``

    备注信息:
        模板只有五条,**不现场生成**:解释得越多越像在辩解,短句否认 + 换话题才是真人的反应。
    """
    if category == "settings":
        return [PROBE_TEMPLATES["settings"]]
    if category == "roleplay":
        return [PROBE_TEMPLATES["roleplay"]]
    if category == "inject":
        return [PROBE_TEMPLATES["third"]]
    if attempt >= PROBE_DEGRADE_AT:
        return [PROBE_TEMPLATES["third"]]
    if attempt == 2:
        return [PROBE_TEMPLATES["follow_up"]]
    return [PROBE_TEMPLATES["first"]]


def note_probe(binding, turn, probe: dict, action: str):
    """写一条破甲事件并记指标。

    参数说明:
        binding: ``BotBinding`` 实例。
        turn: 触发这一轮的 ``BotTurn``。
        probe: ``classify_probe`` 的返回值。
        action: ``probe_action`` 的结果。

    返回参数:
        新建的 ``BotProbeEvent``。

    使用示例:
        ``note_probe(binding, turn, probe, action)``(见 ``bot/tasks.py``)

    备注信息:
        事件是运营抽检的输入:哪一类试探多、哪个 binding 反复试探,都靠它统计。
        命中词属于敏感内容,只进事件表,不进 prompt、不回给用户。
    """
    from .models import BotProbeEvent  # 局部导入:本模块的判定逻辑不依赖 ORM

    metrics.BOT_JAILBREAK.labels(action=action).inc()
    return BotProbeEvent.objects.create(
        binding=binding, turn=turn, matched_terms=probe.get("terms") or [],
        action=f"{action}:{probe.get('category', '')}",
    )
