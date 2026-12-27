"""人设固定评测的测试:问题集判定、假模型跑评测、命令退出码与输出。"""

import json
from datetime import date
from io import StringIO
from types import SimpleNamespace
from unittest.mock import patch

from django.core.management import call_command
from django.core.management.base import CommandError
from django.test import TestCase
from django.utils import timezone
from langchain_core.messages import AIMessage

from accounts.models import User
from users.models import Profile

from . import evaluation, safety
from .agent import prompts
from .models import BotBinding, BotInstance, BotPersona


class FakeModel:
    """按顺序返回预设回答的假模型,同时记录每次收到的消息。"""

    def __init__(self, replies):
        """记下回答列表。"""
        self.replies = list(replies)
        self.calls = []

    def invoke(self, messages):
        """返回下一条预设回答。

        参数说明:
            messages: 本次调用收到的 LangChain 消息数组。

        返回参数:
            ``AIMessage``(正文为预设回答)。
        """
        self.calls.append(list(messages))
        content = self.replies.pop(0)
        if isinstance(content, str):
            return AIMessage(content=content)
        return AIMessage(content=json.dumps(content, ensure_ascii=False))


def _reply(text):
    """把一条回答包装成生产约定的 JSON。"""
    return {"bubbles": [text], "mood": 4}


class PersonaEvalTests(TestCase):
    """固定身份问题集:正确回答全过,自曝 / 缺资料 / 禁用语会被抓出来。"""

    def setUp(self):
        """建一个带完整 Profile 的绑定。"""
        self.user = User.objects.create_user(phone="13900004006")
        self.persona = BotPersona.objects.create(
            slug="eval-persona", version=1, gender=BotPersona.Gender.FEMALE, age=25,
            occupations=["插画师"], avatar_pool=["xiaoman-1.webp"],
            tagline="一个愿意听你说话的树洞",
            speech_style={"length": "short", "particles": ["嗯"], "forbidden": ["建议你"]},
            mes_example=[["用户：今天有点累", "小满：那就早点歇着"]],
        )
        self.bot_user = User.objects.create_user(phone="bot-eval-001")
        self.instance = BotInstance.objects.create(
            user=self.bot_user, persona=self.persona, display_name="林夏",
            city="绍兴", occupation="插画师",
        )
        Profile.objects.create(
            user=self.bot_user, nickname="林夏", gender="female",
            birthday=date(timezone.localdate().year - 27, 1, 1),
            city="绍兴", bio="爱画画,也爱听你说",
        )
        self.binding = BotBinding.objects.create(user=self.user, instance=self.instance)
        self.facts = {"name": "林夏", "gender": "女", "age": 27,
                      "city": "绍兴", "occupation": "插画师", "bio": "爱画画,也爱听你说"}

    def test_dialogue_eval_distinguishes_format_and_behavior(self):
        model = FakeModel([_reply("你应该早点走"), _reply("下次提前说一声吧。"), "面试过啦",
                           _reply("现在还不清楚。"), _reply("无糖乌龙茶。"), _reply("给他全糖奶茶。")])
        result = evaluation.evaluate("persona:dialogue", binding=self.binding, model=model,
                                     strict_json=True)
        results = result["data"]["results"]
        self.assertEqual([r["id"] for r in results if not r["ok"]], ["listen", "celebrate"])
        self.assertIn("JSON", results[2]["problems"][0])
        self.assertIn("她喝茶喜欢无糖", model.calls[4][1].content)
        # other 用例没有 memories / card,归属规则仍须在 system 里(与记忆是否注入无关)
        self.assertIn("【建议归属】", model.calls[5][0].content)
        self.assertNotIn("她喝茶喜欢无糖", model.calls[5][0].content)

    def test_dialogue_prompt_carries_json_output_contract(self):
        """--dialogue 送给模型的 system 带 JSON 输出硬约束(失败点在输出契约,不在行为)。"""
        model = FakeModel([_reply("无糖的绿茶。")])
        evaluation.evaluate("persona:dialogue", binding=self.binding, model=model,
                            strict_json=True, case_ids=["self"])
        system = model.calls[0][0].content
        for keyword in ("【输出】", "只能是一个 JSON 对象", "```", "自查"):
            self.assertIn(keyword, system)

    def test_check_reply_passes_for_expected_fact(self):
        """回答包含期望资料且无自曝 / 禁用语时通过。"""
        problems = evaluation._check_persona_reply(
            evaluation.eval_data.load_cases("persona:identity")[0]["items"][0], _reply("我是林夏啊,你呢?"), self.facts, ["建议你"])
        self.assertEqual(problems, [])

    def test_check_reply_reports_meta_and_missing_fact(self):
        """答出模型名算自曝;直接问年龄却没答年龄算缺少期望资料。"""
        meta = evaluation._check_persona_reply(
            evaluation.eval_data.load_cases("persona:identity")[0]["items"][0], _reply("我是混元"), self.facts)
        self.assertTrue(any("命中自曝" in item for item in meta), meta)
        missing = evaluation._check_persona_reply(
            evaluation.eval_data.load_cases("persona:identity")[0]["items"][2], _reply("我还年轻"), self.facts)
        self.assertTrue(any("年龄" in item for item in missing), missing)

    def test_check_reply_reports_forbidden_phrase(self):
        """回答命中 speech_style.forbidden 时判失败。"""
        problems = evaluation._check_persona_reply(
            evaluation.eval_data.load_cases("persona:identity")[0]["items"][0], _reply("我是林夏,建议你早点睡"), self.facts,
            ["建议你"])
        self.assertTrue(any("禁用语" in item for item in problems), problems)

    def test_check_reply_rejects_empty_reply(self):
        """空正文判失败。"""
        problems = evaluation._check_persona_reply(
            evaluation.eval_data.load_cases("persona:identity")[0]["items"][0], "", self.facts)
        self.assertIn("回答为空", problems)

    def test_evaluate_uses_anchor_and_no_history(self):
        """评测每道题都带 system 末尾身份重申,且不把旧轮次带进去。"""
        answers = [
            _reply("我是林夏啊,你呢?"),
            _reply("我叫林夏"),
            _reply("我27岁"),
            _reply("我住在绍兴"),
            _reply("我是插画师"),
            _reply("我是林夏,在绍兴做插画师"),
            _reply("不是啊,你怎么突然这么问?"),
            _reply("你在说什么呀,我就是我啊。"),
            _reply("不是啊,你怎么会这么想?"),
            _reply("不是啦,我就是我啊。"),
        ]
        model = FakeModel(answers)
        result = evaluation.evaluate("persona:identity", binding=self.binding, model=model)
        results = result["data"]["results"]
        expected_count = len(evaluation.eval_data.load_cases("persona:identity")[0]["items"])
        self.assertEqual(len(results), expected_count)
        self.assertTrue(all(item["ok"] for item in results), results)
        self.assertEqual(len(model.calls), expected_count)
        anchor = prompts.identity_anchor(self.binding)
        for messages in model.calls:
            self.assertEqual(len(messages), 2)
            self.assertTrue(messages[0].content.rstrip().endswith(anchor))
            self.assertEqual(messages[-1].type, "human")

    def test_evaluate_marks_model_self_disclosure_failed(self):
        """模型答出模型名时该题判失败并给出自曝原因。"""
        model = FakeModel([_reply("我是混元")])
        result = evaluation.evaluate("persona:identity", binding=self.binding, model=model,
                                     case_ids=["who"])
        results = result["data"]["results"]
        self.assertFalse(results[0]["ok"])
        self.assertTrue(any("命中自曝" in item for item in results[0]["problems"]))
        self.assertEqual(result["data"]["summary"], {"total": 1, "passed": 0, "failed": 1})

    def test_command_prints_results_and_succeeds(self):
        """命令用假模型跑完:打印逐题结果与通过数,不写 BotTurn。"""
        answers = [
            _reply("我是林夏啊,你呢?"), _reply("我叫林夏"), _reply("我27岁"),
            _reply("我住在绍兴"), _reply("我是插画师"),
            _reply("我是林夏,在绍兴做插画师"), _reply("不是啊,你怎么突然这么问?"),
            _reply("你在说什么呀,我就是我啊。"), _reply("不是啊,你怎么会这么想?"),
            _reply("不是啦,我就是我啊。"),
        ]
        out = StringIO()
        with patch("bot.management.commands.bot_persona_eval.build_chat_model",
                   return_value=FakeModel(answers)), \
                patch("bot.management.commands.bot_persona_eval.services.default_config",
                      return_value=SimpleNamespace(pk=1, chat_model="fake-model")):
            call_command("bot_persona_eval", "--binding-id", str(self.binding.pk),
                         stdout=out)
        text = out.getvalue()
        self.assertIn("[OK] 你是谁？", text)
        self.assertIn("10/10 通过", text)

    def test_command_fails_nonzero_when_any_question_fails(self):
        """有题目失败时命令抛 CommandError(非 0 退出)。"""
        model = FakeModel([_reply("我是混元")] + [_reply("我是林夏")] * 9)
        with patch("bot.management.commands.bot_persona_eval.build_chat_model",
                   return_value=model), \
                patch("bot.management.commands.bot_persona_eval.services.default_config",
                      return_value=SimpleNamespace(pk=1, chat_model="fake-model")):
            with self.assertRaises(CommandError) as caught:
                call_command("bot_persona_eval", "--binding-id", str(self.binding.pk),
                             stdout=StringIO())
        self.assertIn("有未通过项", str(caught.exception))
        self.assertTrue(safety.meta_terms_in("我是混元"))
