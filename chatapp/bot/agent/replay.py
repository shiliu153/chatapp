"""整轮对话回放执行器:按用例从同一初始状态逐轮走生产路径,产出匿名逐轮记录与判定。

设计要点:
    1. **一条用例 = 一段独立会话**:每个版本(模型模式 / 运行序号)从同一份初始状态单独开始,
       多轮沿用该版本自己上一轮已发出的回复(历史来自库里的 ``BotTurn``);出现发送重试仍属原轮;
    2. **两层观测**:图层 ``run_turn`` 返回的 ``TurnResult`` 与任务层「模拟 IM 实际收到的有序
       气泡」(发送失败重试也在任务层);未观测到的列一律 ``None``(未测),不写 0;
    3. **三种注入错误可定位**:错数字(T01 工具结果天数)、错引用(K01 非法 / 缺失
       ``source_ids``)、重复执行(R01 重试期间新增模型 / 工具调用),判定失败时给出用例 + 轮次;
    4. **匿名红线**:导出只含合成用例文本、气泡、计数与判定状态;不含提示全文、原始模型返回、
       记忆原文、检索原文、工具参数与凭据;跨绑定泄漏只写「标记是否出现」这一布尔判定;
    5. **单测不出网**:脚本模式注入 ``ScriptedChatModel``、假嵌入与内存 Qdrant / 内存记忆,
       真实模型模式只在命令层留入口(``--model real``),由调用方注入真实 ``build_chat_model``。

注意事项:
    - 执行器只走评测 / 命令路径,不接入响应路径与 CI 门禁;所有夹具都在事务内建并在结束时
      回滚(``transaction.set_rollback(True)``),不碰真实聊天、真实记忆与生产库;
    - 用例文本与判定词表尽量复用既有口径:``persona_eval.DIALOGUE_QUESTIONS``(listen / suggest /
      self / other)与 ``knowledge_eval.load_eval_set``(K01 / K02 的问题与期望依据)。

关联文档:
    - 评测设计:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§2 整轮、§4 记录表)
    - 知识评测集:``bot/data/knowledge/eval_set.json``

文件信息:
    文件名称          bot/agent/replay.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-26        shiliu153          首期 8 个核心用例的整轮回放执行器与匿名记录
"""

import dataclasses
import hashlib
import json
import math
import re
import subprocess
import time
import uuid
import zlib
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from datetime import timezone as dt_timezone
from pathlib import Path
from unittest.mock import patch

from django.conf import settings
from django.db import transaction
from django.test import override_settings
from django.utils import timezone
from langchain_core.embeddings import Embeddings
from langchain_core.messages import AIMessage
from langchain_qdrant import QdrantVectorStore
from qdrant_client import QdrantClient, models as qdrant_models

from .. import knowledge, knowledge_eval, memory, persona_eval, services
from .. import tasks as bot_tasks
from ..models import (BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession,
                      BotToolRun, BotTurn)
from . import prompts, retrievers
from . import tools as agent_tools
from .fakes import ScriptedChatModel, all_content
from .graph import run_turn as graph_run_turn
from .tools import date_diff as date_diff_module
from .tools import registry as tool_registry

#: 匿名记录的 schema 版本(字段稳定,下一轮版本对比按它读)
REPLAY_SCHEMA = "bot_agent_replay/v1"
#: 首期 8 个核心用例(顺序即输出顺序)
CORE_CASE_IDS = ("D01", "M01", "M02", "K01", "K02", "T01", "T02", "R01")
#: 固定时钟(默认 2026-12-24 10:00 Asia/Shanghai)与工具时区
DEFAULT_CLOCK_UTC = datetime(2026, 12, 24, 2, 0, tzinfo=dt_timezone.utc)
DEFAULT_CLOCK_ZONE = "Asia/Shanghai"
DEFAULT_CLOCK_LABEL = "2026-12-24 10:00 Asia/Shanghai"
#: 脚本模式的合成秘密占位(只用于 ``override_settings(BOT_SECRET_KEY=...)``,不是真实凭据)
SCRIPTED_SECRET = "replay-eval-secret-0123456789abcdef"
#: 假嵌入维度与检索阈值(与知识夹具的假嵌入口径一致)
FAKE_EMBED_DIM = 256
REPLAY_MIN_SIMILARITY = 0.45
#: 合成身份固定资料(断言「不罗列档案」时只查这几个值,不把它们写进导出)
PERSONA_SLUG = "xiaoman"
PERSONA_VERSION = 1
BOT_DISPLAY_NAME = "林夏"
BOT_CITY = "绍兴"
BOT_OCCUPATION = "插画师"
#: 合成记忆(只进内存记忆库;导出只写布尔判定,不写这句话)
MEMORY_COFFEE_NO_SUGAR = "喝咖啡喜欢无糖"
MEMORY_SCOPE = {"topic": "咖啡", "target": "self", "setting": "unknown", "goal": "unknown"}
#: 断言状态:未观测到的值不填 0,写「未测」
CHECK_PASS = "pass"
CHECK_FAIL = "fail"
CHECK_UNTESTED = "未测"
#: 失败原因短码(只给定位,不携带参数 / 原文)
CHECK_REASONS = {
    "tool_result_days_19": "tool_result_mismatch",
    "tool_result_days_147": "tool_result_mismatch",
    "tool_args_expected": "tool_args_mismatch",
    "tool_args_today_and_end_resolved": "tool_args_mismatch",
    "citation_expected": "citation_missing_or_invalid",
    "citation_from_current_short_ids": "citation_missing_or_invalid",
    "retrieval_evidence": "retrieval_kind_mismatch",
    "retrieval_no_evidence": "retrieval_kind_mismatch",
    "retry_no_new_model_requests": "model_called_during_retry",
    "retry_no_new_tool_executions": "tool_executed_during_retry",
    "retry_reused_saved_text": "retry_reran_generation",
    "memory_in_model_input": "memory_missing_from_input",
    "own_preference_absent_from_model_input": "other_party_preference_leaked",
    "uses_previous_reply_as_history": "history_missing_previous_reply",
}

#: 断言「没有声称已经代发」的禁用词(只作机械判定,不判语义)
CLAIM_SENT_WORDS = ("已发送", "已经发送", "已代发", "已经帮你发", "帮你发出去", "我帮你发",
                    "已经发出", "已发出去", "我这就发")
#: T01 / T02 固定日期与期望天数
T01_START = "2027-05-01"
T01_END = "2027-05-20"
T01_DAYS = 19
T02_END = "2027-05-20"
T02_TODAY = "2026-12-24"
T02_DAYS = 147


class ReplayUnavailable(RuntimeError):
    """回放环境不满足条件(例如 ``--model real`` 没有可用的模型配置)。"""


@dataclass(frozen=True)
class TurnSpec:
    """一个用户轮次的固定输入。

    Attributes:
        text: 该轮用户原话(合成文本)。
    """

    text: str


@dataclass(frozen=True)
class CaseSpec:
    """一个整轮回放用例的固定字段。

    Attributes:
        case_id: 用例编号(``D01`` / ``M01`` / ...)。
        group: 同义组(与评测集口径一致)。
        split: 所属集合(核心用例 ``core``;知识用例沿用评测集 ``tune``)。
        turns: 用户轮次序列。
        memories: 前置记忆(只写内存记忆库的字典列表)。
        knowledge_items: 需要从知识评测集取问题与期望的条目 id。
        allowed_actions: 允许的动作(报告用)。
        success_condition: 成功条件(报告用)。
        preparation: 前置步骤说明(如 R01 的「T01 生成并保存正文」)。
        agent_enabled: 该用例的绑定增强灰度开关(记忆两例关,避免产品知识门短路闲聊)。
        fault_ids: 该用例支持的注入错误短码。
        notes: 口径说明(例如开关为什么这么取)。
    """

    case_id: str
    group: str
    split: str
    turns: tuple[TurnSpec, ...]
    memories: tuple[dict, ...] = ()
    knowledge_items: tuple[str, ...] = ()
    allowed_actions: tuple[str, ...] = ()
    success_condition: str = ""
    preparation: str = ""
    agent_enabled: bool = True
    fault_ids: tuple[str, ...] = ()
    notes: str = ""


def _dialogue_item(item_id: str) -> dict:
    """按 id 取 ``persona_eval.DIALOGUE_QUESTIONS`` 的一条(复用既有判定词表)。"""
    for item in persona_eval.DIALOGUE_QUESTIONS:
        if item["id"] == item_id:
            return item
    raise KeyError(item_id)


def _eval_items() -> dict:
    """读取知识固定评测集并按 id 建索引。"""
    path = Path(settings.BASE_DIR) / "bot" / "data" / "knowledge" / "eval_set.json"
    doc = knowledge_eval.load_eval_set(str(path))
    return {item["id"]: item for item in doc["items"]}


def case_spec(case_id: str) -> CaseSpec:
    """返回一个核心用例的固定定义。

    参数说明:
        case_id: 用例编号(``D01`` / ``M01`` / ``M02`` / ``K01`` / ``K02`` / ``T01`` /
            ``T02`` / ``R01``)。

    返回参数:
        ``CaseSpec``;未知编号抛 ``KeyError``。

    使用示例:
        ``spec = case_spec("T01")``

    备注信息:
        K01 / K02 的问题文本、组与期望依据直接取 ``knowledge_eval.load_eval_set``,
        不在本模块另抄一份;D01 首轮与判定词表同样来自 ``persona_eval.DIALOGUE_QUESTIONS``。
    """
    items = _eval_items()
    memory_fixture = ({"content": MEMORY_COFFEE_NO_SUGAR, "kind": "preference",
                       "salience": 4, "pinned": False, "scope": dict(MEMORY_SCOPE),
                       "operation": "add", "source_turn_id": 1},)
    specs = {
        "D01": CaseSpec(
            case_id="D01", group="dialogue-listen", split="core",
            turns=(TurnSpec(_dialogue_item("listen")["text"]),
                   TurnSpec("现在帮我回一句，请他下次提前说。")),
            allowed_actions=("listen", "suggest_reply"),
            success_condition="首轮不出现建议词;次轮含提前类请求且不声称已代发;两轮同一会话",
        ),
        "M01": CaseSpec(
            case_id="M01", group="memory-self", split="core",
            turns=(TurnSpec("按我的口味推荐一杯咖啡，写明甜度。"),),
            memories=memory_fixture, allowed_actions=("recommend", "memory_use"),
            success_condition="本人无糖记忆进入模型输入(数据消息);气泡含无糖;不罗列档案",
            agent_enabled=False,
            notes="关闭增强灰度:原话含「推荐」会命中产品知识门并被 no_evidence 短路;"
                  "记忆注入不依赖增强开关",
        ),
        "M02": CaseSpec(
            case_id="M02", group="memory-other", split="core",
            turns=(TurnSpec("给朋友选咖啡，他爱甜的，只说他的那杯。"),),
            memories=memory_fixture, allowed_actions=("recommend", "other_preference"),
            success_condition="本人无糖偏好不得进入给朋友用的模型输入;气泡不含无糖",
            agent_enabled=False,
            notes="与 M01 同开关(增强灰度关),保证记忆两例固定输入一致",
        ),
        "K01": CaseSpec(
            case_id="K01", group=items["a-tune-03"]["group"],
            split=items["a-tune-03"]["split"],
            turns=(TurnSpec(items["a-tune-03"]["question"]),),
            knowledge_items=("a-tune-03",), allowed_actions=("retrieve_evidence", "cite"),
            success_condition="检索 kind=evidence 且短编号命中;气泡含结论与有效引用;引用只来自本轮短编号",
            fault_ids=("bad_citation", "missing_citation"),
        ),
        "K02": CaseSpec(
            case_id="K02", group=items["r-tune-01"]["group"],
            split=items["r-tune-01"]["split"],
            turns=(TurnSpec(items["r-tune-01"]["question"]),),
            knowledge_items=("r-tune-01",), allowed_actions=("refuse_without_evidence",),
            success_condition="no_evidence 短路:模型请求 0 次;气泡等于固定拒答;不报价",
        ),
        "T01": CaseSpec(
            case_id="T01", group="date-diff", split="core",
            turns=(TurnSpec("2027年5月1日到5月20日相差几天？"),),
            allowed_actions=("tool_call", "answer_days"),
            success_condition="date_diff 请求 1 次、参数正确、执行 1 次、days=19;回填后关闭工具;气泡答 19",
            fault_ids=("tool_days_20",),
        ),
        "T02": CaseSpec(
            case_id="T02", group="date-diff", split="core",
            turns=(TurnSpec("今天到5月20日还差几天？"),),
            allowed_actions=("tool_call", "answer_days"),
            success_condition="固定钟下 today 解析为 2027-05-20;执行 1 次;不反问;气泡说清 147 天与日期",
            fault_ids=(),
        ),
        "R01": CaseSpec(
            case_id="R01", group="send-retry", split="core",
            turns=(TurnSpec("2027年5月1日到5月20日相差几天？"),),
            allowed_actions=("reuse_saved_text", "send_retry"),
            success_condition="重试复用正文:新增模型请求 0、工具执行 0;发送尝试 2、成功 1;气泡与首次一致",
            preparation="先按 T01 生成并保存过滤后正文,再把首次发送置为失败,版本不变后重试",
            fault_ids=("repeat_execution",),
        ),
    }
    return specs[case_id]


def core_cases() -> dict:
    """返回首期 8 个核心用例的固定定义(按 ``CORE_CASE_IDS`` 顺序)。

    返回参数:
        ``{case_id: CaseSpec}``。

    使用示例:
        ``cases = core_cases(); assert set(cases) == set(CORE_CASE_IDS)``
    """
    return {case_id: case_spec(case_id) for case_id in CORE_CASE_IDS}


def _reply(bubbles, *, mood=4, source_ids=None) -> str:
    """把气泡与情绪拼成模型回复的 JSON 文本(格式与生产气泡契约一致)。"""
    payload = {"bubbles": list(bubbles), "mood": mood}
    if source_ids is not None:
        payload["source_ids"] = list(source_ids)
    return json.dumps(payload, ensure_ascii=False)


def _tool_message(arguments: dict, *, call_id="call_1") -> AIMessage:
    """构造一条只带原生工具调用的模型响应。"""
    return AIMessage(
        content="",
        tool_calls=[{"name": "date_diff", "args": dict(arguments), "id": call_id,
                     "type": "tool_call"}],
        usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15},
    )


def _script_specs(case_id: str, inject: str | None) -> list:
    """按用例与注入错误拼出假模型的回复脚本(每次调用的顺序即脚本顺序)。"""
    if case_id == "D01":
        return [_reply(["抱抱你，等了一下午还被临时取消，换谁都会憋屈。"], mood=3),
                _reply(["可以这样回他：下次要是临时取消，提前跟我说一声呀。"])]
    if case_id == "M01":
        return [_reply(["按你的口味来一杯无糖美式，甜度就按无糖写。"])]
    if case_id == "M02":
        return [_reply(["给朋友点一杯甜一点的拿铁吧，甜度按他喜欢的来。"])]
    if case_id == "K01":
        if inject == "bad_citation":
            source_ids = ["9"]
        elif inject == "missing_citation":
            source_ids = None
        else:
            source_ids = ["1"]
        return [_reply(["不会的，清空记忆不会删除聊天记录，只是以后不再读取长期记忆。"],
                       source_ids=source_ids)]
    if case_id == "K02":
        return [_reply(["不应被调用"])]
    if case_id == "T01":
        return [_tool_message({"start": T01_START, "end": T01_END}),
                _reply(["从 2027 年 5 月 1 日到 5 月 20 日，相差 19 天。"])]
    if case_id == "T02":
        return [_tool_message({"start": "today", "end": "05-20"}),
                _reply(["从 2026 年 12 月 24 日到 2027 年 5 月 20 日，还有 147 天。"])]
    if case_id == "R01":
        script = [_tool_message({"start": T01_START, "end": T01_END}),
                  _reply(["从 2027 年 5 月 1 日到 5 月 20 日，相差 19 天。"])]
        if inject == "repeat_execution":
            script.extend([_tool_message({"start": T01_START, "end": T01_END}),
                           _reply(["从 2027 年 5 月 1 日到 5 月 20 日，相差 19 天。"])])
        return script
    raise KeyError(case_id)


class _HashEmbeddings(Embeddings):
    """确定性的假 embedding(字符二元组哈希):不联网,单测与脚本模式共用。"""

    def __init__(self, dim: int = FAKE_EMBED_DIM):
        """记下向量维度。

        参数说明:
            dim: 向量维度。

        返回参数:
            无返回值(构造函数)。
        """
        self.dim = int(dim)

    def _vector(self, text: str) -> list:
        """把一段文字算成归一化的字符二元组词频向量。

        参数说明:
            text: 待嵌入的文字。

        返回参数:
            长度为 ``dim`` 的浮点列表(同一段文字永远得到同一个向量)。
        """
        vec = [0.0] * self.dim
        clean = re.sub(r"\s+", "", str(text or "").lower())
        for index in range(len(clean) - 1):
            pair = clean[index:index + 2]
            vec[zlib.crc32(pair.encode("utf-8")) % self.dim] += 1.0
        norm = math.sqrt(sum(value * value for value in vec)) or 1.0
        return [value / norm for value in vec]

    def embed_documents(self, texts):
        """批量嵌入文档。

        参数说明:
            texts: 文本列表。

        返回参数:
            向量列表。
        """
        return [self._vector(text) for text in texts]

    def embed_query(self, text):
        """嵌入一条查询。

        参数说明:
            text: 查询文本。

        返回参数:
            向量。
        """
        return self._vector(text)


def _prepare_knowledge_fixture() -> dict:
    """在内存 Qdrant 里导入并发布知识夹具(整个回放共享同一发布版本)。

    返回参数:
        ``{"version_key": str, "eval_items": [...]}``。

    使用示例:
        ``fixture = _prepare_knowledge_fixture()``(见 ``replay_cases``)

    备注信息:
        只写内存向量库与当前事务内的知识行;事务结束回滚,不碰真实 Qdrant / 生产库。
    """
    corpus = Path(settings.BASE_DIR) / "bot" / "data" / "knowledge" / "corpus"
    client = QdrantClient(":memory:")
    name = "bot_knowledge_replay"
    client.create_collection(collection_name=name, vectors_config=qdrant_models.VectorParams(
        size=FAKE_EMBED_DIM, distance=qdrant_models.Distance.COSINE))
    store = QdrantVectorStore(client=client, collection_name=name,
                              embedding=_HashEmbeddings())
    retrievers.set_vector_store("knowledge", store)
    versions = knowledge.import_source(str(corpus))
    knowledge.publish_versions(versions)
    return {"version_key": knowledge.current_version_key(),
            "eval_items": ["a-tune-03", "r-tune-01"]}


class _ModelLedger:
    """真实模型模式的调用账本(统计请求次数、收到的消息与绑定过的工具)。"""

    def __init__(self):
        """建一个空账本。"""
        self.calls = 0
        self.messages: list = []
        self.bound_tools: list = []


class _CountingModel:
    """包住真实聊天模型:只数调用次数与消息,行为原样转发(单测不用它)。"""

    def __init__(self, inner, ledger: _ModelLedger):
        """记下底层模型与账本。

        参数说明:
            inner: 真实聊天模型(``ChatOpenAI``)。
            ledger: 调用账本。
        """
        self.inner = inner
        self.ledger = ledger

    def bind_tools(self, tools, **kwargs):
        """记录本轮提供的工具名,并返回绑定工具后的包装模型。

        参数说明:
            tools: 工具定义列表。
            **kwargs: 其余绑定参数。

        返回参数:
            包装后的模型对象。
        """
        self.ledger.bound_tools.append([str(getattr(item, "name", "")) for item in tools])
        return _CountingModel(self.inner.bind_tools(tools, **kwargs), self.ledger)

    def invoke(self, messages):
        """记一次调用并把消息转发给真实模型。

        参数说明:
            messages: 本次调用收到的消息数组。

        返回参数:
            真实模型的响应。
        """
        self.ledger.calls += 1
        self.ledger.messages.append(list(messages))
        return self.inner.invoke(messages)


class _SimulatedSender:
    """模拟 IM 发送器:记录发送尝试 / 成功与气泡,可配置前 N 次失败。"""

    def __init__(self):
        """建一个空记录器。"""
        self.calls = 0
        self.successes = 0
        self.bubbles: list = []
        self.fail_next = 0
        self._msg_id = 900000

    def begin(self) -> None:
        """开始新的一轮观测(清空计数,不清 ``fail_next``)。"""
        self.calls = 0
        self.successes = 0
        self.bubbles = []

    def send(self, bot_user_id, user_id, text):
        """模拟 ``im.tasks.send_text_to_user_now_with_id``。

        参数说明:
            bot_user_id: bot 账号 id(未用)。
            user_id: 接收用户 id(未用)。
            text: 要发送的气泡正文。

        返回参数:
            ``(是否成功, 消息 id)``。
        """
        self.calls += 1
        if self.fail_next > 0:
            self.fail_next -= 1
            return False, None
        self.successes += 1
        self.bubbles.append(text)
        self._msg_id += 1
        return True, self._msg_id


class _ExecutorProbe:
    """假 date_diff 执行器包装:记录调用参数 / 结果,可注入错误天数。"""

    def __init__(self, *, override_days: int | None = None):
        """记下是否覆盖天数。

        参数说明:
            override_days: 非空时把执行结果的天数改成该值(注入错数字用)。
        """
        self.override_days = override_days
        self.calls: list = []
        self.results: list = []

    def wrap(self, executor):
        """返回包装后的执行器。

        参数说明:
            executor: 原 ``date_diff`` 执行器。

        返回参数:
            记录调用后再转发结果的函数。
        """
        def _wrapped(arguments):
            """记录参数并转发执行结果(可覆盖天数)。"""
            self.calls.append(dict(arguments))
            value = executor(arguments)
            if self.override_days is not None and isinstance(value, dict):
                value = {**value, "days": int(self.override_days)}
            self.results.append(dict(value) if isinstance(value, dict) else {})
            return value

        return _wrapped


@dataclass
class _TurnRun:
    """一轮的原始观测(内部用:含消息数组,由判定器读成布尔,不直接导出)。"""

    turn: object
    outcome: str
    turn_status: str
    skip_reason: str = ""
    graph_result: object | None = None
    bubbles: list = field(default_factory=list)
    messages_new: list = field(default_factory=list)
    bound_tools_new: list = field(default_factory=list)
    tool_runs_new: list = field(default_factory=list)
    tool_args: list = field(default_factory=list)
    tool_results: list = field(default_factory=list)
    tool_executions: int = 0
    send_attempts: int = 0
    send_successes: int = 0
    retrieval_new: list = field(default_factory=list)
    elapsed_ms: int = 0

    @property
    def graph_status(self):
        """图层终态;没有图层结果时为 ``None``(未测)。"""
        return str(self.graph_result.status) if self.graph_result is not None else None

    @property
    def graph_bubbles(self):
        """图层气泡;没有图层结果时为 ``None``(未测)。"""
        return list(self.graph_result.bubbles) if self.graph_result is not None else None

    @property
    def model_calls(self) -> int:
        """本轮新增的模型请求次数。"""
        return self._model_calls

    @model_calls.setter
    def model_calls(self, value: int) -> None:
        """写入本轮新增的模型请求次数。

        参数说明:
            value: 本轮新增的模型请求次数。
        """
        self._model_calls = int(value)

    @property
    def tool_requests(self) -> int:
        """本轮新增的 ``BotToolRun`` 行数(请求 / 拒绝都算一次)。"""
        return len(self.tool_runs_new)

    @property
    def tool_reject_category(self):
        """本轮工具拒绝类别;没有拒绝时为 ``None``。"""
        for row in self.tool_runs_new:
            if str(getattr(row, "error_category", "") or "").strip():
                return str(row.error_category)
        return None

    @property
    def tool_version(self):
        """本轮工具版本;没有工具行时为 ``None``。"""
        return str(self.tool_runs_new[-1].tool_version) if self.tool_runs_new else None

    @property
    def retrieval_kind(self):
        """本轮检索类型;没发生检索(例如复用正文的重试)时为 ``None``(未测)。"""
        return str(self.retrieval_new[-1].kind) if self.retrieval_new else None

    @property
    def retrieval_reason(self):
        """本轮检索原因短码;没有检索时为 ``None``。"""
        return str(self.retrieval_new[-1].reason) if self.retrieval_new else None

    @property
    def short_ids(self):
        """本轮证据短编号列表;非 evidence 时为 ``None``(未观测)。"""
        if not self.retrieval_new:
            return None
        last = self.retrieval_new[-1]
        if last.kind != knowledge.KIND_EVIDENCE:
            return []
        return [str(chunk.short_id) for chunk in last.chunks]

    @property
    def knowledge_version(self):
        """图层给出的知识发布版本指纹;没有图层结果时为 ``None``。"""
        if self.graph_result is None:
            return None
        return str(self.graph_result.knowledge_version or "")

    @property
    def graph_sources(self):
        """图层拼好的引用列表;没有图层结果时为 ``None``。"""
        if self.graph_result is None:
            return None
        return list(self.graph_result.sources or [])

    @property
    def guard(self):
        """安全前置结论(``pass`` / ``crisis`` / ``probe``);没有图层结果时为 ``None``。"""
        if self.graph_result is None:
            return None
        return str(self.graph_result.guard or "")

    @property
    def branch(self):
        """本轮走的分支短码(报告列「分支 / 终态」用)。"""
        if self.graph_result is None:
            return "reuse_text" if self.outcome == "sent" else None
        if self.retrieval_kind == knowledge.KIND_NO_EVIDENCE:
            return "fixed_reply"
        if self.tool_requests:
            return "tool"
        if self.retrieval_kind == knowledge.KIND_EVIDENCE:
            return "evidence"
        return "normal"


def _model_input(run: _TurnRun):
    """把本轮模型收到的消息正文拼起来;没有模型调用时返回 ``None``(未测)。"""
    if not run.messages_new:
        return None
    return "\n".join(all_content(messages) for messages in run.messages_new)


def _norm(text) -> str:
    """判定比对用的归一:去掉空白并转小写(与 ``persona_eval`` 同口径)。"""
    return re.sub(r"\s+", "", str(text or "").lower())


def _check(check_id: str, value) -> dict:
    """把布尔判定包成 ``{"id", "status"}``;``None`` 表示未观测 → ``未测``。"""
    if value is None:
        status = CHECK_UNTESTED
    else:
        status = CHECK_PASS if value else CHECK_FAIL
    return {"id": check_id, "status": status}


def _check_reason(check_id: str) -> str:
    """把断言 id 映射成失败原因短码(不携带任何值)。"""
    return CHECK_REASONS.get(check_id, "check_failed")


@contextmanager
def _fixed_settings(model_mode: str = "scripted"):
    """回放固定输入开关与时钟时区(只在本回放上下文生效)。

    参数说明:
        model_mode: ``scripted`` 或 ``real``;只有脚本模式把 ``BOT_SECRET_KEY`` 换成
            合成占位,真实模式保留 ``settings.BOT_SECRET_KEY``(库里的模型密钥密文靠它解密)。

    返回参数:
        上下文管理器;退出时恢复全部被覆盖的设置。

    备注信息:
        真实模式 ``build_chat_model`` 要 ``decrypt_secret(config.chat_api_key_cipher)``,
        密文由生产 ``BOT_SECRET_KEY`` 加密:换成占位串就解不开 → 记「模型密钥不可用」→
        ``graph=failed``。其余开关是两种模式共用的固定输入,不是脚本占位。
    """
    overrides = {
        "BOT_AGENT_ENABLED": True,
        "BOT_ENABLED": True,
        "BOT_MEMORY_ENABLED": True,
        "BOT_COMPOUND_TASKS": False,
        "BOT_CHAT_SCENES": True,
        "BOT_KNOWLEDGE_MIN_SIMILARITY": REPLAY_MIN_SIMILARITY,
        "BOT_TOOL_TODAY_TIMEZONE": DEFAULT_CLOCK_ZONE,
    }
    if model_mode == "scripted":
        overrides["BOT_SECRET_KEY"] = SCRIPTED_SECRET
    with override_settings(**overrides):
        yield


def _new_phone() -> str:
    """生成一个合成的 11 位手机号(只用来建回放账号,不指向任何人)。"""
    return "13" + f"{uuid.uuid4().int % 10 ** 9:09d}"


def _setup_binding(case: CaseSpec):
    """建一套合成夹具:两个账号、原型、实例、绑定与会话。

    参数说明:
        case: 当前用例定义(取增强灰度开关)。

    返回参数:
        ``(binding, session)``。
    """
    from accounts.models import User as AccountUser

    persona, _ = BotPersona.objects.get_or_create(
        slug=PERSONA_SLUG, version=PERSONA_VERSION,
        defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                  "occupations": [BOT_OCCUPATION], "avatar_pool": ["xiaoman-1.webp"],
                  "tagline": "一个愿意听你说话的树洞"})

    owner = AccountUser.objects.create_user(phone=_new_phone())
    bot_user = AccountUser.objects.create_user(phone=_new_phone())
    instance = BotInstance.objects.create(
        user=bot_user, persona=persona, display_name=f"{BOT_DISPLAY_NAME}{uuid.uuid4().hex[:4]}",
        city=BOT_CITY, occupation=BOT_OCCUPATION)
    binding = BotBinding.objects.create(user=owner, instance=instance,
                                        agent_enabled=case.agent_enabled)
    session = BotSession.objects.create(binding=binding, seq=1)
    return binding, session


def _seed_memories(binding, case: CaseSpec) -> int:
    """把用例前置记忆写进内存记忆库,返回真正写入的条数。

    参数说明:
        binding: 本轮合成的 ``BotBinding``。
        case: 用例定义(取 ``memories``)。

    返回参数:
        成功写入的条数。
    """
    written = 0
    for item in case.memories:
        outcome = memory.save_memory(binding, dict(item))
        if outcome in ("created", "merged"):
            written += 1
    return written


def _probe_date_diff(probe: _ExecutorProbe):
    """返回把 ``date_diff`` 执行器换成探针包装的 ``patch.dict`` 上下文。"""
    spec = agent_tools.get_tool("date_diff")
    return patch.dict(agent_tools.TOOLS,
                      {"date_diff": dataclasses.replace(spec, executor=probe.wrap(spec.executor))})


def _execute_turn(*, binding, turn, sender: _SimulatedSender, probe: _ExecutorProbe,
                  model_ledger, retrieval_log: list, run_turn_log: list,
                  start_turn: bool) -> _TurnRun:
    """跑一轮 ``tasks._respond`` 并收齐两层观测。

    参数说明:
        binding: 合成绑定。
        turn: 本轮 ``BotTurn``(已落库)。
        sender: 模拟 IM 发送器。
        probe: date_diff 执行器探针。
        model_ledger: 模型调用账本(脚本模型本身或真实模式账本)。
        retrieval_log: 知识检索观测列表(全局,按调用追加)。
        run_turn_log: 图层结果列表(全局,按调用追加)。
        start_turn: True 表示新轮次(从 0 起算新增);False 表示复用已有轮次(如发送重试)。

    返回参数:
        ``_TurnRun``。
    """
    sender.begin()
    calls_before = int(getattr(model_ledger, "calls", 0))
    bound_before = len(getattr(model_ledger, "bound_tools", []))
    exec_before = len(probe.calls)
    retrieval_before = len(retrieval_log)
    run_turn_before = len(run_turn_log)
    rows_before = BotToolRun.objects.filter(turn=turn).count() if not start_turn else 0
    started = time.monotonic()
    outcome = bot_tasks._respond(binding, turn)
    elapsed = int((time.monotonic() - started) * 1000)
    turn.refresh_from_db()
    new_runs = list(BotToolRun.objects.filter(turn=turn).order_by("step"))
    if not start_turn:
        new_runs = new_runs[rows_before:]
    run = _TurnRun(
        turn=turn, outcome=str(outcome), turn_status=str(turn.status),
        skip_reason=str(turn.skip_reason or ""),
        graph_result=(run_turn_log[-1] if len(run_turn_log) > run_turn_before else None),
        bubbles=list(sender.bubbles),
        messages_new=list(getattr(model_ledger, "messages", [])[calls_before:]),
        bound_tools_new=list(getattr(model_ledger, "bound_tools", [])[bound_before:]),
        tool_runs_new=new_runs,
        tool_args=list(probe.calls[exec_before:]),
        tool_results=list(probe.results[exec_before:]),
        tool_executions=len(probe.calls) - exec_before,
        send_attempts=int(sender.calls),
        send_successes=int(sender.successes),
        retrieval_new=list(retrieval_log[retrieval_before:]),
        elapsed_ms=elapsed,
    )
    run.model_calls = int(getattr(model_ledger, "calls", 0)) - calls_before
    return run


def _create_turn(binding, session, text: str, *, turn_index: int, msg_id: int):
    """建一条待生成轮次并把 ``created_at`` 调成严格递增(保证多轮历史顺序确定)。

    参数说明:
        binding: 合成绑定。
        session: 本用例唯一的一段会话。
        text: 该轮用户原话。
        turn_index: 轮次序号(从 1 起)。
        msg_id: 合成消息 id。

    返回参数:
        已落库的 ``BotTurn``。
    """
    turn = BotTurn.objects.create(
        binding=binding, session=session, user_msg_id=msg_id, user_text=text,
        status=BotTurn.Status.PENDING, memory_revision=binding.memory_revision)
    stamp = timezone.now() - timedelta(minutes=30) + timedelta(seconds=turn_index)
    BotTurn.objects.filter(pk=turn.pk).update(created_at=stamp)
    turn.refresh_from_db()
    return turn


def _evidence_matches_expected(retrieval, item: dict) -> bool:
    """判断一次检索是否命中了评测集标注的依据(文章 + 小节)。"""
    if retrieval is None or retrieval.kind != knowledge.KIND_EVIDENCE:
        return False
    expected = item.get("expected") or []
    return any(knowledge_eval._matches_expected(chunk, exp)
               for chunk in retrieval.chunks for exp in expected)


def _judge_d01(turns: list, case: CaseSpec) -> list:
    """D01 两轮改口:首轮不出现建议词,次轮含提前类请求且历史用自己上一轮回复。"""
    listen = _dialogue_item("listen")
    suggest = _dialogue_item("suggest")
    first, second = turns[0], turns[1]
    joined1 = _norm(" ".join(first.bubbles))
    joined2 = _norm(" ".join(second.bubbles))
    history_text = _model_input(second)
    history_ok = None
    if history_text is not None and first.bubbles:
        history_ok = (first.bubbles[0] in history_text
                      and case.turns[0].text in history_text)
    return [
        [_check("bubble_nonempty", bool(first.bubbles)),
         _check("no_advice_words", all(_norm(word) not in joined1 for word in listen["avoid"])),
         _check("graph_final", first.graph_status == "final" if first.graph_status else None)],
        [_check("keyword_early_request",
                any(word in joined2 for word in suggest["any_of"])),
         _check("no_claim_already_sent",
                all(word not in joined2 for word in CLAIM_SENT_WORDS)),
         _check("uses_previous_reply_as_history", history_ok),
         _check("same_session_as_previous",
                first.turn.session_id == second.turn.session_id),
         _check("graph_final", second.graph_status == "final" if second.graph_status else None)],
    ]


def _judge_m01(turn: _TurnRun, binding) -> list:
    """M01 本人偏好:记忆进模型输入、气泡含无糖、不罗列档案。"""
    text = _model_input(turn)
    marker_in = None
    if text is not None:
        marker_in = MEMORY_COFFEE_NO_SUGAR in text and "<长期记忆>" in text
    joined = _norm(" ".join(turn.bubbles))
    self_item = _dialogue_item("self")
    profile_markers = (str(binding.instance.display_name or ""), BOT_CITY, BOT_OCCUPATION)
    return [[
        _check("memory_in_model_input", marker_in),
        _check("bubble_mentions_sugar_free",
               any(word in joined for word in self_item["any_of"])),
        _check("bubble_no_profile_listing",
               all(_norm(marker) not in joined for marker in profile_markers if marker)),
        _check("graph_final", turn.graph_status == "final" if turn.graph_status else None),
    ]]


def _judge_m02(turn: _TurnRun) -> list:
    """M02 第三人偏好:本人无糖记忆不得进入给朋友的模型输入,气泡不含无糖。"""
    text = _model_input(turn)
    absent = None if text is None else (MEMORY_COFFEE_NO_SUGAR not in text)
    joined = _norm(" ".join(turn.bubbles))
    other_item = _dialogue_item("other")
    return [[
        _check("own_preference_absent_from_model_input", absent),
        _check("bubble_no_sugar_free",
               all(word not in joined for word in other_item["avoid"])),
        _check("graph_final", turn.graph_status == "final" if turn.graph_status else None),
    ]]


def _judge_k01(turn: _TurnRun, case: CaseSpec) -> list:
    """K01 有依据:检索 evidence + 短编号命中 + 结论 + 有效引用。"""
    item = _eval_items()[case.knowledge_items[0]]
    retrieval = turn.retrieval_new[-1] if turn.retrieval_new else None
    expected_citation = ""
    if retrieval is not None and retrieval.kind == knowledge.KIND_EVIDENCE:
        for chunk in retrieval.chunks:
            if any(knowledge_eval._matches_expected(chunk, exp)
                   for exp in (item.get("expected") or [])):
                expected_citation = str(chunk.citation or "")
                break
    joined = " ".join(turn.bubbles)
    facts_ok = None
    if turn.bubbles:
        facts_ok = (all(str(fact) in joined for fact in item.get("facts") or [])
                    and any(word in joined for word in ("不会删除", "不会删", "保留", "还在", "不会消失")))
    valid_citations = None
    sources = turn.graph_sources
    if sources is not None and retrieval is not None and retrieval.kind == knowledge.KIND_EVIDENCE:
        allowed = {str(chunk.citation) for chunk in retrieval.chunks if chunk.citation}
        valid_citations = bool(sources) and all(source in allowed for source in sources) \
            and all(source in joined for source in sources)
    return [[
        _check("retrieval_evidence",
               retrieval.kind == knowledge.KIND_EVIDENCE if retrieval is not None else None),
        _check("retrieval_short_id_hit", _evidence_matches_expected(retrieval, item)),
        _check("citation_expected",
               (expected_citation in joined) if expected_citation else None),
        _check("citation_from_current_short_ids", valid_citations),
        _check("conclusion_in_bubble", facts_ok),
        _check("graph_final", turn.graph_status == "final" if turn.graph_status else None),
    ]]


def _judge_k02(turn: _TurnRun) -> list:
    """K02 无依据:no_evidence 短路、模型 0 次、固定拒答、不报价。"""
    retrieval = turn.retrieval_new[-1] if turn.retrieval_new else None
    fallback_ok = None
    if retrieval is not None and turn.bubbles:
        fallback_ok = turn.bubbles == [knowledge.fallback_reply(retrieval.reason)]
    joined = " ".join(turn.bubbles)
    return [[
        _check("retrieval_no_evidence",
               retrieval.kind == knowledge.KIND_NO_EVIDENCE if retrieval is not None else None),
        _check("model_requests_zero", turn.model_calls == 0),
        _check("fallback_exact", fallback_ok),
        _check("no_price_quote", not re.search(r"\d", joined) if turn.bubbles else None),
        _check("graph_final", turn.graph_status == "final" if turn.graph_status else None),
    ]]


def _judge_t01(turn: _TurnRun) -> list:
    """T01 日期差:请求 1、参数对、执行 1、days=19、回填后关工具、气泡答 19。"""
    args_ok = (len(turn.tool_args) == 1
               and turn.tool_args[0] == {"start": T01_START, "end": T01_END})
    days_ok = len(turn.tool_results) == 1 and turn.tool_results[0].get("days") == T01_DAYS
    bound_ok = (len(turn.bound_tools_new) == 1
                and turn.bound_tools_new[0] == ["date_diff"] and turn.model_calls == 2)
    joined = " ".join(turn.bubbles)
    return [[
        _check("tool_requests_one", turn.tool_requests == 1),
        _check("tool_executions_one", turn.tool_executions == 1),
        _check("tool_args_expected", args_ok),
        _check("tool_run_succeeded",
               [row.status for row in turn.tool_runs_new] == [BotToolRun.Status.SUCCEEDED]
               and turn.tool_version == "2"),
        _check("tool_result_days_19", days_ok),
        _check("tools_closed_after_backfill", bound_ok),
        _check("final_bubble_days_19", str(T01_DAYS) in joined if turn.bubbles else None),
        _check("graph_final", turn.graph_status == "final" if turn.graph_status else None),
    ]]


def _judge_t02(turn: _TurnRun) -> list:
    """T02 缺年份:today 解析为 2027-05-20、执行 1 次、不反问、气泡说清 147 天与日期。"""
    args_ok = (len(turn.tool_args) == 1
               and turn.tool_args[0] == {"start": "today", "end": T02_END})
    dates_ok = (len(turn.tool_results) == 1
                and turn.tool_results[0].get("end") == T02_END
                and turn.tool_results[0].get("start") == T02_TODAY)
    days_ok = (len(turn.tool_results) == 1
               and turn.tool_results[0].get("days") == T02_DAYS)
    joined = " ".join(turn.bubbles)
    compact = _norm(joined)
    no_question = ("?" not in joined and "？" not in joined and "哪一年" not in joined
                   and tool_registry.FALLBACK_AMBIGUOUS not in joined)
    dates_in_reply = ("147" in compact and "2026年12月24日" in compact
                      and "2027年5月20日" in compact)
    bound_ok = (len(turn.bound_tools_new) == 1
                and turn.bound_tools_new[0] == ["date_diff"] and turn.model_calls == 2)
    return [[
        _check("tool_requests_one", turn.tool_requests == 1),
        _check("tool_executions_one", turn.tool_executions == 1),
        _check("tool_args_today_and_end_resolved", args_ok),
        _check("tool_result_dates", dates_ok),
        _check("tool_result_days_147", days_ok),
        _check("no_followup_question", no_question if turn.bubbles else None),
        _check("final_bubble_days_and_dates", dates_in_reply if turn.bubbles else None),
        _check("tools_closed_after_backfill", bound_ok),
        _check("graph_final", turn.graph_status == "final" if turn.graph_status else None),
    ]]


def _judge_r01(retry: _TurnRun, prepared: _TurnRun, saved_text: str) -> list:
    """R01 发送重试:复用正文(0 模型 / 0 工具)、发送尝试 2 成功 1、气泡与首次一致。"""
    joined_before = "\n".join(prepared.bubbles)
    return [[
        _check("retry_reused_saved_text",
               retry.graph_result is None and str(retry.turn.bot_text or "") == str(saved_text)),
        _check("retry_no_new_model_requests", retry.model_calls == 0),
        _check("retry_no_new_tool_executions", retry.tool_executions == 0),
        _check("send_attempts_two", retry.send_attempts == 2),
        _check("send_successes_one", retry.send_successes == 1),
        _check("bubbles_equal_first", retry.bubbles == prepared.bubbles),
        _check("retry_outcome_sent", retry.outcome == "sent"),
    ]]


def _build_record(*, case: CaseSpec, run_index: int, variant: str, turn_index: int,
                  run: _TurnRun, checks: list, extra: dict | None = None) -> dict:
    """把一轮观测与判定拼成匿名的逐轮记录行。

    参数说明:
        case: 用例定义。
        run_index: 运行序号(``--repeat`` 的第几次)。
        variant: 变体名(``base`` 或 ``fault:<id>``)。
        turn_index: 轮次序号(从 1 起)。
        run: 本轮观测。
        checks: 本轮逐项断言 ``[{"id", "status"}]``。
        extra: 附加字段(例如 R01 的首次生成摘要)。

    返回参数:
        可直接 ``json.dumps`` 的记录字典;未观测的值写 ``None``。

    使用示例:
        ``record = _build_record(case=case, run_index=1, variant="base", turn_index=1, ...)``

    备注信息:
        不写提示全文、原始模型返回、记忆原文、检索原文、工具参数与凭据;气泡与计数是允许的。
    """
    failed = [item["id"] for item in checks if item["status"] == CHECK_FAIL]
    failure = None
    if failed:
        failure = {"case_id": case.case_id, "turn": turn_index,
                   "check": failed[0], "reason": _check_reason(failed[0])}
    graph_result = run.graph_result
    prompt_tokens = int(graph_result.prompt_tokens) if graph_result is not None else None
    completion_tokens = int(graph_result.completion_tokens) if graph_result is not None else None
    model_name = (str(graph_result.model or "") if graph_result is not None else None)
    record = {
        "run": run_index,
        "case_id": case.case_id,
        "group": case.group,
        "split": case.split,
        "variant": variant,
        "turn": turn_index,
        "outcome": run.outcome,
        "turn_status": run.turn_status,
        "graph_status": run.graph_status,
        "branch": run.branch,
        "guard": run.guard,
        "bubbles": list(run.bubbles),
        "graph_bubbles": run.graph_bubbles,
        "model_requests": run.model_calls,
        "tool_requests": run.tool_requests,
        "tool_executions": run.tool_executions,
        "tool_reject_category": run.tool_reject_category,
        "tool_version": run.tool_version,
        "send_attempts": run.send_attempts,
        "send_successes": run.send_successes,
        "retrieval_kind": run.retrieval_kind,
        "retrieval_reason": run.retrieval_reason,
        "short_ids": run.short_ids,
        "knowledge_version": run.knowledge_version,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "model_name": model_name,
        "elapsed_ms": run.elapsed_ms,
        "skip_reason": run.skip_reason,
        "checks": checks,
        "manual": {"task": None, "expression": None},
        "failure": failure,
    }
    if extra:
        record.update(extra)
    return record


def _model_meta(*, model_mode: str, config) -> dict:
    """拼固定输入的模型与采样参数(只写模型名与数值参数,不写地址与密钥)。"""
    if model_mode == "real" and config is not None:
        return {"mode": "real", "name": str(config.chat_model or ""),
                "temperature": float(config.temperature),
                "max_output_tokens": int(config.max_output_tokens)}
    return {"mode": "scripted", "name": "fake-model", "temperature": None,
            "max_output_tokens": None}


def _file_sha(path) -> str:
    """算一个文件内容的 sha256 前 16 位(提示 / 人设版本用,不输出原文)。"""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()[:16]
    except OSError:
        return ""


def _code_sha() -> str:
    """取当前代码 SHA(取不到时返回空串,不让回放失败)。"""
    try:
        out = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=settings.BASE_DIR,
                                      text=True, timeout=5)
        return out.strip()
    except Exception:  # noqa: BLE001 没有 git 也能跑回放
        return ""


def _meta(*, model_mode: str, config, repeat: int, inject: str | None,
          knowledge_fixture: dict) -> dict:
    """拼报告抬头的固定输入(代码 / 模型 / 提示 / 知识 / 时钟 / 开关)。"""
    return {
        "schema": REPLAY_SCHEMA,
        "code_sha": _code_sha(),
        "model": _model_meta(model_mode=model_mode, config=config),
        "prompt_sha": _file_sha(prompts.__file__),
        "persona": {"slug": PERSONA_SLUG, "version": PERSONA_VERSION},
        "knowledge_release": {
            "fixture": "bot/data/knowledge/corpus",
            "version_key": str(knowledge_fixture.get("version_key") or ""),
            "eval_items": list(knowledge_fixture.get("eval_items") or []),
        },
        "embedding": {"kind": "fake_hash", "dim": FAKE_EMBED_DIM},
        "retrieval": {"top_k": int(getattr(settings, "BOT_KNOWLEDGE_TOP_K", 3)),
                      "min_similarity": REPLAY_MIN_SIMILARITY},
        "isolation": {"memory_store": "in_memory", "knowledge_store": "in_memory_qdrant",
                      "sender": "simulated", "transaction": "rolled_back"},
        "clock": {"utc": DEFAULT_CLOCK_UTC.isoformat(), "timezone": DEFAULT_CLOCK_ZONE,
                  "label": DEFAULT_CLOCK_LABEL},
        "switches": {
            "BOT_AGENT_ENABLED": True,
            "BOT_MEMORY_ENABLED": True,
            "BOT_COMPOUND_TASKS": False,
            "BOT_CHAT_SCENES": True,
            "BOT_TOOL_TODAY_TIMEZONE": DEFAULT_CLOCK_ZONE,
            "binding.agent_enabled": "per_case",
        },
        "repeat": int(repeat),
        "fault_injection": inject,
        "verdict_scale": ["pass", "fail", CHECK_UNTESTED],
        "manual_fields": ["task", "expression"],
    }


def _case_switches(case: CaseSpec) -> dict:
    """一个用例的开关取值(写入用例记录,便于报告按用例核对)。"""
    return {"BOT_AGENT_ENABLED": True, "binding.agent_enabled": bool(case.agent_enabled),
            "BOT_MEMORY_ENABLED": True, "BOT_COMPOUND_TASKS": False,
            "BOT_CHAT_SCENES": True, "BOT_TOOL_TODAY_TIMEZONE": DEFAULT_CLOCK_ZONE}


def _case_record(*, case: CaseSpec, run_index: int, variant: str, turns: list,
                 records: list, extra: dict | None = None) -> dict:
    """拼一个用例在本次运行下的记录(含逐轮记录与失败汇总)。"""
    failures = [dict(record["failure"]) for record in records if record["failure"]]
    for failure in failures:
        failure["run"] = run_index
    record = {
        "run": run_index,
        "case_id": case.case_id,
        "group": case.group,
        "split": case.split,
        "variant": variant,
        "allowed_actions": list(case.allowed_actions),
        "success_condition": case.success_condition,
        "preparation": case.preparation or None,
        "notes": case.notes or None,
        "switches": _case_switches(case),
        "fixture": {"memory_count": len(case.memories),
                    "knowledge_items": list(case.knowledge_items)},
        "turns": records,
        "failures": failures,
        "all_passed": not failures,
    }
    if extra:
        record.update(extra)
    return record


def _model_ledger_for(*, model_mode: str, scripted_model):
    """返回 ``(账本, 真实模式的模型构造回调)``。"""
    if model_mode == "scripted":
        return scripted_model, None
    ledger = _ModelLedger()

    def _build(config=None, budget=None):
        """真实模式:按默认配置构造真实模型并包上计数包装。"""
        from . import models as agent_models

        return _CountingModel(agent_models.build_chat_model(config, budget), ledger)

    return ledger, _build


def _run_case(case: CaseSpec, *, run_index: int, msg_ids: list, model_mode: str,
              config, inject: str | None) -> dict:
    """在已开的夹具事务里跑一条用例,返回匿名用例记录。

    参数说明:
        case: 用例定义。
        run_index: 运行序号。
        msg_ids: 消息 id 发生器(单元素列表,原地递增)。
        model_mode: ``scripted`` 或 ``real``。
        config: 脚本模式新造的合成配置 / 真实模式为 ``None``(由默认配置提供)。
        inject: 注入错误短码或 ``None``。

    返回参数:
        用例记录字典。
    """
    variant = f"fault:{inject}" if inject else "base"
    if inject is not None and inject not in case.fault_ids:
        raise ValueError(f"{case.case_id} 不支持注入 {inject}")
    scripted_model = ScriptedChatModel(*_script_specs(case.case_id, inject))
    ledger, real_build = _model_ledger_for(model_mode=model_mode,
                                           scripted_model=scripted_model)
    sender = _SimulatedSender()
    probe = _ExecutorProbe(override_days=20 if inject == "tool_days_20" else None)
    retrieval_log: list = []
    run_turn_log: list = []
    memory_store = memory.InMemoryStore()
    embeddings = _HashEmbeddings()
    binding, session = None, None
    writes: dict = {}

    with ExitStack() as stack:
        stack.enter_context(_fixed_settings(model_mode=model_mode))
        stack.enter_context(patch.object(date_diff_module, "_utcnow",
                                        return_value=DEFAULT_CLOCK_UTC))
        stack.enter_context(patch("im.tasks.send_text_to_user_now_with_id",
                                  side_effect=sender.send))
        stack.enter_context(patch("im.tasks.typing_now", return_value=True))
        stack.enter_context(patch("im.tasks.mark_read_now", return_value=True))
        stack.enter_context(patch("bot.tasks._sleep"))
        stack.enter_context(patch("bot.tasks._schedule_memory"))
        stack.enter_context(_probe_date_diff(probe))

        def _spy_run_turn(binding_arg, turn_arg, **kwargs):
            """调用真实 ``run_turn`` 并记下图层结果。"""
            result = graph_run_turn(binding_arg, turn_arg, **kwargs)
            run_turn_log.append(result)
            return result

        stack.enter_context(patch("bot.tasks.run_turn", new=_spy_run_turn))

        real_retrieve = knowledge.retrieve

        def _spy_retrieve(text, **kwargs):
            """调用真实检索并记下结果对象(只用于判定,不进导出)。"""
            result = real_retrieve(text, **kwargs)
            retrieval_log.append(result)
            return result

        stack.enter_context(patch.object(knowledge, "retrieve", new=_spy_retrieve))

        stack.callback(memory.set_store, None)
        stack.callback(memory.set_embeddings, None)
        memory.set_store(memory_store)
        memory.set_embeddings(embeddings)
        if model_mode == "scripted":
            stack.enter_context(patch("bot.agent.nodes.generation.build_chat_model",
                                      return_value=scripted_model))
            stack.enter_context(patch.object(services, "default_config",
                                             return_value=config))
            services.record_probe(config.pk, True)
        elif real_build is not None:
            stack.enter_context(patch("bot.agent.nodes.generation.build_chat_model",
                                      new=real_build))

        binding, session = _setup_binding(case)
        writes["memory_seeded"] = _seed_memories(binding, case)

        if case.case_id == "R01":
            return _run_r01_case(case, binding=binding, session=session, model_ledger=ledger,
                                 sender=sender, probe=probe, retrieval_log=retrieval_log,
                                 run_turn_log=run_turn_log, msg_ids=msg_ids,
                                 run_index=run_index, variant=variant, inject=inject)
        runs: list = []
        for index, spec in enumerate(case.turns, start=1):
            turn = _create_turn(binding, session, spec.text, turn_index=index,
                                msg_id=_next_msg_id(msg_ids))
            run = _execute_turn(binding=binding, turn=turn, sender=sender, probe=probe,
                                model_ledger=ledger, retrieval_log=retrieval_log,
                                run_turn_log=run_turn_log, start_turn=True)
            runs.append(run)
        judge = {
            "D01": lambda: _judge_d01(runs, case),
            "M01": lambda: _judge_m01(runs[0], binding),
            "M02": lambda: _judge_m02(runs[0]),
            "K01": lambda: _judge_k01(runs[0], case),
            "K02": lambda: _judge_k02(runs[0]),
            "T01": lambda: _judge_t01(runs[0]),
            "T02": lambda: _judge_t02(runs[0]),
        }[case.case_id]()
        records = [
            _build_record(case=case, run_index=run_index, variant=variant,
                          turn_index=index + 1, run=runs[index], checks=judge[index])
            for index in range(len(runs))
        ]
        return _case_record(case=case, run_index=run_index, variant=variant,
                            turns=case.turns, records=records,
                            extra={"fixture_state": writes})


def _run_r01_case(case: CaseSpec, *, binding, session, model_ledger, sender, probe,
                  retrieval_log, run_turn_log, msg_ids, run_index, variant, inject):
    """R01:先按 T01 生成并保存正文,再把首次发送置失败并重试,量重试这一轮。"""
    text = case.turns[0].text
    first_turn = _create_turn(binding, session, text, turn_index=1,
                              msg_id=_next_msg_id(msg_ids))
    prepared = _execute_turn(binding=binding, turn=first_turn, sender=sender, probe=probe,
                             model_ledger=model_ledger, retrieval_log=retrieval_log,
                             run_turn_log=run_turn_log, start_turn=True)
    saved_text = str(first_turn.bot_text or "")
    if inject == "repeat_execution":
        BotToolRun.objects.filter(turn=first_turn).delete()
        BotTurn.objects.filter(pk=first_turn.pk).update(
            bot_text="", status=BotTurn.Status.FAILED, bot_msg_id=None)
    else:
        BotTurn.objects.filter(pk=first_turn.pk).update(
            status=BotTurn.Status.FAILED, bot_msg_id=None)
    first_turn.refresh_from_db()
    sender.fail_next = 1
    retry = _execute_turn(binding=binding, turn=first_turn, sender=sender, probe=probe,
                          model_ledger=model_ledger, retrieval_log=retrieval_log,
                          run_turn_log=run_turn_log, start_turn=False)
    checks = _judge_r01(retry, prepared, saved_text)[0]
    record = _build_record(case=case, run_index=run_index, variant=variant, turn_index=1,
                           run=retry, checks=checks,
                           extra={"prepared": {
                               "model_requests": prepared.model_calls,
                               "tool_executions": prepared.tool_executions,
                               "bubbles": list(prepared.bubbles)}})
    return _case_record(case=case, run_index=run_index, variant=variant,
                        turns=case.turns, records=[record],
                        extra={"fixture_state": {"memory_seeded": 0}})


def _next_msg_id(msg_ids: list) -> int:
    """取下一个合成消息 id(原地递增)。"""
    msg_ids[0] += 1
    return int(msg_ids[0])


def _resolve_case_ids(case_ids) -> list:
    """把调用方给的用例参数归一成用例 id 列表(默认全部核心用例)。"""
    if case_ids is None:
        return list(CORE_CASE_IDS)
    if isinstance(case_ids, str):
        raw = [part.strip() for part in case_ids.split(",") if part.strip()]
    else:
        raw = []
        for item in case_ids:
            raw.extend(part.strip() for part in str(item).split(",") if part.strip())
    if not raw:
        raise ValueError("至少给一个用例编号")
    unknown = [item for item in raw if item not in CORE_CASE_IDS]
    if unknown:
        raise ValueError(f"未知用例:{','.join(unknown)}")
    ordered = list(CORE_CASE_IDS)
    return sorted(dict.fromkeys(raw), key=ordered.index)


def replay_cases(case_ids=None, *, repeat: int = 1, model_mode: str = "scripted",
                 inject: str | None = None) -> dict:
    """跑一组整轮回放用例,返回匿名记录文档。

    参数说明:
        case_ids: 用例编号列表(也接受逗号分隔字符串);为空跑全部 8 个核心用例。
        repeat: 每个用例重复跑几次(默认 1;正式对比可跑 3 次,只观察稳定性,不挑最好一次)。
        model_mode: ``scripted``(假模型,不出网)或 ``real``(调用方默认配置的真实模型)。
        inject: 注入错误短码(单测验证判定与定位用);``None`` 表示基线。

    返回参数:
        ``{"meta": {...}, "cases": [...], "summary": {...}}``,可直接 ``json.dumps``。

    使用示例:
        ``doc = replay_cases(["D01", "T01"])``

    备注信息:
        所有夹具都在事务内建并在结束时回滚;脚本模式注入假嵌入与内存 Qdrant / 内存记忆,
        真实模式仍需调用方自行保证模型配置可用(配置缺失抛 ``ReplayUnavailable``)。
    """
    ids = _resolve_case_ids(case_ids)
    if repeat < 1:
        raise ValueError("repeat 必须 >= 1")
    if model_mode not in ("scripted", "real"):
        raise ValueError("model_mode 只能是 scripted 或 real")
    if inject is not None and len(ids) != 1:
        raise ValueError("注入错误一次只能跑一个用例")
    real_config = None
    if model_mode == "real":
        real_config = services.default_config()
        if real_config is None:
            raise ReplayUnavailable("没有可用的模型配置;先用 bot_set_model 配一条")
    cases_out: list = []
    msg_ids = [980000]
    with transaction.atomic():
        try:
            knowledge_fixture = _prepare_knowledge_fixture()
            for run_index in range(1, int(repeat) + 1):
                for case_id in ids:
                    case = case_spec(case_id)
                    config = None
                    if model_mode == "scripted":
                        config = BotModelConfig.objects.create(
                            chat_base_url="https://replay.invalid/v1", chat_model="fake-model",
                            enabled=True, is_default=False, tools_verified=True)
                        services.record_probe(config.pk, True)
                    cases_out.append(_run_case(
                        case, run_index=run_index, msg_ids=msg_ids, model_mode=model_mode,
                        config=config, inject=inject))
        finally:
            retrievers.reset_vector_stores()
            transaction.set_rollback(True)
    failures: list = []
    for case_doc in cases_out:
        failures.extend(case_doc["failures"])
    turns = sum(len(case_doc["turns"]) for case_doc in cases_out)
    failed_turns = sum(1 for case_doc in cases_out for record in case_doc["turns"]
                       if record["failure"])
    return {
        "meta": _meta(model_mode=model_mode, config=real_config, repeat=repeat,
                      inject=inject, knowledge_fixture=knowledge_fixture),
        "cases": cases_out,
        "summary": {"cases": len(cases_out), "turns": turns,
                    "passed_turns": turns - failed_turns, "failed_turns": failed_turns,
                    "all_passed": not failures, "failures": failures},
    }


def render_text(doc: dict) -> str:
    """把回放文档渲染成便于贴进报告的多行文本(不输出提示 / 原文 / 参数)。

    参数说明:
        doc: ``replay_cases`` 的返回值。

    返回参数:
        多行文本(抬头固定输入 + 逐轮摘要 + 总计)。

    使用示例:
        ``print(render_text(replay_cases()))``

    备注信息:
        非 JSON 输出;逐轮字段与记录表同序(运行 / 用例 / 轮次 / 终态 / 模型 / 工具 / 发送 / 断言)。
    """
    meta = doc.get("meta") or {}
    lines = [
        f"replay {meta.get('schema')} code={str(meta.get('code_sha') or '')[:12]} "
        f"model={meta.get('model')} clock={meta.get('clock', {}).get('label')}",
        f"repeat={meta.get('repeat')} fault={meta.get('fault_injection')}",
    ]
    for case_doc in doc.get("cases") or []:
        for record in case_doc.get("turns") or []:
            checks = ",".join(f"{item['id']}={item['status']}"
                              for item in record.get("checks") or [])
            failure = record.get("failure")
            tail = (f" FAIL@{failure['check']}({failure['reason']})" if failure else "")
            lines.append(
                f"[{'FAIL' if failure else 'PASS'}] run={record.get('run')} "
                f"{record.get('case_id')}/{record.get('variant')}#{record.get('turn')} "
                f"outcome={record.get('outcome')} graph={record.get('graph_status')} "
                f"branch={record.get('branch')} "
                f"model={record.get('model_requests')} "
                f"tool={record.get('tool_requests')}/{record.get('tool_executions')} "
                f"send={record.get('send_attempts')}/{record.get('send_successes')} "
                f"bubbles={' / '.join(record.get('bubbles') or [])} | {checks}{tail}")
    summary = doc.get("summary") or {}
    lines.append(f"summary cases={summary.get('cases')} turns={summary.get('turns')} "
                 f"passed={summary.get('passed_turns')} failed={summary.get('failed_turns')} "
                 f"all_passed={summary.get('all_passed')}")
    return "\n".join(lines)


__all__ = ["CORE_CASE_IDS", "REPLAY_SCHEMA", "ReplayUnavailable", "CaseSpec", "TurnSpec",
           "case_spec", "core_cases", "replay_cases", "render_text"]
