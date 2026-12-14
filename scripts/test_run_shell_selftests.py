"""``scripts/run_shell_selftests.py`` 的自测(纯离线,临时目录造样本)。

它本身是 ``contract-shell-selftests`` 的判据本体,所以两类失效都必须判红:

- **漏跑**:顶层 glob 命中不到、或点名的两处不存在却仍退出 0 —— 那等于 shell 侧自测
  集体没人跑,而流水线一片绿;
- **误跑**:把非 ``test_*.sh`` 的文件(例如 ``ci-scope.sh`` 这种被别处 source 的库)
  当成自测去执行。

``discover`` 与 :func:`main` 分开测:前者只判「列了哪些」,后者判「跑了什么、退出码几」。
"""

from __future__ import annotations

import io
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

from scripts import run_shell_selftests as runner


class DiscoverTests(unittest.TestCase):
    """``discover``:顶层 glob 在前、点名项在后,非 ``test_*.sh`` 不纳入。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "scripts").mkdir()
        (self.root / "scripts" / "test_b.sh").write_text("true\n", encoding="utf-8")
        (self.root / "scripts" / "test_a.sh").write_text("true\n", encoding="utf-8")
        (self.root / "scripts" / "ci-scope.sh").write_text("true\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_glob_is_sorted_and_excludes_non_test_scripts(self) -> None:
        names = [path.name for path in runner.discover(self.root)][:2]
        self.assertEqual(names, ["test_a.sh", "test_b.sh"])

    def test_named_entries_are_appended_even_when_missing(self) -> None:
        tail = [path.relative_to(self.root).as_posix() for path in runner.discover(self.root)][2:]
        self.assertEqual(tail, list(runner.NAMED))


class MainTests(unittest.TestCase):
    """``main``:零命中 / 缺文件 / 有失败都退出 1,全绿退出 0。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "scripts").mkdir()
        self._saved_root = runner.ROOT
        runner.ROOT = self.root

    def tearDown(self) -> None:
        runner.ROOT = self._saved_root
        self._tmp.cleanup()

    def write(self, relative: str, body: str = "exit 0\n") -> Path:
        """在临时仓库里写一个脚本(含子目录)。

        参数说明:
            relative: 仓库相对路径。
            body: 脚本内容。

        返回参数:
            写好的路径。

        使用示例:
            ``self.write("scripts/test_ok.sh")``

        备注信息:
            只给自测用,不落仓库。
        """
        target = self.root / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(body, encoding="utf-8")
        return target

    def write_named(self) -> None:
        """把两处点名自测都写出来(全绿基线)。"""
        for relative in runner.NAMED:
            self.write(relative)

    def run_main_mocked(self, returncode: int = 0) -> tuple[int, str, mock.Mock]:
        """跑 ``main``,但把 ``subprocess.run`` 打桩(不真的起 bash)。

        参数说明:
            returncode: 桩返回的退出码。

        返回参数:
            ``(退出码, 输出, 桩对象)``。

        使用示例:
            ``code, output, patched = self.run_main_mocked(3)``

        备注信息:
            Windows 上真起 bash 会让临时目录被占用,``TemporaryDirectory.cleanup``
            报 ``WinError 32`` —— 那是测试环境的假红,不是被测逻辑的问题。
        """
        out, err = io.StringIO(), io.StringIO()
        with mock.patch("subprocess.run") as patched:
            patched.return_value = mock.Mock(returncode=returncode)
            with redirect_stdout(out), redirect_stderr(err):
                code = runner.main()
        return code, out.getvalue() + err.getvalue(), patched

    def test_zero_matches_is_red(self) -> None:
        """一个文件都没有(顶层 glob 与点名项皆缺)→ 判「发现制失效」。"""
        code, output, _ = self.run_main_mocked()
        self.assertEqual(code, 1)
        self.assertIn("发现制失效", output)

    def test_all_green_exits_zero(self) -> None:
        self.write("scripts/test_ok.sh")
        self.write_named()
        code, output, _ = self.run_main_mocked()
        self.assertEqual(code, 0, output)
        self.assertIn("== scripts/test_ok.sh", output)

    def test_failing_selftest_is_red(self) -> None:
        self.write("scripts/test_bad.sh", "exit 3\n")
        self.write_named()
        code, output, _ = self.run_main_mocked(3)
        self.assertEqual(code, 1)
        self.assertIn("test_bad.sh 失败", output)

    def test_missing_named_file_is_red(self) -> None:
        """点名项少一个也判红 —— 否则「入口少写一条」没人知道。"""
        self.write("scripts/test_ok.sh")
        self.write(runner.NAMED[1])
        code, output, _ = self.run_main_mocked()
        self.assertEqual(code, 1)
        self.assertIn("发现制入口点名了它", output)

    def test_bash_is_called_with_a_path_not_a_command_string(self) -> None:
        """回归:必须传文件路径(``bash <path>``),不能退回 ``bash -c <整段脚本>``。"""
        self.write("scripts/test_ok.sh")
        self.write_named()
        _, _, patched = self.run_main_mocked()
        argv = patched.call_args_list[0].args[0]
        self.assertEqual(argv[0], "bash")
        self.assertEqual(argv[1], "scripts/test_ok.sh")
        self.assertNotIn("-c", argv)


if __name__ == "__main__":
    unittest.main()
