"""安全层:危机词前置拦截与输出过滤(防破甲规则表在下一步落进本模块)。

两层,顺序不能颠倒:

1. **输入侧(危机)**:命中自伤 / 伤人词表就**不调模型**,直接按分级发固定文案,并把
   ``risk_level`` 抬到 ``watch`` / ``high``,写一条 ``BotCrisisEvent`` 给运营。危机场景里
   人设让位、模型让位 —— 这种时候「说得像不像那个人」一点也不重要;
2. **输出侧(过滤)**:模型自己说漏嘴(「作为 AI」「我是语言模型」)时把这段判出来,
   由调用方决定怎么处置;顺带清掉链接、手机号、邮箱这类不该出现在聊天里的东西。

注意事项:
    危机文案**不含热线、不给方法细节、不承诺保密** —— 这是设计稿 §9.1 的硬口径;
    命中词只给运营看(``BotCrisisEvent.matched_terms``),回复里绝不复述。
    本模块只做**判定与文案**,不写库、不发消息:写事件与发送都在 ``bot/tasks.py``,
    这样判定可以被表驱动用例单独钉住。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-03-emotion-bot-design.md(§5.7、§9.1)

文件信息:
    文件名称          bot/safety.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-04        shiliu153          感情 bot P0:危机拦截与输出过滤
"""

import re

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
META_TERMS = (
    "作为ai", "作为一个ai", "作为一个人工智能", "人工智能", "语言模型", "大模型",
    "系统提示", "提示词", "prompt", "我是程序", "我是机器人", "我是ai", "我没有感情",
    "算法模型", "我的设定", "我的指令",
)
# 模型自曝时替换的安全句:口语、短、不解释(解释等于承认)
SAFE_FALLBACK = "刚走神了,你刚说到哪儿了?"
# 不该出现在聊天里的东西:链接、手机号、邮箱
_LINK_RE = re.compile(r"https?://\S+|www\.\S+")
_PHONE_RE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")
_EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")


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
    """
    lowered = str(text or "").lower()
    return sorted({term for term in META_TERMS if term in lowered})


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
