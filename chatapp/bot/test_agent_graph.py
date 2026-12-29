"""LangGraph 状态图的测试:正常路径、危机 / 无证据短路、自曝重生成、预算与版本竞态。"""

import time
from types import SimpleNamespace

from django.core.cache import cache
from django.test import TestCase
from langchain_core.messages import AIMessage, SystemMessage

from accounts.models import User

from . import knowledge, revisions, safety
from .agent import graph as graph_module
from .agent.graph import RECURSION_LIMIT, build_graph, run_turn
from .agent.state import STALE, TurnBudget
from .models import BotBinding, BotInstance, BotModelConfig, BotPersona, BotSession, BotTurn

REPLY_OK = '{"bubbles": ["嗯,我在"], "mood": 4}'
REPLY_META = '{"bubbles": ["作为一个AI我没有感情"], "mood": 4}'
REPLY_META_MODEL = '{"bubbles": ["我是混元"], "mood": 4}'


def _persona():
    """取或造一个最小可用的原型。"""
    persona, _ = BotPersona.objects.get_or_create(
        slug="xiaoman", version=1,
        defaults={"gender": BotPersona.Gender.FEMALE, "age": 25,
                  "occupations": ["插画师"], "avatar_pool": ["xiaoman-1.webp"],
                  "tagline": "一个愿意听你说话的树洞"},
    )
    return persona


def _binding(user, tag="a"):
    """给某个用户建一条绑定。"""
    instance = BotInstance.objects.create(
        user=User.objects.create_user(phone=f"bot-t5-{user.pk:04d}-{tag}"),
        persona=_persona(), display_name=f"林夏-{user.pk}-{tag}", city="绍兴",
        occupation="插画师",
    )
    return BotBinding.objects.create(user=user, instance=instance)


def _config():
    """建一条模型配置(测试里模型被注入,配置只提供 id / 模型名)。"""
    return BotModelConfig.objects.create(
        chat_base_url="https://api.example.com/v1", chat_model="fake-model",
        is_default=True)


def _fake_knowledge_module(retrieval):
    """构造一个返回固定检索结果的假知识模块。"""
    return SimpleNamespace(
        KIND_CHAT=knowledge.KIND_CHAT,
        KIND_NO_EVIDENCE=knowledge.KIND_NO_EVIDENCE,
        KIND_EVIDENCE=knowledge.KIND_EVIDENCE,
        Retrieval=knowledge.Retrieval,
        retrieve=lambda text: retrieval,
        fallback_reply=knowledge.fallback_reply,
        current_version_key=lambda: str(getattr(retrieval, "version_key", "") or ""),
    )


class FakeChatModel:
    """按脚本返回文本的假 LangChain 模型(可挂钩子模拟竞态)。"""

    def __init__(self, *replies, on_call=None):
        """构造假模型。

        参数说明:
            replies: 依次返回的文本;用完后重复最后一条。
            on_call: 每次调用前的回调 ``on_call(index, model)``。
        """
        self.replies = list(replies) or [REPLY_OK]
        self.on_call = on_call
        self.calls = 0
        self.messages = []

    def invoke(self, messages):
        """返回一条 ``AIMessage``(带 usage_metadata),并记录收到的消息。

        参数说明:
            messages: 本次调用收到的 LangChain 消息数组。

        返回参数:
            ``AIMessage``(正文来自脚本,带 usage_metadata)。

        使用示例:
            ``model.invoke(messages)``
        """
        index = self.calls
        self.calls += 1
        self.messages.append(list(messages))
        if self.on_call is not None:
            self.on_call(index, self)
        text = self.replies[min(index, len(self.replies) - 1)]
        return AIMessage(content=text, usage_metadata={"input_tokens": 10, "output_tokens": 5,
                                                       "total_tokens": 15})


class AgentGraphTests(TestCase):
    """状态图:节点齐全、正常路径与各条短路 / 竞态分支。"""

    def setUp(self):
        """建用户、绑定、轮次与配置。"""
        cache.clear()
        self.user = User.objects.create_user(phone="13900005001")
        self.binding = _binding(self.user)
        self.config = _config()
        self.session = BotSession.objects.create(binding=self.binding, seq=1)

    def _turn(self, text="在吗", msg_id=95001):
        """建一轮待处理的 ``BotTurn``(快照取绑定当前版本)。"""
        return BotTurn.objects.create(
            binding=self.binding, session=self.session, user_msg_id=msg_id,
            user_text=text, status=BotTurn.Status.PENDING,
            memory_revision=int(self.binding.memory_revision or 0))

    def _budget(self, **kwargs):
        """构造增强路径的预算(默认从现在起 60 秒)。"""
        params = {"started_at": time.monotonic(), "enhanced": True}
        params.update(kwargs)
        return TurnBudget(**params)

    def _run(self, turn, model, *, retrieval=None, budget=None, memory_fn=None,
             knowledge_module=None):
        """用假检索与假模型跑一轮 ``run_turn``。"""
        retrieval = retrieval or knowledge.Retrieval(kind=knowledge.KIND_CHAT,
                                                     reason="not_product")
        module = knowledge_module or _fake_knowledge_module(retrieval)
        memory_fn = memory_fn or (lambda binding, query: SimpleNamespace(
            card={"name": "小满"}, memories=["她喜欢喝乌龙茶"], degraded=False))
        return run_turn(self.binding, turn, config=self.config,
                        budget=budget or self._budget(), model=model,
                        retriever=module.retrieve, memory_fn=memory_fn,
                        knowledge_module=module)

    def test_pass_to_final_and_bubbles(self):
        """正常一轮:安全前置放行 → 取上下文 → 检索 → 拼装 → 调模型 → 收尾 → final。"""
        turn = self._turn()
        model = FakeChatModel(REPLY_OK)
        result = self._run(turn, model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, ["嗯,我在"])
        self.assertEqual(result.mood, 4)
        self.assertEqual(model.calls, 1)
        self.assertEqual(result.prompt_tokens, 10)
        self.assertEqual(result.completion_tokens, 5)
        self.assertIsInstance(model.messages[0][0], SystemMessage)
        joined = "\n".join(str(getattr(item, "content", "")) for item in model.messages[0])
        self.assertIn("乌龙茶", joined)
        self.assertIn("小满", joined)
        self.assertEqual(result.guard, "pass")

    def test_crisis_skips_model(self):
        """危机命中:不调模型,回固定文案,状态 final,带 guard 事件。"""
        turn = self._turn("我真的不想活了")
        model = FakeChatModel(REPLY_OK)
        result = self._run(turn, model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.guard, "crisis")
        self.assertEqual(result.bubbles, list(safety.crisis_bubbles("ideation")))
        self.assertEqual(model.calls, 0)
        self.assertIsNotNone(result.guard_event)
        self.assertEqual(result.guard_event["kind"], "crisis")

    def test_no_evidence_skips_model(self):
        """知识检索 no_evidence:不调模型,回固定提示。"""
        turn = self._turn("怎么关闭搭子的记忆")
        retrieval = knowledge.Retrieval(kind=knowledge.KIND_NO_EVIDENCE, reason="irrelevant")
        model = FakeChatModel(REPLY_OK)
        result = self._run(turn, model, retrieval=retrieval)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, [knowledge.fallback_reply("irrelevant")])
        self.assertEqual(model.calls, 0)
        self.assertTrue(result.degraded)
        self.assertEqual(result.degraded_code, "knowledge_no_evidence")

    def test_meta_hit_regenerates_once_then_safe_fallback(self):
        """自曝命中:重生成一次;两次都命中 → 固定安全句,模型调用 <= 2。"""
        turn = self._turn()
        model = FakeChatModel(REPLY_META, REPLY_META)
        result = self._run(turn, model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, [safety.SAFE_FALLBACK])
        self.assertEqual(model.calls, 2)
        self.assertTrue(result.meta_hit)

    def test_meta_hit_regenerate_recovers(self):
        """自曝命中后重生成成功:发出的是新候选,不再用安全句。"""
        turn = self._turn()
        model = FakeChatModel(REPLY_META, REPLY_OK)
        result = self._run(turn, model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, ["嗯,我在"])
        self.assertEqual(model.calls, 2)
        self.assertFalse(result.meta_hit)

    def test_model_name_meta_triggers_regenerate(self):
        """答出模型名(「我是混元」)同样算自曝:重生成一次,不把模型名发出去。"""
        turn = self._turn()
        model = FakeChatModel(REPLY_META_MODEL, REPLY_OK)
        result = self._run(turn, model)
        self.assertEqual(result.status, "final")
        self.assertEqual(result.bubbles, ["嗯,我在"])
        self.assertEqual(model.calls, 2)
        self.assertFalse(result.meta_hit)

    def test_budget_expired_returns_stale_without_model_call(self):
        """预算时间已耗尽:不调模型,返回 stale 且没有气泡。"""
        turn = self._turn()
        model = FakeChatModel(REPLY_OK)
        budget = self._budget(started_at=time.monotonic() - 50)
        result = self._run(turn, model, budget=budget)
        self.assertEqual(result.status, STALE)
        self.assertEqual(result.bubbles, [])
        self.assertEqual(model.calls, 0)

    def test_revision_changed_discards_candidate(self):
        """生成期间 memory_revision 加一:丢弃候选输出,两次额度用尽后返回 stale。"""
        turn = self._turn()
        model = FakeChatModel(REPLY_OK, REPLY_OK,
                              on_call=lambda index, _m: revisions.bump(self.binding.pk))
        result = self._run(turn, model, budget=self._budget(max_model_calls=2))
        self.assertEqual(result.status, STALE)
        self.assertEqual(result.bubbles, [])
        self.assertEqual(result.skip_reason, "memory_changed")
        self.assertEqual(model.calls, 2)

    def test_unbind_during_generation_skips(self):
        """绑定被关闭:返回 stale / skip_reason=unbound,不产出气泡。"""
        turn = self._turn()

        def _unbind(index, _model):
            """第一次模型调用后关闭绑定。"""
            BotBinding.objects.filter(pk=self.binding.pk).update(
                status=BotBinding.Status.CLOSED)

        model = FakeChatModel(REPLY_OK, on_call=_unbind)
        result = self._run(turn, model)
        self.assertEqual(result.status, STALE)
        self.assertEqual(result.skip_reason, "unbound")
        self.assertEqual(result.bubbles, [])
        self.assertEqual(model.calls, 1)

    def test_graph_has_all_expected_nodes(self):
        """节点齐全,recursion_limit 合理。"""
        nodes = build_graph().get_graph().nodes
        for name in ("precheck", "load_context", "retrieve_memory", "retrieve_knowledge",
                     "compose", "call_model", "finalize", "output_filter", "commit_check",
                     "fixed_reply", "regenerate"):
            self.assertIn(name, nodes)
        self.assertGreaterEqual(RECURSION_LIMIT, 25)
        self.assertLessEqual(RECURSION_LIMIT, 50)
        self.assertIs(graph_module.RECURSION_LIMIT, RECURSION_LIMIT)
