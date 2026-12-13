"""``scripts/deploy_gate.py`` 的自测(纯函数 + 临时 git 仓库,不联网)。

进 CI 的 contract 轨:部署闸门是「main 红了还能上线」那类事故的唯一机械防线,
它自己坏掉时必须有人知道。

2026-12-12(S7 §3):判据从「所有 check 的结论都在允许集合里」改成「先算必跑集合,
再逐条核对」。判错的方向比判松更糟 —— 这里的用例**成对**写:该拒的要拒(必跑轨
``skipped`` / 缺失 / 只剩无关 check 全绿 / 拿不到改动面),该放的也要放(不必跑时
``skipped`` 是正常结论),否则「一律拒绝」也能让用例全绿。
"""

from __future__ import annotations

import shutil
import unittest
from pathlib import Path
from unittest import mock

from scripts import apply_ruleset, deploy_gate

REPO_ROOT = Path(__file__).resolve().parent.parent


def run(name: str, status: str = "completed", conclusion: str | None = "success") -> dict:
    """造一条 check run 记录。

    Args:
        name: check 名称。
        status: ``completed`` / ``in_progress`` 等。
        conclusion: 结论;``None`` 表示未完成。

    Returns:
        GitHub check-runs API 形状的字典。
    """
    return {"name": name, "status": status, "conclusion": conclusion}


class EvaluateTests(unittest.TestCase):
    """``evaluate`` 的判定口径(含必跑集合)。"""

    def test_all_required_success_passes(self):
        """必跑轨都 success ⇒ 没有问题。"""
        self.assertEqual(
            deploy_gate.evaluate([run("contract"), run("backend")], {"contract", "backend"}),
            [],
        )

    def test_empty_is_rejected(self):
        """0 个 check run 必须拒绝(「没有 check」≠「绿」)。"""
        problems = deploy_gate.evaluate([], {"contract"})
        self.assertEqual(len(problems), 1)
        self.assertIn("没有任何 check run", problems[0])

    def test_failure_is_reported(self):
        """一个失败就拒绝,并点名是哪个 check。"""
        problems = deploy_gate.evaluate(
            [run("contract"), run("web", conclusion="failure")], {"contract", "web"},
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("web", problems[0])
        self.assertIn("failure", problems[0])

    def test_failure_rejected_even_when_not_required(self):
        """红的轨即使不在必跑集合里也拒绝(红就是红,不受必跑集合影响)。"""
        problems = deploy_gate.evaluate(
            [run("contract"), run("app-ui", conclusion="failure")], {"contract"},
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("app-ui", problems[0])

    def test_pending_is_reported(self):
        """未完成的 check 不算通过。"""
        problems = deploy_gate.evaluate(
            [run("app-ui", status="in_progress", conclusion=None)], {"app-ui"},
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("尚未完成", problems[0])

    def test_required_skipped_is_rejected(self):
        """① 必跑轨 ``skipped`` ⇒ 不通过,问题点明「必跑但被跳过」。"""
        problems = deploy_gate.evaluate(
            [run("contract"), run("backend", conclusion="skipped")], {"contract", "backend"},
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("backend", problems[0])
        self.assertIn("必跑但被跳过", problems[0])

    def test_required_neutral_is_rejected(self):
        """必跑轨 ``neutral`` 也算「没真的跑」—— 只有 ``success`` 能证明验过。"""
        problems = deploy_gate.evaluate(
            [run("contract", conclusion="neutral")], {"contract"},
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("必跑", problems[0])

    def test_not_required_skipped_passes(self):
        """② 不必跑轨 ``skipped`` ⇒ 正常,不计入问题(ci-scope 按改动面跳过就是这种情况)。"""
        self.assertEqual(
            deploy_gate.evaluate(
                [run("contract"), run("backend", conclusion="skipped")], {"contract"},
            ),
            [],
        )

    def test_only_unrelated_checks_pass_is_rejected(self):
        """③ 只有无关 check 全绿 ⇒ 不通过:必跑的两条都没有出现。"""
        problems = deploy_gate.evaluate(
            [run("pr-body"), run("app-ui")], {"contract", "backend"},
        )
        self.assertEqual(len(problems), 2)
        joined = " ".join(problems)
        self.assertIn("contract", joined)
        self.assertIn("backend", joined)
        self.assertIn("必跑但没有出现", problems[0])

    def test_missing_required_is_its_own_problem(self):
        """必跑轨缺失单独报一条,不与「被跳过」混为一谈(处置方式不同)。"""
        problems = deploy_gate.evaluate([run("contract")], {"contract", "web"})
        self.assertEqual(len(problems), 1)
        self.assertIn("web", problems[0])
        self.assertIn("根本没跑", problems[0])

    def test_cancelled_is_rejected(self):
        """cancelled / timed_out / stale 都不算绿。"""
        for conclusion in ("cancelled", "timed_out", "stale", "action_required"):
            problems = deploy_gate.evaluate([run("contract", conclusion=conclusion)], {"contract"})
            self.assertEqual(len(problems), 1, conclusion)
            self.assertIn(conclusion, problems[0])

    def test_required_ok_is_only_success(self):
        """必跑轨的通过口径只有 ``success`` 一个值(``skipped`` / ``neutral`` 都不够)。"""
        self.assertEqual(deploy_gate.REQUIRED_OK, {"success"})
        self.assertIn("skipped", deploy_gate.OK_CONCLUSIONS)


class DeriveRequiredTests(unittest.TestCase):
    """``derive_required``:必跑集合由 ``ci-scope.sh`` 的改动面判定派生,不另写映射。"""

    def test_docs_only_requires_contract_only(self):
        """纯文档改动 ⇒ 只有 ``contract`` 必跑(backend / web 该被跳过)。"""
        required, notes = deploy_gate.derive_required(["docs/ops/release.md"])
        self.assertEqual(required, ["contract"])
        self.assertIn("1 个文件", notes[0])

    def test_backend_change_requires_backend(self):
        """改后端代码 ⇒ ``contract`` + ``backend``。"""
        required, _ = deploy_gate.derive_required(["chatapp/im/views.py"])
        self.assertEqual(required, ["contract", "backend"])

    def test_web_change_requires_web(self):
        """改网页端 ⇒ ``contract`` + ``web``。"""
        required, _ = deploy_gate.derive_required(["web/src/App.vue"])
        self.assertEqual(required, ["contract", "web"])

    def test_cross_stack_change_requires_both(self):
        """一处改动同时触及两条栈 ⇒ 两条都必跑。"""
        required, _ = deploy_gate.derive_required(
            ["chatapp/im/views.py", "web/src/App.vue", "docs/ops/release.md"],
        )
        self.assertEqual(required, ["contract", "backend", "web"])

    def test_unknown_changeset_fails_closed(self):
        """④ 拿不到改动面 ⇒ 全部栈必跑 + 说明写着「最严口径」(fail-closed)。"""
        for files in (None, []):
            required, notes = deploy_gate.derive_required(files)
            self.assertEqual(required, ["contract", "backend", "web"], files)
            self.assertIn("最严口径", notes[0], files)

    def test_unknown_changeset_blocks_skipped_track(self):
        """④ 接上一条:按最严口径判时,被跳过的 backend 会让整次判定不通过。"""
        required, _ = deploy_gate.derive_required(None)
        problems = deploy_gate.evaluate(
            [run("contract"), run("backend", conclusion="skipped")], required,
        )
        self.assertTrue(
            any("backend" in problem and "必跑但被跳过" in problem for problem in problems),
            problems,
        )

    def test_stack_list_matches_ci_scope_usage(self):
        """``STACK_CHECKS`` 的栈名 == ``ci-scope.sh`` 用法行里列出的栈。

        加了新栈却忘了让它进部署闸门,方向是**判松**(那条轨永远不必跑),
        所以这里让两边对撞:解析不出来也算失败。
        """
        text = (REPO_ROOT / "scripts" / "ci-scope.sh").read_text(encoding="utf-8")
        usage = [line for line in text.splitlines() if "用法:" in line and "<" in line]
        self.assertTrue(usage, "ci-scope.sh 里找不到用法行 —— 解析方式过期了,别让这条静默通过")
        stacks = usage[0].split("<", 1)[1].split(">", 1)[0].split("|")
        self.assertEqual(sorted(stacks), sorted(deploy_gate.STACK_CHECKS))

    def test_check_names_are_registered_contexts(self):
        """必跑 check 的名字 == ruleset 的 required contexts(名字错了 ruleset 会永久 pending)。"""
        self.assertEqual(
            sorted([*deploy_gate.ALWAYS_REQUIRED, *deploy_gate.STACK_CHECKS.values()]),
            sorted(apply_ruleset.REQUIRED_CONTEXTS),
        )


class ChangedFilesTests(unittest.TestCase):
    """``fetch_changed_files`` 的 fail-closed 方向(不联网,替换 ``request_json``)。"""

    def test_returns_names_on_success(self):
        """正常响应 ⇒ 取出文件名列表。"""
        payload = {"files": [{"filename": "chatapp/a.py"}, {"filename": "web/b.ts"}]}
        with mock.patch.object(deploy_gate, "request_json", return_value=payload):
            files = deploy_gate.fetch_changed_files("o/r", "base", "sha", "t")
        self.assertEqual(files, ["chatapp/a.py", "web/b.ts"])

    def test_network_error_returns_none(self):
        """API 报错 ⇒ ``None``(调用方按全部栈必跑判),不抛、也不当「没有改动」。"""
        with mock.patch.object(
            deploy_gate, "request_json", side_effect=deploy_gate.GateError("boom"),
        ):
            self.assertIsNone(deploy_gate.fetch_changed_files("o/r", "base", "sha", "t"))

    def test_missing_files_key_returns_none(self):
        """响应里没有 ``files`` ⇒ ``None``。"""
        with mock.patch.object(deploy_gate, "request_json", return_value={"status": "identical"}):
            self.assertIsNone(deploy_gate.fetch_changed_files("o/r", "base", "sha", "t"))

    def test_truncated_response_returns_none(self):
        """打到 compare API 的文件上限 ⇒ ``None``(看不全就不许当完整清单用)。"""
        payload = {"files": [{"filename": f"f{i}.py"} for i in range(deploy_gate.MAX_COMPARE_FILES)]}
        with mock.patch.object(deploy_gate, "request_json", return_value=payload):
            self.assertIsNone(deploy_gate.fetch_changed_files("o/r", "base", "sha", "t"))


class AncestryTests(unittest.TestCase):
    """``is_ancestor`` / ``parent_commit`` 的 git 语义(用临时仓库验证,不碰本仓库)。"""

    def test_ancestor_and_non_ancestor(self):
        """main 上的提交是祖先;分叉后的提交不是;父提交取得到、根提交没有。"""
        import os
        import subprocess
        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp)
            env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}

            def g(*args: str) -> str:
                completed = subprocess.run(
                    ["git", "-C", str(repo), *args], capture_output=True, text=True,
                    env={**os.environ, **env},
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                return completed.stdout.strip()

            g("init", "-q", "-b", "main")
            (repo / "a.txt").write_text("a", encoding="utf-8")
            g("add", ".")
            g("commit", "-q", "-m", "first")
            first = g("rev-parse", "HEAD")
            g("update-ref", "refs/remotes/origin/main", first)
            self.assertTrue(deploy_gate.is_ancestor(repo, first, "main"))
            self.assertIsNone(deploy_gate.parent_commit(repo, first))

            g("checkout", "-q", "-b", "side")
            (repo / "b.txt").write_text("b", encoding="utf-8")
            g("add", ".")
            g("commit", "-q", "-m", "side")
            side = g("rev-parse", "HEAD")
            self.assertFalse(deploy_gate.is_ancestor(repo, side, "main"))
            self.assertEqual(deploy_gate.parent_commit(repo, side), first)


@unittest.skipUnless(shutil.which("bash"), "ci-scope.sh 需要 bash")
class ScopeScriptWiringTests(unittest.TestCase):
    """``derive_required`` 真的调到了 ``ci-scope.sh``(而不是自己判)。"""

    def test_scope_script_decides(self):
        """同一份改动面:backend 说要跑、web 说不必跑。"""
        self.assertTrue(deploy_gate.scope_runs("backend", ["chatapp/im/views.py"], REPO_ROOT))
        self.assertFalse(deploy_gate.scope_runs("web", ["chatapp/im/views.py"], REPO_ROOT))

    def test_empty_file_list_fails_closed(self):
        """空清单 ⇒ 该跑(``ci-scope.sh`` 对「空文件」是 fail-closed)。"""
        self.assertTrue(deploy_gate.scope_runs("backend", [], REPO_ROOT))

    def test_missing_scope_script_fails_closed(self):
        """找不到 ``ci-scope.sh`` ⇒ 当作「要跑」(fail-closed),不是「不必跑」。"""
        self.assertTrue(
            deploy_gate.scope_runs("backend", ["chatapp/a.py"], Path("/nonexistent-repo-root")),
        )


if __name__ == "__main__":
    unittest.main()
