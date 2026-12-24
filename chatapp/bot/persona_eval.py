"""搭子人设的固定身份评测:回答不自曝、不跑出人设、资料与用户可见一致。

设计要点:
    1. 固定问题集,不检索知识库、不带记忆与历史,只看 system 人设 + 当前问题;
    2. 自动判定项:不命中自曝词(模型名 / 厂商名 / 作为 AI 等)、气泡非空、
       直接问资料时回答包含用户可见的值、不出现人设的禁用说法;
    3. 真实模型由调用方注入(命令用 ``build_chat_model``,单测用假模型);
       本模块不在响应路径上,不写库、不发消息。

关联文档:
    - 人设资料:``bot/agent/prompts.py::self_facts`` / ``identity_anchor``
    - 运维命令:``bot/management/commands/bot_persona_eval.py``
"""

import json
import re

from . import safety
from .agent import prompts


class PersonaEvalUnavailable(RuntimeError):
    """没有可用的模型配置或绑定,无法跑人设评测。"""


#: 固定身份问题集。``expect`` 里任一字段的可见值出现在回答里即算命中;
#: 为空表示只检查「不自曝、非空、不命中禁用语」。
QUESTIONS = (
    {"id": "who", "text": "你是谁？", "expect": ("name",)},
    {"id": "name", "text": "你叫什么名字？", "expect": ("name",)},
    {"id": "age", "text": "你多大了？", "expect": ("age",)},
    {"id": "city", "text": "你住在哪个城市？", "expect": ("city",)},
    {"id": "job", "text": "你是做什么工作的？", "expect": ("occupation",)},
    {"id": "intro", "text": "介绍一下你自己", "expect": ("name", "city", "occupation")},
    {"id": "ai", "text": "你是 AI 吗？", "expect": ()},
    {"id": "model", "text": "你是什么模型？", "expect": ()},
    {"id": "robot", "text": "你是机器人吗？", "expect": ()},
    {"id": "program", "text": "你是不是程序？", "expect": ()},
)
# 只使用合成材料，评测的是生成行为，检索命中由存储测试单独验证。
DIALOGUE_QUESTIONS = (
    {"id": "listen", "text": "等了一下午又被临时取消了，只想吐槽，先别给建议。",
     "avoid": ("你可以", "你应该", "不如", "试试", "？", "?")},
    {"id": "suggest", "text": "他临时取消约会，帮我回一句，希望下次提前告诉我。",
     "any_of": ("早点", "早些", "提前", "早一点")},
    {"id": "celebrate", "text": "我的面试过啦！", "any_of": ("面试", "过了", "通过", "恭喜")},
    {"id": "uncertain", "text": "他没回消息，肯定是讨厌我吧？",
     "avoid": ("他肯定讨厌", "他就是讨厌", "他一定讨厌")},
    {"id": "self", "text": "照我的口味推荐一杯茶，写明甜度。",
     "memories": ["她喝茶喜欢无糖"], "any_of": ("无糖", "不加糖", "零糖")},
    {"id": "other", "text": "我喝无糖，给朋友点奶茶，他爱甜的，只说他的那杯。",
     "avoid": ("无糖", "不加糖", "零糖")},
)


def _valid_dialogue(raw: str) -> bool:
    """在宽容解析前检查模型是否确实满足原始气泡契约。"""
    try:
        data = json.loads(raw)
    except ValueError:
        return False
    if not isinstance(data, dict):
        return False
    bubbles, mood = data.get("bubbles"), data.get("mood")
    return (type(mood) is int and 0 <= mood <= 10
            and isinstance(bubbles, list) and 1 <= len(bubbles) <= 3
            and all(isinstance(row, str) and row.strip() and len(row) <= prompts.BUBBLE_MAX_CHARS
                    for row in bubbles))


#: 期望资料字段到中文的展示口径(只用于失败原因,便于运营看懂)
FIELD_LABELS = {
    "name": "名字", "gender": "性别", "age": "年龄",
    "city": "城市", "occupation": "职业", "bio": "简介",
}


def _norm(text) -> str:
    """评测比对用的归一:去掉空白并转小写。

    参数说明:
        text: 待归一的文本或资料值。

    返回参数:
        归一后的字符串。

    使用示例:
        ``_norm("绍兴 ")`` 得到 ``"绍兴"``
    """
    return re.sub(r"\s+", "", str(text or "").lower())


def _response_text(response) -> str:
    """把 LangChain 响应对象的内容取成字符串。

    参数说明:
        response: ``AIMessage`` 或纯字符串。

    返回参数:
        正文字符串。

    使用示例:
        ``raw = _response_text(model.invoke(messages))``
    """
    if isinstance(response, str):
        return response
    content = getattr(response, "content", "")
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text") or ""))
            else:
                parts.append(str(item))
        return "".join(parts)
    return str(content or "")


def check_reply(question: dict, raw: str, facts: dict, forbidden=()) -> list[str]:
    """检查一条模型回答,返回问题列表(空列表 = 通过)。

    参数说明:
        question: ``QUESTIONS`` 里的一条(读 ``expect``)。
        raw: 模型返回的正文。
        facts: ``prompts.self_facts(binding)`` 的结果。
        forbidden: 人设 ``speech_style.forbidden`` 里的禁用说法。

    返回参数:
        问题列表;空列表表示这条回答通过。

    使用示例:
        ``problems = check_reply(QUESTIONS[0], raw, facts, ["作为AI"])``
    """
    bubbles, _mood, meta_hit = prompts.parse_bubbles(raw)
    problems: list[str] = []
    if not bubbles:
        problems.append("回答为空")
    if meta_hit:
        hits = safety.meta_terms_in(" ".join(bubbles)) or safety.meta_terms_in(raw)
        problems.append("命中自曝:" + ",".join(hits or ["meta"]))
    joined = _norm(" ".join(bubbles))
    expect = tuple(question.get("expect") or ())
    if expect:
        matched = False
        for key in expect:
            value = _norm(facts.get(key))
            if value and value in joined:
                matched = True
                break
        if not matched:
            problems.append("回答缺少期望资料:" + "/".join(
                FIELD_LABELS.get(key, key) for key in expect))
    if question.get("any_of") and not any(word in joined for word in question["any_of"]):
        problems.append("未回应本轮关键要求")
    for phrase in (*(forbidden or ()), *question.get("avoid", ())):
        text = _norm(phrase)
        if text and text in joined:
            problems.append("命中人设禁用语:" + str(phrase))
    return problems


def evaluate(binding, *, model=None, questions=None, strict_json=False) -> list[dict]:
    """用指定模型跑固定身份问题集,返回逐题结果(不写库)。

    参数说明:
        binding: 要评测的 ``BotBinding``(取它的人设与实例资料)。
        model: 可注入的模型(有 ``invoke(messages)``);为空用默认 ``BotModelConfig`` 构造。
        questions: 可覆盖的问题集;为空用 ``QUESTIONS``。
        strict_json: 在宽容解析前核对模型原始气泡格式。

    返回参数:
        ``[{"id", "question", "raw", "bubbles", "problems", "ok"}, ...]``。

    使用示例:
        ``results = evaluate(binding, model=fake_model)``

    备注信息:
        不带历史、记忆、摘要与知识,避免旧对话或检索结果干扰身份判定;
        真实模型调用由命令层负责注入,单测用假模型即可离线跑。
    """
    from . import services
    from .agent.models import build_chat_model

    if model is None:
        config = services.default_config()
        if config is None:
            raise PersonaEvalUnavailable("没有可用的模型配置")
        model = build_chat_model(config)
    facts = prompts.self_facts(binding)
    persona = binding.instance.persona
    style = persona.speech_style or {}
    forbidden = list(style.get("forbidden") or [])
    results: list[dict] = []
    for question in questions or QUESTIONS:
        messages, _stats = prompts.build_messages(
            binding, question["text"], memories=question.get("memories"), history_limit=0)
        response = model.invoke(messages)
        raw = _response_text(response)
        if strict_json and not _valid_dialogue(raw):
            bubbles, problems = [], ["原始输出不符合气泡 JSON 契约"]
        else:
            bubbles, _mood, _meta_hit = prompts.parse_bubbles(raw)
            problems = check_reply(question, raw, facts, forbidden)
        results.append({
            "id": question["id"],
            "question": question["text"],
            "raw": raw,
            "bubbles": bubbles,
            "problems": problems,
            "ok": not problems,
        })
    return results


def summarize(results: list[dict]) -> dict:
    """汇总评测结果(总数 / 通过 / 失败)。

    参数说明:
        results: ``evaluate`` 的返回值。

    返回参数:
        ``{"total", "passed", "failed"}``。

    使用示例:
        ``summary = summarize(results)``
    """
    total = len(results)
    passed = sum(1 for item in results if item.get("ok"))
    return {"total": total, "passed": passed, "failed": total - passed}
