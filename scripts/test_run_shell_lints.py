"""``scripts/run_shell_lints.py`` 的自测(纯离线,临时目录 + 打桩 ``subprocess.run``)。

覆盖两道门禁的判据本体(`contract-shell-syntax` / `contract-shellcheck`):

- **零命中 fail-closed**:``git ls-files '*.sh'`` 为空时不能退出 0(那等于门禁没跑);
- **缺工具按缺工具报**:``shellcheck`` 不在 PATH 时退出 127,不静默绿;
- **有语法错退出 1**:``bash -n`` / ``shellcheck -S error`` 非 0 时点名到文件;
- **跨平台回归**:必须传文件路径(``bash -n <path>``),不能退回 ``bash -c <整段脚本>``。
"""

from __future__ import annotations

import io
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

# 允许直接 ``python scripts/test_run_shell_lints.py``(discover 入口带 ``-t .`` 时无副作用)。
if str(Path(__file__).resolve().parent.parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts import run_shell_lints as runner


class DiscoverTests(unittest.TestCase):
    """``discover``:解析 ``git ls-files '*.sh'`` 输出并排序,git 失败要抛。"""

    def test_parses_and_sorts_paths(self) -> None:
        with mock.patch("subprocess.run") as patched:
            patched.return_value = mock.Mock(
                returncode=0, stdout="scripts/b.sh\ndeploy/a.sh\n\n", stderr=""
            )
            files = runner.discover(Path("/repo"))
        self.assertEqual(files, ["deploy/a.sh", "scripts/b.sh"])
        argv = patched.call_args.args[0]
        self.assertEqual(argv, ["git", "ls-files", "*.sh"])
        self.assertEqual(patched.call_args.kwargs["cwd"], "/repo")

    def test_git_failure_raises(self) -> None:
        with mock.patch("subprocess.run") as patched:
            patched.return_value = mock.Mock(
                returncode=128, stdout="", stderr="fatal: not a git repository"
            )
            with self.assertRaises(RuntimeError) as caught:
                runner.discover(Path("/repo"))
        self.assertIn("git ls-files", str(caught.exception))
        self.assertIn("not a git repository", str(caught.exception))


class LintFilesTests(unittest.TestCase):
    """``lint_files``:每个文件跑对应工具,失败文件被收集并打注解。"""

    def test_syntax_error_returns_failed_and_reports(self) -> None:
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run") as patched:
            patched.return_value = mock.Mock(
                returncode=1, stdout="", stderr="scripts/bad.sh: line 1: syntax error"
            )
            with redirect_stdout(out), redirect_stderr(err):
                failed = runner.lint_files("syntax", ["scripts/bad.sh"], Path("/repo"))
        self.assertEqual(failed, ["scripts/bad.sh"])
        argv = patched.call_args.args[0]
        self.assertEqual(argv, ["bash", "-n", "scripts/bad.sh"])
        self.assertNotIn("-c", argv)
        self.assertIn("bash -n 失败", err.getvalue())
        self.assertIn("syntax error", err.getvalue())

    def test_shellcheck_uses_error_severity(self) -> None:
        with mock.patch("subprocess.run") as patched:
            patched.return_value = mock.Mock(returncode=0, stdout="", stderr="")
            failed = runner.lint_files("shellcheck", ["scripts/a.sh"], Path("/repo"))
        self.assertEqual(failed, [])
        self.assertEqual(
            patched.call_args.args[0],
            ["shellcheck", "-S", "error", "scripts/a.sh"],
        )

    def test_shellcheck_failure_is_reported(self) -> None:
        err = io.StringIO()
        with mock.patch("subprocess.run") as patched:
            patched.return_value = mock.Mock(
                returncode=1, stdout="", stderr="In scripts/a.sh line 3: undefined command"
            )
            with redirect_stderr(err):
                failed = runner.lint_files("shellcheck", ["scripts/a.sh"], Path("/repo"))
        self.assertEqual(failed, ["scripts/a.sh"])
        self.assertIn("shellcheck 报 error", err.getvalue())


class MainTests(unittest.TestCase):
    """``main``:退出码与 fail-closed 口径。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self._saved_root = runner.ROOT
        runner.ROOT = self.root

    def tearDown(self) -> None:
        runner.ROOT = self._saved_root
        self._tmp.cleanup()

    def call_main(
        self,
        argv: list[str],
        side_effect: list[mock.Mock],
        which: str | None = "/usr/bin/tool",
    ) -> tuple[int, str, mock.Mock]:
        """跑 ``main``,打桩 ``subprocess.run`` 与 ``shutil.which``。

        参数说明:
            argv: 命令行参数。
            side_effect: 每次 ``subprocess.run`` 依次返回的桩对象。
            which: ``shutil.which`` 的返回值;``None`` 表示工具不在 PATH。

        返回参数:
            ``(退出码, stdout+stderr, subprocess.run 桩)``。

        使用示例:
            ``code, output, patched = self.call_main(["syntax"], [git_mock])``

        备注信息:
            不真起 git / bash:临时目录里不是 git 仓库,且 Windows 上起子进程会
            让 ``TemporaryDirectory.cleanup`` 报占用。
        """
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run", side_effect=side_effect) as patched, mock.patch(
            "shutil.which", return_value=which
        ):
            with redirect_stdout(out), redirect_stderr(err):
                code = runner.main(argv)
        return code, out.getvalue() + err.getvalue(), patched

    def test_zero_files_is_red(self) -> None:
        """一个 ``.sh`` 都没有 → 退出 1「零命中」。"""
        git = mock.Mock(returncode=0, stdout="", stderr="")
        code, output, patched = self.call_main(["syntax"], [git])
        self.assertEqual(code, 1)
        self.assertIn("零命中", output)
        self.assertEqual(patched.call_count, 1)

    def test_missing_shellcheck_is_reported_as_missing_tool(self) -> None:
        """``shellcheck`` 不在 PATH → 127,且不把缺工具当成 lint 失败去跑。"""
        git = mock.Mock(returncode=0, stdout="scripts/a.sh\n", stderr="")
        code, output, patched = self.call_main(["shellcheck"], [git], which=None)
        self.assertEqual(code, 127)
        self.assertIn("缺少外部工具", output)
        self.assertIn("shellcheck", output)
        self.assertEqual(patched.call_count, 1)

    def test_syntax_error_exits_one(self) -> None:
        """有语法错 → 退出 1,并点名失败文件。"""
        git = mock.Mock(returncode=0, stdout="scripts/bad.sh\n", stderr="")
        lint = mock.Mock(returncode=1, stdout="", stderr="syntax error")
        code, output, _ = self.call_main(["syntax"], [git, lint])
        self.assertEqual(code, 1)
        self.assertIn("bash -n 失败", output)
        self.assertIn("scripts/bad.sh", output)

    def test_all_green_exits_zero(self) -> None:
        git = mock.Mock(returncode=0, stdout="scripts/a.sh\n", stderr="")
        lint = mock.Mock(returncode=0, stdout="", stderr="")
        code, output, _ = self.call_main(["syntax"], [git, lint])
        self.assertEqual(code, 0, output)

    def test_git_failure_is_red(self) -> None:
        """``git ls-files`` 本身失败 → 退出 1,不是「没有文件所以通过」。"""
        git = mock.Mock(returncode=128, stdout="", stderr="fatal: not a git repository")
        code, output, _ = self.call_main(["syntax"], [git])
        self.assertEqual(code, 1)
        self.assertIn("git ls-files", output)


if __name__ == "__main__":
    unittest.main()
