"""``scripts/check_ps1_encoding.py`` 的自测(纯离线,临时目录造样本)。

钉住两个方向 —— 两个方向都会坏:

- **漏报**:BOM 被某个编辑器剥掉、`.EXAMPLE` 又改回 `powershell -File`,门禁却说合规。
  这条缺陷在 CI / Linux 上完全看不出来(字节一样、bash 不读它),只有 Windows PowerShell 5.1
  解释时才整片 ParserError —— 那正是「要派单、先跑守门脚本」的时刻。
- **误报**:帮助块正文里解释「为什么用 pwsh、不要用 powershell」被判成违例,人只能把门禁关掉。

另外钉住「空扫不算绿」:目录写错 / 文件被挪走时,零个文件必须判红而不是通过。
最后一条直接拿仓库里的真文件断言(前三字节 `ef bb bf` + `.EXAMPLE` 不含 `powershell -File`)。
"""

from __future__ import annotations

import contextlib
import io
import tempfile
import unittest
from pathlib import Path

from scripts import check_ps1_encoding

#: 真实文件:BOM 与 `.EXAMPLE` 两条断言都落在它身上。
REPO_ROOT = Path(__file__).resolve().parent.parent
REAL_SCRIPT = REPO_ROOT / "scripts" / "superagent-start" / "ensure-running.ps1"

#: 合规样本:带 BOM、`.EXAMPLE` 用 pwsh,正文里解释「不要用 powershell」。
GOOD = """#Requires -Version 5.1
<#
.SYNOPSIS
    守门脚本。

.EXAMPLE
    pwsh -File scripts\\superagent-start\\ensure-running.ps1

    必须用 `pwsh`,不要用 `powershell`(Windows PowerShell 5.1)。

.NOTES
    正文里提到 powershell -File 只作反例,不算示范。
#>
Write-Host '你好'
"""

#: 违例样本:`.EXAMPLE` 示范了旧解释器。
BAD_EXAMPLE = GOOD.replace(
    "pwsh -File scripts", "powershell -File scripts"
)


def call_main(argv: list[str]) -> tuple[int, str]:
    """调 ``check_ps1_encoding.main`` 并收集退出码与 stdout。

    Args:
        argv: 命令行参数(不含程序名)。

    Returns:
        ``(退出码, stdout)``。
    """
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        code = check_ps1_encoding.main(argv)
    return code, out.getvalue()


class Ps1EncodingTestCase(unittest.TestCase):
    """公共脚手架:临时目录 + 按需写文件。"""

    def setUp(self) -> None:
        """建一个临时目录,并登记退出时清理。"""
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)

    def write(self, name: str, text: str, bom: bytes = check_ps1_encoding.UTF8_BOM) -> Path:
        """按指定 BOM 写一个 `.ps1` 样本。

        Args:
            name: 文件名(可带子目录)。
            text: 正文。
            bom: 写在前面的字节;传 ``b""`` 就是无 BOM。

        Returns:
            写好的文件路径。
        """
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(bom + text.encode("utf-8"))
        return path


class RealFileTestCase(unittest.TestCase):
    """仓库里的真文件:本单(#678)的两条验收断言。"""

    def test_real_script_has_utf8_bom(self) -> None:
        """`ensure-running.ps1` 前三字节必须是 `ef bb bf`。"""
        raw = REAL_SCRIPT.read_bytes()
        self.assertEqual(raw[:3], b"\xef\xbb\xbf", "文件丢了 UTF-8 BOM")

    def test_real_script_example_uses_pwsh(self) -> None:
        """`ensure-running.ps1` 的 `.EXAMPLE` 不许示范 `powershell -File`。"""
        self.assertEqual(check_ps1_encoding.check_file(REAL_SCRIPT), [])


class CheckFileTestCase(Ps1EncodingTestCase):
    """逐文件判定:漏报与误报两面。"""

    def test_good_file_passes(self) -> None:
        """带 BOM + pwsh 样本判绿(正文提到 powershell 不算违例)。"""
        path = self.write("good.ps1", GOOD)
        self.assertEqual(check_ps1_encoding.check_file(path), [])

    def test_missing_bom_is_red(self) -> None:
        """无 BOM 判红,并说明 5.1 会 ParserError。"""
        path = self.write("nobom.ps1", GOOD, bom=b"")
        problems = check_ps1_encoding.check_file(path)
        self.assertTrue(problems)
        self.assertIn("不是 UTF-8 BOM", problems[0])
        self.assertIn("ParserError", problems[0])

    def test_utf16_bom_is_red(self) -> None:
        """UTF-16 BOM 判红,并点名它是 UTF-16。"""
        path = self.write("utf16.ps1", GOOD, bom=b"\xff\xfe")
        problems = check_ps1_encoding.check_file(path)
        self.assertTrue(problems)
        self.assertIn("UTF-16 LE", problems[0])

    def test_old_host_in_example_is_red(self) -> None:
        """`.EXAMPLE` 示范 `powershell -File` 判红。"""
        path = self.write("oldhost.ps1", BAD_EXAMPLE)
        problems = check_ps1_encoding.check_file(path)
        self.assertTrue(problems)
        self.assertIn(".EXAMPLE", problems[0])
        self.assertIn("pwsh", problems[0])

    def test_old_host_outside_example_is_fine(self) -> None:
        """`.NOTES` 里的反例不判红(只判 `.EXAMPLE` 段)。"""
        path = self.write("notes.ps1", GOOD)
        self.assertIn("powershell -File", GOOD)  # 样本里确实有这个字符串,只是不在 .EXAMPLE 段
        self.assertNotIn("powershell -File", check_ps1_encoding.example_block(GOOD))
        self.assertEqual(check_ps1_encoding.check_file(path), [])

    def test_example_block_stops_at_next_keyword(self) -> None:
        """`.EXAMPLE` 段到下一个关键字为止,后面的 `.NOTES` 不算它的内容。"""
        block = check_ps1_encoding.example_block(GOOD)
        self.assertIn("pwsh -File", block)
        self.assertNotIn("powershell -File", block)

    def test_example_block_stops_at_help_end(self) -> None:
        """`.EXAMPLE` 是最后一段时,`#>` 收尾,不把正文当示例。"""
        text = "<#\n.EXAMPLE\n    pwsh -File a.ps1\n#>\nWrite-Host 'powershell -File'\n"
        block = check_ps1_encoding.example_block(text)
        self.assertIn("pwsh -File", block)
        self.assertNotIn("Write-Host", block)


class MainTestCase(Ps1EncodingTestCase):
    """入口:扫描范围与「空扫不算绿」。"""

    def test_main_green_on_clean_dir(self) -> None:
        """合规目录退出 0。"""
        self.write("a.ps1", GOOD)
        code, out = call_main(["--root", str(self.root)])
        self.assertEqual(code, 0, out)
        self.assertIn("1 个文件", out)

    def test_main_red_on_bad_dir(self) -> None:
        """有违例文件时退出 1,并逐条打印。"""
        self.write("a.ps1", GOOD)
        self.write("sub/b.ps1", GOOD, bom=b"")
        code, out = call_main(["--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("b.ps1", out)

    def test_main_red_when_no_ps1(self) -> None:
        """一个 `.ps1` 都没有判红(目录写错不许伪装成绿)。"""
        code, out = call_main(["--root", str(self.root)])
        self.assertEqual(code, 1)
        self.assertIn("没有找到任何 .ps1", out)


if __name__ == "__main__":
    unittest.main()
