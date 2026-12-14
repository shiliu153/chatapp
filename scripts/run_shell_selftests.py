"""``scripts/test_*.sh`` 与两处非顶层 selftest 的**发现制**执行器。

为什么需要它
------------
2026-12-14 之前,门禁自测各占一个 ``[[gate]]``:新增一个自测要改三处
(``gates.toml`` 两行 + 一个 test 文件)。现在自测走发现制 —— **文件名即注册**。

shell 侧由本脚本承担,而不是写一段内联 bash,理由有二:

1. **跨平台一致**:``kind = "shell"`` 的门禁经 ``bash -c <整段命令>`` 执行,在 Windows
   检出上实测 ``$f`` / ``${#arr[@]}`` 会被外层再解析一次(变成空),glob 于是永远零命中;
   把**文件路径**交给 ``bash`` 就没有这个问题。
2. **零命中必须 fail-closed**:内联循环在没有文件时不执行,``rc`` 仍是 0 —— 那正是
   「本地少跑一条还以为绿」的复发形态。这里显式判空并退出 1。

口径
----
- ``scripts/test_*.sh`` 自动纳入(新增一个 shell 自测不必改本文件);
- ``scripts/gh-guard/selftest.sh`` 与 ``scripts/superagent-proxy/selftest.sh`` 不在
  ``scripts/`` 顶层,显式点名;
- 任一自测非 0 → 退出 1;全部通过 → 退出 0;零命中 / 点名文件缺失 → 退出 1。

使用示例
--------
``python scripts/run_shell_selftests.py``
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

#: 仓库根(``scripts/`` 的上一级)。
ROOT = Path(__file__).resolve().parent.parent
#: 顶层 shell 自测的 glob —— 文件名即注册。
PATTERN = "test_*.sh"
#: 不在 ``scripts/`` 顶层、需要显式点名的两处自测(仓库相对路径)。
NAMED = ("scripts/gh-guard/selftest.sh", "scripts/superagent-proxy/selftest.sh")


def discover(root: Path | None = None) -> list[Path]:
    """列出要跑的全部 shell 自测(顶层 glob + 显式点名)。

    参数说明:
        root: 仓库根目录(自测传临时目录);``None`` 表示用模块级 :data:`ROOT`。
            刻意不用默认参数绑定 —— 那样自测改 ``runner.ROOT`` 不会生效。

    返回参数:
        自测脚本路径列表:顶层 glob 命中的按文件名排序在前,点名项在后。
        点名项即使不存在也会返回 —— 缺文件由 :func:`main` 判红,不在这里静默跳过。

    使用示例:
        ``[path.name for path in discover()]``

    备注信息:
        只用 ``Path.glob``(Python 自己匹配),不依赖 shell 的 glob 状态。
    """
    base = ROOT if root is None else root
    scripts = base / "scripts"
    found = sorted(scripts.glob(PATTERN), key=lambda path: path.name)
    return found + [base / relative for relative in NAMED]


def main() -> int:
    """跑全部 shell 自测。

    返回参数:
        ``0`` 全部通过;``1`` 有失败、点名文件缺失,或零命中(fail-closed)。

    使用示例:
        ``sys.exit(main())``

    备注信息:
        每个自测用 ``bash <路径>`` 执行(不经过 ``-c`` 字符串),cwd 固定为仓库根 ——
        ``scripts/test_*.sh`` 里的相对路径都按仓库根写。
    """
    targets = discover()
    if not any(path.is_file() for path in targets):
        print(f"::error::scripts/{PATTERN} 一个都没有 —— 发现制失效", file=sys.stderr)
        return 1

    failures = 0
    for path in targets:
        relative = path.relative_to(ROOT).as_posix()
        if not path.is_file():
            print(f"::error::缺 {relative} —— 发现制入口点名了它", file=sys.stderr)
            failures += 1
            continue
        print(f"== {relative}")
        # 传**仓库相对路径**而不是绝对路径:Windows 检出的 bash 是 WSL 的,绝对路径
        # `D:\...` 到了那边反斜杠会被吃掉;相对路径配合 cwd 两边都能解析。
        if subprocess.run(["bash", relative], cwd=str(ROOT)).returncode != 0:
            print(f"::error::{relative} 失败", file=sys.stderr)
            failures += 1
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
