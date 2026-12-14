"""昵称布隆过滤器的单元测试。

用例不需要 MySQL,只用 Redis(测试环境落在 DB 15,见 ``config/settings.py``)。
每个用例自己 ``clear()``,避免相互污染。
"""

from django.test import TestCase

from users import nickname_bloom


class NicknameBloomTests(TestCase):
    """过滤器的最小行为契约。"""

    def setUp(self):
        """每个用例前清空过滤器(含就绪哨兵)。"""
        nickname_bloom.clear()

    def test_added_nickname_is_hit(self):
        """写进去的昵称一定要命中(命中不等于占用,只代表要回查 DB)。"""
        nickname_bloom.add("小明")
        self.assertTrue(nickname_bloom.exists("小明"))

    def test_missing_nickname_is_negative(self):
        """没写过的一定不命中 —— 这是「可用」判定的唯一依据。"""
        nickname_bloom.add("小明")
        self.assertFalse(nickname_bloom.exists("小红"))

    def test_shape_matches_design(self):
        """位数组与哈希个数按 容量 200k / 误判率 1e-4 计算,量级要对得上。"""
        bits, hashes = nickname_bloom.shape()
        self.assertGreater(bits, 3_000_000)
        self.assertLess(bits, 5_000_000)
        self.assertEqual(hashes, 13)

    def test_rebuild_sets_ready_and_covers_all(self):
        """重建后哨兵存在,且全量昵称都能命中。"""
        self.assertFalse(nickname_bloom.is_ready())
        written = nickname_bloom.rebuild(["小明", "小红", "小刚"])
        self.assertEqual(written, 3)
        self.assertTrue(nickname_bloom.is_ready())
        for name in ("小明", "小红", "小刚"):
            self.assertTrue(nickname_bloom.exists(name))

    def test_rebuild_with_no_nickname_keeps_ready(self):
        """空库重建也要置哨兵(否则新环境永远处于降级)。"""
        self.assertEqual(nickname_bloom.rebuild([]), 0)
        self.assertTrue(nickname_bloom.is_ready())
        self.assertFalse(nickname_bloom.exists("小明"))

    def test_add_many_skips_blank(self):
        """批量写入跳过空串,条数不含空串。"""
        self.assertEqual(nickname_bloom.add_many(["小明", "", "  "]), 1)
        self.assertTrue(nickname_bloom.exists("小明"))
