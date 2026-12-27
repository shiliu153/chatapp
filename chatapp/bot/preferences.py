"""偏好的原话校验、适用范围和检索补充。只处理本绑定内已通过权限过滤的数据。"""

import re
from collections import Counter

# 读路径看受益人，写路径看陈述主体。「朋友给我买」与「给我朋友买」方向相反。
_RELATION = (r"(?:别人|家人|室友|同事|同学|同桌|对象|朋友|[男女]朋友|[男女]友|"
             r"爱人|老公|老婆|孩子|儿子|女儿|弟弟|妹妹|姐姐|哥哥|爸爸|妈妈|爸|妈|哥|姐|弟|妹)")
_PERSON = rf"(?:他|她|你|{_RELATION})"
_ACTION = r"(?:选|挑|买|点|订|带|推荐|挑选|准备|安排|送|找|做|看看|介绍)"
_OTHER = re.compile(
    rf"(?:给|帮|替|为|送|和|跟)(?:我的?)?{_PERSON}|"
    rf"(?:{_PERSON}|[小老阿][\u4e00-\u9fff])(?:也|不|很|最)?(?:说|想|要|喜欢|偏好|偏爱|爱|喝|吃|适合)|"
    rf"{_PERSON}的(?:咖啡|饮料|那杯|口味|偏好)|两个人|我们俩|各一杯|分别(?:点|选|买|喝)|"
    r"给(?!我|本人|自己)[\w·]")
_RECIPIENT = re.compile(rf"(?:给|帮|替|(?<!因)(?<!认)为)([\w·]{{1,12}}?)(?:也|再)?{_ACTION}")
_THIRD_PARTY_TASTE = re.compile(
    rf"{_RELATION}(?:也|不|很|最)?(?:喜欢|偏爱|爱喝|爱吃|讨厌|不喝|不吃)")
_SELF_TASTE = re.compile(
    r"(?:我(?:本人|自己)?|本人)(?:一直|以前|现在|以后|从今|平时|通常|比较|特别|更|只|也|最|很|"
    r"已经|其实|真的|一般|在家|在公司|上班时|工作时|从来|再也|还是|向来|都|一直都){0,5}"
    r"(?:喜欢|偏好|偏爱|习惯|爱|讨厌|不(?:再|太)?(?:喜欢|爱|喝|吃|要|想|碰|用)|戒|改|换|喝|吃)")
_QUESTION = re.compile(r"[?？吗]|么[，,。！!；;]?$|是不是|是否|对不对|喜不喜欢|有没有|难道|你觉得|你猜|记不记得")
_REPORTED = re.compile(r"""[「“"『‘]|(?:说|问我?|觉得|认为|提到|表示|写道|转述)[：:,，]*$""")
# 引语可以跨句。先单独隔开引语，再处理没有引号的假设和虚构叙述。
_QUOTE = re.compile(r"""“[^”]*”|「[^」]*」|『[^』]*』|‘[^’]*’|"[^"]*"|'[^']*'""")
_QUOTED_NAME = re.compile(r"(?:^|[，,。！？!?；;\n])\s*(?:我叫|我的名字是|我的真名是|请叫我)\s*$")
_EXAMPLE = re.compile(
    r"(?:假如|假设|假定|如果|(?<!主)要是|比如|例如|举例|打个比方|比方说|"
    r"(?:小说|故事|台词|对白|剧本)[^，,。！？!?；;\n]{0,12}?(?:写道|写的是|[：:]))"
    r"[^。！？!?；;\n]*?(?=[，,]\s*(?:但|其实|实际|现实中)|[。！？!?；;\n]|$)")
_TEMP = re.compile(r"今天|这次|这回|今晚|临时|偶尔|破例|仅限|暂时|刚才|这周")
_CHANGE = re.compile(r"改成|改了|换成|纠正|不再|现在|以后|从今|再也|不.{1,10}了")
_NEGATIVE = re.compile(r"不(?:再|太)?(?:喜欢|爱|喝|吃|要|用|想|碰)|讨厌|拒绝|戒掉|不再")
_TASTE = re.compile(r"喜欢|偏好|偏爱|讨厌|爱喝|爱吃|不喝|不吃|无糖|少糖|口味|习惯")
_SETTINGS = {"work": re.compile("上班|工作|办公室|公司"), "home": re.compile("在家|家里|居家")}
_GOALS = {"recommend": re.compile("推荐|选|建议|点什么|喝什么|吃什么"),
          "listen": re.compile("倾听|听我说|吐槽|听我讲")}
_DRINK = re.compile("咖啡|美式|拿铁|茶|饮料|饮品|无糖|少糖|奶昔|果汁|喝的|喝什么|喝点")
_CATEGORY = re.compile(
    r"(?:(?:喜欢[吃喝听]?|偏好|偏爱|爱吃|爱喝|爱听|想吃|想喝)(?:什么(?:样的)?|哪(?:一)?[种类款个])"
    r"|(?:帮|给)我(?:挑|选|推荐)(?:一[种款个])?)"
    r"(?:(?:口味|类型|风格)的)?([\u4e00-\u9fff]{2,16}?)(?:来着|[吗呢啊呀嘛])?(?![\u4e00-\u9fff])")
_COCOA_SNACK = re.compile(r"可可.*(?:零食|零嘴|甜食|点心)")
_GENERIC = {"喜欢", "口味", "东西", "自己", "本人", "今天", "不喜欢", "用户", "现在", "unknown"}


def _matches(scope: dict, text: str) -> bool:
    """有明确场合或目的限制时，当前问题必须能确认该条件。"""
    for key, options in (("setting", _SETTINGS), ("goal", _GOALS)):
        value = scope.get(key, "unknown")
        if value != "unknown" and (value not in options or not options[value].search(text)):
            return False
    return True


def _other_recipient(text: str) -> bool:
    """对姓名和临时称谓按「给某人选」的结构判断，无法确认多人各自需求时不用本人偏好。"""
    compact = re.sub(r"\s+", "", text)
    if _OTHER.search(compact):
        return True
    return any(m[1] not in ("我", "我自己", "自己", "本人", "我本人")
               for m in _RECIPIENT.finditer(compact))


def _personal_clause(text: str, evidence: str, topic: str = "") -> str:
    """回到原话的完整分句，防止模型截去「小王说」、疑问词或时间限定。"""
    if not evidence or len(evidence) > 100 or text.count(evidence) != 1 or topic not in evidence:
        return ""
    pos = text.index(evidence) + (evidence.index(topic) if topic else 0)
    left = re.split(r"[，,。！？!?；;\n]", text[:pos])[-1]
    right = re.split(r"(?<=[，,。！？!?；;\n])", text[pos:], maxsplit=1)[0]
    clause = re.sub(r"\s+", "", left + right)
    owner = _SELF_TASTE.search(clause)
    if not owner or (topic and owner.start() >= clause.index(topic)) or not _SELF_TASTE.search(evidence):
        return ""
    prefix = re.split(r"[。！？!?；;\n]", text[:pos - len(left)])[-1] + clause[:owner.start()]
    if _REPORTED.search(re.sub(r"\s+", "", prefix)) or _QUESTION.search(clause):
        return ""
    if _TEMP.search(clause) or _other_recipient(clause) or _THIRD_PARTY_TASTE.search(clause):
        return ""
    # 允许省略主语的紧邻纠正，但不能把「我喜欢咖啡，妹妹现在不喝了」拼成用户的纠正。
    following = text[pos + len(right):]
    if right.endswith(("，", ",")):
        correction = re.match(r"(?:但(?:是)?)?(?:我)?(?:现在|以后|从今|再也)(?:我)?"
                              r"(?:不再|不|戒|改|换|喜欢|爱)[^，,。！？!?；;\n]*[？?]?", following)
        if correction and correction[0] in evidence:
            if _QUESTION.search(correction[0]) or _other_recipient(correction[0]):
                return ""
            clause += correction[0]
    return clause


def _statement_source(text: str, content: str) -> str:
    """只保留示例之外的原话。候选若混入仅出自示例的词，则整条拒绝。"""
    excluded = []

    def exclude(match):
        # 「我叫“林夏”」只有名字带引号，陈述主体仍在引号外。外层假设仍由下一步排除。
        if (match.re is _QUOTE and re.fullmatch(r"[\w·]{1,16}", match[0][1:-1])
                and _QUOTED_NAME.search(text, 0, match.start())):
            return match[0]
        excluded.append(match[0])
        return "\n"

    asserted = _EXAMPLE.sub(exclude, _QUOTE.sub(exclude, text))
    if not excluded:
        return text
    # 事实和画像可能改用第三人称。只在有歧义的轮次对比连续两字，不跨分句拼词。
    pairs = set(re.findall(r"(?=(\w\w))", content))
    outside = {pair for pair in pairs if pair in asserted}
    examples = "\n".join(excluded)
    if not outside or any(pair in examples for pair in pairs - outside):
        return ""
    return asserted


def unscoped_allowed(text: str, content: str) -> bool:
    """核对事实和画像的来源，旧模型误标的喜好还须是逐字可核实的本人陈述。

    参数说明:
        text: 本轮原文。
        content: 清洗后的候选正文或画像条目。
    """
    text = _statement_source(text, content)
    if not text:
        return False
    if not _TASTE.search(content):
        return True
    # 兼容「我讨厌被叫小名」被抽取为「她讨厌被叫小名」的旧式边界。
    statement = re.sub(r"^(?:用户|他|她)", "我", content)
    return bool(_SELF_TASTE.match(statement) and _personal_clause(text, statement))


def validated_scope(raw: dict, text: str, content: str) -> dict | None:
    """校验偏好来源，只返回可持久化的限定字段。

    参数说明:
        raw: 模型返回的单条候选。
        text: 服务端读取的本轮用户原文。
        content: 已脱敏的候选正文。
    """
    source = raw.get("scope")
    evidence = raw.get("evidence")
    if not isinstance(source, dict) or source.get("target") != "self":
        return None
    if not isinstance(evidence, str) or _THIRD_PARTY_TASTE.search(content):
        return None
    scope = {key: source.get(key, "unknown") for key in ("topic", "target", "setting", "goal")}
    if not all(isinstance(value, str) for value in scope.values()):
        return None
    topic = scope["topic"]
    if (not re.fullmatch(r"[a-zA-Z\u4e00-\u9fff]{2,16}", topic) or topic in _GENERIC
            or topic not in content):
        return None
    clause = _personal_clause(_statement_source(text, content), evidence, topic)
    if not clause or not _matches(scope, clause):
        return None
    # 「我以前喜欢咖啡，现在不喝了」以前半句确定主题，以后半句确定当前态度。
    current = re.split(r"现在|以后|从今|但(?:是)?", clause)[-1]
    if bool(_NEGATIVE.search(current)) != bool(_NEGATIVE.search(content)):
        return None
    op = raw.get("operation", "add")
    if op not in ("correct", "add") or (op == "correct" and not _CHANGE.search(clause)):
        return None
    return scope


def conflicts(payload: dict, scope: dict) -> bool:
    """识别同一限定条件的偏好，兼容没有 scope 的历史记录。

    参数说明:
        payload: 已存储的记忆点。
        scope: 经校验的新偏好范围。
    """
    if _THIRD_PARTY_TASTE.search(str(payload.get("content", ""))):
        return False
    if payload.get("scope"):
        return payload["scope"] == scope
    content = str(payload.get("content", ""))
    return (scope["setting"] == scope["goal"] == "unknown"
            and (payload.get("kind") == "preference" or _TASTE.search(content) is not None)
            and scope["topic"] in content)


def applicable(payload: dict, query: str) -> bool:
    """先排除对象错位、临时例外和本轮更新，再判断主题相关性。

    参数说明:
        payload: 有效候选（包括置顶点）。
        query: 本轮原文，主动问候为空串。
    """
    scope = payload.get("scope") or {}
    content = str(payload.get("content", ""))
    if payload.get("kind") != "preference" and not _TASTE.search(content):
        return True
    if _THIRD_PARTY_TASTE.search(content) or _other_recipient(query):
        return False
    if _TEMP.search(query) and re.search("想|换|试|改|要|破例", query):
        return False
    if not scope:
        if _CHANGE.search(query) and (_TASTE.search(query) or _NEGATIVE.search(query)):
            return False
        if payload.get("kind") == "preference":
            return bool(query and (_DRINK.search(query) and _DRINK.search(content)
                                  or _TASTE.search(query)))
        return True
    if scope.get("target") != "self" or not _matches(scope, query):
        return False
    topic = scope["topic"]
    if _NEGATIVE.search(query):
        return False
    if topic in query:
        return not _CHANGE.search(query)
    # 「现在喝什么好」是一般推荐请求，单独的时间词不能算改口。
    if _DRINK.search(topic) and _DRINK.search(query):
        return not (_CHANGE.search(query) and _TASTE.search(query))
    if _CHANGE.search(query):
        return False
    # 只在询问品类或为本人挑选时向上匹配，避免把「白巧克力」当成「黑巧克力」。
    if any(topic.endswith(match[1]) for match in _CATEGORY.finditer(query)):
        return True
    return topic.endswith("巧克力") and bool(_COCOA_SNACK.search(query))


def filter_background(query: str, summaries: list[str], topics: tuple[str, ...]) -> list[str]:
    """整段丢弃无法定位说话人或可能复述旧偏好的摘要。

    参数说明:
        query: 当前用户消息。
        summaries: 仅本绑定且已获准使用的摘要。
        topics: 本轮候选中带作用域的主题。
    """
    return [row for row in summaries if isinstance(row, str) and not any(topic in row for topic in topics)
            and applicable({"content": row}, query)]


def supplemental(query: str, points: list[dict]) -> list[dict]:
    """以样本中罕见的连续字串补回向量漏召回的点，最多取两条。

    参数说明:
        query: 本轮文本。
        points: 有界的本绑定有效点样本。
    """
    tokens = {part[i:i + 3] for part in re.findall(r"[\u4e00-\u9fffa-z0-9]{3,}", query[:256].lower())
              for i in range(len(part) - 2)}
    tokens -= {"我喜欢", "你知道", "还记得", "叫什么", "不知道", "为什么", "怎么样", "是不是"}
    matches = []
    freq = Counter()
    for point in points:
        text = point["payload"]["content"].lower()
        shared = {text[i:i + 3] for i in range(len(text) - 2)} & tokens
        if shared:
            freq.update(shared)
            matches.append((point, shared))
    scored = [(sum(1 for token in shared if freq[token] <= 2), point) for point, shared in matches]
    scored.sort(key=lambda pair: (-pair[0], str(pair[1]["id"])))
    return [point for score, point in scored if score][:2]
