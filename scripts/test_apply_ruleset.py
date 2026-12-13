"""``scripts/apply_ruleset.py`` 的自测(**纯离线**:不联网、不读 token)。

为什么要有它
------------
2026-12-13(#762,#761 的遗留第 1 条):这个脚本**调用即崩** —— ``find_ruleset`` 与
``main`` 里写的是裸名字 ``API`` / ``DEFAULT_REPO``,而模块作用域只绑了
``from scripts.lib import repo as lib_repo``,于是 ``NameError``。它不是死代码:
「GitHub 上的 ruleset 需要重新应用」时它是**唯一入口**(job 名唯一化、required contexts
变了都要用它),坏在这里等于把坑留到下一次真正要应用规则的那一刻。

判据为什么能钉住「名字没绑」
----------------------------
两条约束合起来才是机械的:

1. **URL 一律由真实常量拼**,请求函数换成桩 —— ``f"{lib_repo.API}/..."`` 在**调用桩之前**
   就要求值,写回裸 ``API`` 时抛 ``NameError``,桩救不了它(这正是原缺陷的形态);
2. 断言桩**实际收到**的完整 URL —— 于是「把绑定的值改成空串 / 别的域」也判红,
   只断言「跑完没抛异常」不够。

本文件不读 token:``read_token`` 一律打桩,``lib_repo.resolve_token`` 的失败路径单独造
``TokenError`` 验(映射成 ``RulesetError`` 是 ``apply_ruleset`` 的口径)。
"""

from __future__ import annotations

import contextlib
import io
import unittest
from unittest import mock

from scripts import apply_ruleset
from scripts.lib import repo as lib_repo

#: 目标 ruleset 名(与 ``apply_ruleset.DEFAULT_RULESET_NAME`` 同值,这里独立写一遍:
#: 若将来改名,``test_default_ruleset_name_is_what_ops_doc_says`` 会先红,不靠本文件的常量)
NAME = "默认分支(main): 必须走 PR + 禁强推"

#: GET /rulesets 的列表形状(只保留本脚本读到的字段)。
LISTING = [{"id": 7, "name": "别的 ruleset"}, {"id": 42, "name": NAME}]

#: GET /rulesets/{id} 的详情形状(带一条与本脚本无关的规则,用来验「其余原样保留」)。
DETAIL = {
    "id": 42,
    "name": NAME,
    "target": "branch",
    "enforcement": "active",
    "conditions": {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
    "bypass_actors": [{"actor_id": 5, "actor_type": "RepositoryRole", "bypass_mode": "always"}],
    "rules": [
        {"type": "deletion"},
        {"type": "pull_request", "parameters": {"required_approving_review_count": 0}},
    ],
}


class FakeApi:
    """``apply_ruleset.request`` 的替身:按方法 + URL 返回预设响应,并记下每次调用。

    Attributes:
        calls: 每次调用的 ``(method, url, payload)``。
        put_status: ``PUT`` 的返回状态码,默认 200。
    """

    def __init__(self, put_status: int = 200) -> None:
        """记录 PUT 期望的状态码。

        Args:
            put_status: ``PUT`` 的返回状态码。
        """
        self.calls: list[tuple[str, str, dict | None]] = []
        self.put_status = put_status

    def __call__(self, method: str, url: str, token: str, payload: dict | None = None):
        """按 URL 形状给出响应。

        Args:
            method: HTTP 方法。
            url: 完整 URL(被测代码用 ``lib_repo.API`` 拼出来的那一个)。
            token: PAT(桩里不校验内容)。
            payload: JSON body。

        Returns:
            ``(状态码, JSON)``,形状与真 ``request`` 一致。
        """
        self.calls.append((method, url, payload))
        if method == "PUT":
            return self.put_status, {"id": DETAIL["id"], "name": DETAIL["name"]}
        # 路由只按「尾部形状」认,不写死仓库名 —— 否则用例会替被测代码记住 owner/name,
        # ``main`` 用 ``--repo`` 默认值(``lib_repo.DEFAULT_REPO``)时就对不上了。
        if url.endswith("/rulesets"):
            return 200, LISTING
        if url.endswith(f"/rulesets/{DETAIL['id']}"):
            return 200, DETAIL
        return 404, {"message": f"桩没有这条路由:{url}"}

    # --- 断言用的读取口 -------------------------------------------------
    def urls(self, method: str) -> list[str]:
        """取某个方法调过的 URL 列表。

        Args:
            method: HTTP 方法。

        Returns:
            URL 列表(按调用顺序)。
        """
        return [url for called, url, _ in self.calls if called == method]

    def payloads(self, method: str) -> list[dict]:
        """取某个方法带过的 body 列表。

        Args:
            method: HTTP 方法。

        Returns:
            非 ``None`` 的 body 列表(按调用顺序)。
        """
        return [body for called, _, body in self.calls if called == method and body is not None]


class FindRulesetTests(unittest.TestCase):
    """``find_ruleset`` 能跑到底,且 URL 真的是 ``lib_repo.API`` 拼的。"""

    def test_runs_to_completion(self):
        """列表 + 详情两次 GET 都走桩 ⇒ 返回详情;两次 URL 都以 ``lib_repo.API`` 打头。

        写回裸 ``API`` 时,第一次 GET 的实参求值就抛 ``NameError`` —— 本用例红。
        """
        api = FakeApi()
        with mock.patch.object(apply_ruleset, "request", api):
            detail = apply_ruleset.find_ruleset("o/r", NAME, "fake-token")
        self.assertEqual(detail, DETAIL)
        self.assertEqual(
            api.urls("GET"),
            [
                f"{lib_repo.API}/repos/o/r/rulesets",
                f"{lib_repo.API}/repos/o/r/rulesets/{DETAIL['id']}",
            ],
        )

    def test_name_missing_raises_and_names_the_candidates(self):
        """找不到同名 ruleset ⇒ ``RulesetError``,并且不去查详情(少一次无用请求)。"""
        api = FakeApi()
        with mock.patch.object(apply_ruleset, "request", api):
            with self.assertRaises(apply_ruleset.RulesetError) as caught:
                apply_ruleset.find_ruleset("o/r", "不存在的名字", "fake-token")
        self.assertIn("不存在的名字", str(caught.exception))
        self.assertIn("别的 ruleset", str(caught.exception))
        self.assertEqual(len(api.urls("GET")), 1)

    def test_listing_failure_raises(self):
        """列表请求非 200 ⇒ ``RulesetError``,带状态码。"""
        with mock.patch.object(apply_ruleset, "request", return_value=(403, {"message": "forbidden"})):
            with self.assertRaises(apply_ruleset.RulesetError) as caught:
                apply_ruleset.find_ruleset("o/r", NAME, "fake-token")
        self.assertIn("403", str(caught.exception))

    def test_detail_failure_raises(self):
        """详情请求非 200 ⇒ ``RulesetError``(列表成功也不许当成功)。"""
        with mock.patch.object(
            apply_ruleset,
            "request",
            side_effect=[(200, LISTING), (500, {"message": "boom"})],
        ):
            with self.assertRaises(apply_ruleset.RulesetError) as caught:
                apply_ruleset.find_ruleset("o/r", NAME, "fake-token")
        self.assertIn("500", str(caught.exception))


class MergeRequiredChecksTests(unittest.TestCase):
    """``merge_required_checks`` 只改 ``required_status_checks`` 这一条。"""

    def test_appends_rule_and_keeps_the_rest(self):
        """其余规则 / conditions / bypass_actors 原样保留,strict 固定 false。"""
        body = apply_ruleset.merge_required_checks(DETAIL, ["contract", "web"])
        self.assertEqual(body["name"], NAME)
        self.assertEqual(body["target"], "branch")
        self.assertEqual(body["enforcement"], "active")
        self.assertEqual(body["conditions"], DETAIL["conditions"])
        self.assertEqual(body["bypass_actors"], DETAIL["bypass_actors"])
        self.assertEqual(
            [rule["type"] for rule in body["rules"]],
            ["deletion", "pull_request", "required_status_checks"],
        )
        parameters = body["rules"][-1]["parameters"]
        self.assertIs(parameters["strict_required_status_checks_policy"], False)
        self.assertEqual(
            parameters["required_status_checks"],
            [{"context": "contract"}, {"context": "web"}],
        )

    def test_replaces_existing_rule_instead_of_duplicating(self):
        """已存在 required_status_checks ⇒ 替换(不追加第二条,否则 GitHub 回 422)。"""
        detail = dict(DETAIL, rules=[*DETAIL["rules"], {"type": "required_status_checks",
                                                        "parameters": {"required_status_checks": []}}])
        body = apply_ruleset.merge_required_checks(detail, ["contract"])
        types = [rule["type"] for rule in body["rules"]]
        self.assertEqual(types.count("required_status_checks"), 1)

    def test_empty_contexts_removes_the_rule(self):
        """空列表 = 移除这条规则(回滚路径),其余规则一条不少。"""
        detail = dict(DETAIL, rules=[*DETAIL["rules"], {"type": "required_status_checks",
                                                        "parameters": {"required_status_checks": []}}])
        body = apply_ruleset.merge_required_checks(detail, [])
        self.assertEqual([rule["type"] for rule in body["rules"]], ["deletion", "pull_request"])


class MainTests(unittest.TestCase):
    """``main`` 的三条分支都是离线的:token 与请求全部打桩。"""

    def _run(self, argv: list[str], api: FakeApi) -> tuple[int, str]:
        """跑一次 ``main``,返回退出码与 stdout。

        Args:
            argv: 命令行参数。
            api: 请求替身。

        Returns:
            ``(退出码, stdout 文本)``。
        """
        out = io.StringIO()
        with mock.patch.object(apply_ruleset, "read_token", return_value="fake-token"), \
                mock.patch.object(apply_ruleset, "request", api), \
                contextlib.redirect_stdout(out):
            code = apply_ruleset.main(argv)
        return code, out.getvalue()

    def test_dry_run_is_default_and_writes_nothing(self):
        """默认 dry-run:退出码 0、打印将写入的 JSON、**一次 PUT 都不发**。

        ``--repo`` 的默认值就是 ``lib_repo.DEFAULT_REPO`` —— 写成裸 ``DEFAULT_REPO`` 时
        ``add_argument`` 当场抛 ``NameError``,本用例红。
        """
        api = FakeApi()
        code, out = self._run([], api)
        self.assertEqual(code, 0)
        self.assertIn("[ruleset] dry-run", out)
        self.assertIn('"required_status_checks"', out)
        self.assertEqual(api.urls("PUT"), [])
        self.assertEqual(api.urls("GET")[0], f"{lib_repo.API}/repos/{lib_repo.DEFAULT_REPO}/rulesets")

    def test_apply_puts_to_lib_api_with_required_contexts(self):
        """``--apply`` ⇒ PUT 到 ``lib_repo.API`` 下的 ruleset 详情 URL,body 带三条必跑 context。"""
        api = FakeApi()
        code, _ = self._run(["--apply"], api)
        self.assertEqual(code, 0)
        self.assertEqual(
            api.urls("PUT"),
            [f"{lib_repo.API}/repos/{lib_repo.DEFAULT_REPO}/rulesets/{DETAIL['id']}"],
        )
        body = api.payloads("PUT")[0]
        contexts = [item["context"] for item
                    in body["rules"][-1]["parameters"]["required_status_checks"]]
        self.assertEqual(contexts, apply_ruleset.REQUIRED_CONTEXTS)

    def test_apply_failure_returns_one(self):
        """``--apply`` 时 PUT 非 200 ⇒ 退出码 1(失败,不是环境错误),stderr 带状态码。"""
        api = FakeApi(put_status=422)
        err = io.StringIO()
        with mock.patch.object(apply_ruleset, "read_token", return_value="fake-token"), \
                mock.patch.object(apply_ruleset, "request", api), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
            code = apply_ruleset.main(["--apply"])
        self.assertEqual(code, 1)
        self.assertIn("422", err.getvalue())

    def test_remove_sends_no_required_contexts(self):
        """``--remove --apply`` ⇒ body 里不再有 required_status_checks(回滚口径)。"""
        api = FakeApi()
        code, _ = self._run(["--remove", "--apply"], api)
        self.assertEqual(code, 0)
        body = api.payloads("PUT")[0]
        self.assertNotIn(
            "required_status_checks",
            [rule["type"] for rule in body["rules"]],
        )

    def test_context_override_is_respected(self):
        """``--context`` 覆盖默认集合(复可重复)。"""
        api = FakeApi()
        self._run(["--apply", "--context", "contract"], api)
        body = api.payloads("PUT")[0]
        self.assertEqual(
            body["rules"][-1]["parameters"]["required_status_checks"],
            [{"context": "contract"}],
        )

    def test_missing_token_returns_two(self):
        """拿不到 token ⇒ 退出码 2(环境错误),不抛栈。"""
        api = FakeApi()
        out = io.StringIO()
        err = io.StringIO()
        with mock.patch.object(
            apply_ruleset,
            "read_token",
            side_effect=apply_ruleset.RulesetError("找不到 GitHub token:请设 GITHUB_TOKEN"),
        ), mock.patch.object(apply_ruleset, "request", api), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = apply_ruleset.main(["--apply"])
        self.assertEqual(code, 2)
        self.assertIn("GitHub token", err.getvalue())
        self.assertEqual(api.calls, [])


class ReadTokenTests(unittest.TestCase):
    """``read_token`` 把 ``lib_repo.TokenError`` 翻成 ``RulesetError``(本脚本退出码 2 的口径)。"""

    def test_token_error_is_translated(self):
        """``resolve_token`` 抛 ``TokenError`` ⇒ ``RulesetError``(文案原样带出)。"""
        with mock.patch.object(
            lib_repo, "resolve_token", side_effect=lib_repo.TokenError("没有 token"),
        ):
            with self.assertRaises(apply_ruleset.RulesetError) as caught:
                apply_ruleset.read_token()
        self.assertIn("没有 token", str(caught.exception))

    def test_token_is_returned(self):
        """正常路径 ⇒ 直接返回 ``resolve_token`` 的结果(不读文件、不联网)。"""
        with mock.patch.object(lib_repo, "resolve_token", return_value="pat"):
            self.assertEqual(apply_ruleset.read_token(), "pat")


class RegistryShapeTests(unittest.TestCase):
    """``REQUIRED_CONTEXTS`` 的形状是部署闸门(``deploy_gate``)也在用的契约。"""

    def test_contexts_are_the_three_ci_jobs(self):
        """context 名 = 三条轨的 job 名,**列表**(有序、可重复构造请求)。

        ``scripts/test_deploy_gate.py::test_check_names_are_registered_contexts`` 与本条
        对撞的是同一份事实;这里独立再钉一次,是为了让「改形状」在 ``flow`` 栈自己的
        自测里先红,而不是只在部署闸门的自测里红。
        """
        self.assertEqual(apply_ruleset.REQUIRED_CONTEXTS, ["contract", "backend", "web"])

    def test_default_ruleset_name_is_what_ops_doc_says(self):
        """默认 ruleset 名与运维手册里的那一条一致(名字不同 = 静默改错 ruleset)。"""
        self.assertEqual(apply_ruleset.DEFAULT_RULESET_NAME, NAME)


if __name__ == "__main__":
    unittest.main()
