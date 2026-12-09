"""PowerShell 脚本的编码门禁:必须是 UTF-8 **with BOM**,且帮助块别示范旧解释器。

为什么需要它
------------
`scripts/superagent-start/ensure-running.ps1` 是派单前的守门脚本(Windows 侧手动跑),
正文含中文。**Windows PowerShell 5.1 对无 BOM 的 UTF-8 按 ANSI(cp936)解码**,于是
中文段落不是显示成乱码,而是整片 `ParserError`、脚本一行都跑不了(2026-11-11 实测;
同文件 `pwsh -File` 正常)。给文件加 BOM 后 5.1 也能正确识别 UTF-8。

这条缺陷的形态很讨厌:**在 CI / Linux 上完全看不出来** —— 字节一样、`bash` 也不读它,
只有人在 Windows 上双击或让 5.1 解释时才炸,而那时正是「要派单、先跑守门脚本」的时刻。
所以用门禁钉住:一旦有人用某个编辑器「另存为 UTF-8」把 BOM 悄悄剥掉,这里立刻红。

两条断言(逐文件):

1. 前三字节是 `EF BB BF`(UTF-8 BOM)。UTF-16 LE/BE 的 BOM(`FF FE` / `FE FF`)单独报,
   因为那说明文件被存成了另一种编码 —— 对 PowerShell 5.1 同样致命。
2. 帮助块的 `.EXAMPLE` 段里不出现 `powershell -File`:`docs/ops/superagent.md` §4 第 0 步
   的调用已经是 `pwsh -File`,文件自己示范旧解释器等于把人往 ParserError 上带。
   帮助块正文里**解释**「为什么用 pwsh、不要用 powershell」不算违例 —— 只判 `.EXAMPLE` 段。

用法(仓库根目录):

    python scripts/check_ps1_encoding.py            # 扫 scripts/ 下全部 .ps1
    python scripts/check_ps1_encoding.py --root DIR # 扫别的目录(自测用)

退出码 0 = 全部合规;1 = 有缺口(逐条打印原因)。
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

#: UTF-8 BOM 的字节;PowerShell 5.1 靠它把文件认成 UTF-8。
UTF8_BOM = b"\xef\xbb\xbf"

#: 另外两种 BOM 的提示 —— 出现它们说明文件被存成了 UTF-16,同样得改回 UTF-8 with BOM。
OTHER_BOMS = {b"\xff\xfe": "UTF-16 LE", b"\xfe\xff": "UTF-16 BE"}

#: 帮助块里 `.EXAMPLE` 段的起点(comment-based help 的关键字行)。
EXAMPLE_START_RE = re.compile(r"^\s*\.EXAMPLE\b", re.IGNORECASE)

#: 帮助块里的关键字行(`.SYNOPSIS` / `.NOTES` …),`.EXAMPLE` 段到下一个关键字为止。
HELP_KEYWORD_RE = re.compile(r"^\s*\.[A-Za-z]+\b")

#: 帮助块结束(`#>`);没有下一段关键字时靠它收尾。
HELP_END = "#>"

#: `.EXAMPLE` 段里不许出现的调用形态(`powershell` / `powershell.exe` + `-File`)。
OLD_HOST_RE = re.compile(r"\bpowershell(?:\.exe)?\s+-File\b", re.IGNORECASE)


def find_ps1_files(root: Path) -> list[Path]:
    """列出目录下全部 `.ps1` 文件(递归,按路径排序以保证输出稳定)。

    Args:
        root: 要扫的目录(仓库根下的 `scripts/` 或自测的临时目录)。

    Returns:
        `.ps1` 文件路径列表;目录不存在时返回空列表。
    """
    if not root.is_dir():
        return []
    return sorted(path for path in root.rglob("*.ps1") if path.is_file())


def example_block(text: str) -> str:
    """取出帮助块里 `.EXAMPLE` 段的正文(到下一个关键字或 `#>` 为止)。

    Args:
        text: 已按 UTF-8 解码的脚本全文。

    Returns:
        `.EXAMPLE` 段的正文;没有这一段时返回空串。
    """
    lines = text.splitlines()
    collected: list[str] = []
    inside = False
    for line in lines:
        if not inside:
            if EXAMPLE_START_RE.match(line):
                inside = True
            continue
        stripped = line.strip()
        if stripped == HELP_END or HELP_KEYWORD_RE.match(line):
            break
        collected.append(line)
    return "\n".join(collected)


def check_file(path: Path) -> list[str]:
    """判一个 `.ps1` 文件是否合规。

    Args:
        path: `.ps1` 文件路径。

    Returns:
        问题清单;空列表表示合规。
    """
    problems: list[str] = []
    raw = path.read_bytes()

    for bom, label in OTHER_BOMS.items():
        if raw.startswith(bom):
            problems.append(f"{path}: 文件是 {label}(BOM {bom.hex(' ')}),必须存成 UTF-8 with BOM")
            return problems

    if not raw.startswith(UTF8_BOM):
        head = raw[:3].hex(" ") if raw else "(空文件)"
        problems.append(
            f"{path}: 前三字节是 {head},不是 UTF-8 BOM(ef bb bf);"
            "Windows PowerShell 5.1 会按 ANSI 解码中文段落并 ParserError"
        )
        return problems

    try:
        text = raw[len(UTF8_BOM) :].decode("utf-8")
    except UnicodeDecodeError as error:
        problems.append(f"{path}: 带 BOM 但正文不是合法 UTF-8({error})")
        return problems

    block = example_block(text)
    if OLD_HOST_RE.search(block):
        problems.append(
            f"{path}: 帮助块的 .EXAMPLE 段仍在示范 `powershell -File`;"
            "改成 `pwsh -File`(docs/ops/superagent.md §4 第 0 步的口径)"
        )

    return problems


def main(argv: list[str] | None = None) -> int:
    """扫目录下全部 `.ps1` 并打印结论。

    Args:
        argv: 命令行参数(不含程序名);默认取 `sys.argv[1:]`。

    Returns:
        进程退出码:0 = 合规,1 = 有缺口。
    """
    parser = argparse.ArgumentParser(description="PowerShell 脚本必须是 UTF-8 with BOM")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent,
        help="要扫的目录(默认 scripts/)",
    )
    args = parser.parse_args(argv)

    files = find_ps1_files(args.root)
    if not files:
        # 空扫不算通过:目录写错 / 文件被挪走时,「零个文件全绿」是最坏的形态。
        print(f"没有找到任何 .ps1 文件:{args.root}")
        return 1

    problems: list[str] = []
    for path in files:
        problems.extend(check_file(path))

    if problems:
        print("PowerShell 脚本编码不合规:")
        for problem in problems:
            print(f"  - {problem}")
        return 1

    print(f"PowerShell 脚本编码合规:{len(files)} 个文件均为 UTF-8 with BOM,.EXAMPLE 未示范 powershell")
    return 0


if __name__ == "__main__":
    sys.exit(main())
