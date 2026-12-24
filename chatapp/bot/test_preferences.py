"""本人偏好读写的中文边界回归。纯规则测试不依赖模型或数据库。"""

from unittest import TestCase

from . import preferences


class PreferenceOwnershipTests(TestCase):
    """分别验证谁是本轮受益人、谁是原话里的偏好主体。"""

    scope = {"target": "self", "topic": "咖啡", "setting": "unknown", "goal": "unknown"}

    def _valid(self, text, evidence=None, **overrides):
        """模拟模型把候选一律标成 self，服务端须独立检查。"""
        row = {"scope": self.scope, "evidence": evidence or text, **overrides}
        return preferences.validated_scope(row, text, "她喜欢咖啡")

    def test_recipient_is_not_necessarily_the_speaker(self):
        payload = {"scope": self.scope, "kind": "preference", "content": "她喜欢咖啡"}
        for query, expected in (
                ("喝什么好", True), ("上班时喝点什么", True), ("明天看电影吗", False),
                ("今天我想试试咖啡", False), ("我和朋友分别喝什么", False),
                ("给我推荐咖啡", True), ("帮我选咖啡", True), ("给我自己点一杯咖啡", True),
                ("给我也挑一款咖啡", True), ("给小王一杯咖啡", False),
                ("我想买咖啡给小王", False), ("推荐给小刘的咖啡", False),
                ("买给Alex的咖啡", False), ("她的咖啡怎么点", False),
                ("朋友给我买咖啡，按我的口味选", True), ("为自己挑一款咖啡", True),
                ("给朋友选咖啡", False), ("给室友带咖啡", False), ("给妹妹选咖啡", False),
                ("给小王买咖啡", False), ("给女朋友买咖啡", False), ("给我的姐姐点咖啡", False),
                ("替小林挑一杯咖啡", False), ("帮 Alex 选咖啡", False), ("给我妹买咖啡", False),
                ("我想买咖啡送给小陈", False), ("小周喜欢喝什么咖啡", False),
                ("给我和同事各点杯咖啡", False), ("给她推荐一杯咖啡", False)):
            with self.subTest(query=query):
                self.assertEqual(preferences.applicable(payload, query), expected)

    def test_only_the_users_own_assertion_is_evidence(self):
        for text in ("我妹妹喜欢咖啡", "我的女朋友喜欢咖啡", "我同桌喜欢咖啡", "我家小王喜欢咖啡",
                     "我朋友喜欢咖啡", "我喜欢咖啡吗", "我喜欢咖啡？", "我是不是喜欢咖啡",
                     "你还记得我喜欢咖啡吗", "我喜欢咖啡对不对", "如果我喜欢咖啡",
                     "我爱人喜欢咖啡", "他觉得我喜欢咖啡", "她问我：我喜欢咖啡",
                     "今天我喜欢咖啡", "我觉得她喜欢咖啡", "我说的是小王喜欢咖啡"):
            with self.subTest(text=text):
                self.assertIsNone(self._valid(text))

    def test_truncated_evidence_does_not_change_the_speaker(self):
        for text in ("妹妹问我喜欢咖啡吗", "小王说我喜欢咖啡", "小王说：我喜欢咖啡",
                     "小王说，我喜欢咖啡", "“我喜欢咖啡”是妹妹说的", "我喜欢咖啡吗",
                     "你觉得我喜欢咖啡？", "假如我喜欢咖啡", "今天我喜欢咖啡"):
            with self.subTest(text=text):
                self.assertIsNone(self._valid(text, "我喜欢咖啡"))

    def test_unrelated_clause_does_not_cancel_personal_preference(self):
        for text, evidence in (("我喜欢咖啡", None), ("我一直喜欢咖啡，今天加班", None),
                               ("我自己喜欢咖啡", None), ("我本人喜欢咖啡", None),
                               ("妹妹喜欢茶，我喜欢咖啡", "我喜欢咖啡"),
                               ("我喜欢咖啡，朋友喜欢茶", "我喜欢咖啡"),
                               ("我喜欢咖啡。今天加班吗？", "我喜欢咖啡")):
            with self.subTest(text=text):
                self.assertEqual(self._valid(text, evidence), self.scope)

    def test_invalid_metadata_and_scope_are_refused(self):
        for change in ({"target": "other"}, {"topic": "喜欢"}, {"topic": "绿茶"},
                       {"setting": []}, {"goal": "recommend"}):
            with self.subTest(change=change):
                self.assertIsNone(self._valid("我喜欢咖啡", scope={**self.scope, **change}))
        self.assertIsNone(self._valid("我喜欢咖啡", operation="correct"))
        self.assertIsNone(self._valid("我喜欢咖啡", operation="delete"))
        self.assertIsNone(self._valid("我喜欢咖啡", scope=None))

    def test_another_person_cannot_supply_the_topic_or_correction(self):
        self.assertIsNone(self._valid("我喜欢茶，小王喜欢咖啡"))
        self.assertIsNone(self._valid("我喜欢咖啡，妹妹现在不喝了", operation="correct"))
        self.assertIsNone(self._valid("我喜欢咖啡，妹妹喜欢茶", scope={**self.scope, "target": "sister"}))
        self.assertFalse(preferences.conflicts({"kind": "preference", "content": "她妹妹喜欢咖啡"}, self.scope))

    def test_legacy_background_is_filtered_without_erasing_unrelated_context(self):
        rows = ["她喜欢咖啡", "她偏爱黑咖啡", "习惯少糖", "昨天聊了面试"]
        self.assertEqual(preferences.filter_background("替小林买咖啡", rows, ()), ["昨天聊了面试"])
        self.assertEqual(preferences.filter_background("自己喝什么", rows, ()), rows)
        self.assertFalse(preferences.applicable(
            {"kind": "preference", "content": "她妹妹喜欢咖啡"}, "我喝什么好"))
