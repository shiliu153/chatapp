"""``scripts/gates.toml`` 两道 shell 门禁的 Python 执行器。

为什么需要它
------------
2026-12-15 之前,``contract-shell-syntax`` 与 ``contract-shellcheck`` 是
``kind = "shell"``,整段命令交给 ``bash -c <整段脚本>`` 执行。在 Windows 检出上
``$f`` / ``$rc`` 会被外层再解析成空,``exit "$rc"`` 于是变成 ``exit ""``(退出码 2),
本地永远红、无法自证(同源问题已在 ``scripts/run_shell_selftests.py`` 上修过,
见 ``docs/superpowers/archive/specs/2026-12-14-dev-process-slimming-design.md`` §2.6)。

本脚本把发现与执行搬到 Python:用 ``git ls-files '*.sh'`` 取文件清单,逐个用
``bash <相对路径>`` / ``shellcheck <相对路径>`` 执行(传文件路径,不经过 ``-c`` 字符串)。
跨平台一致,零命中与缺工具一律 fail-closed。

口径
----
- ``syntax`` 模式:每个 ``.sh`` 跑 ``bash -n``,任一失败退出 1;
- ``shellcheck`` 模式:每个 ``.sh`` 跑 ``shellcheck -S error``,任一失败退出 1;
- ``git ls-files '*.sh'`` 一个文件都没有 → 退出 1(零命中不能当作绿);
- 所需工具(``bash`` / ``shellcheck``)不在 PATH → 退出 127(与 ``run_gates.py`` 的
  缺工具口径一致);``contract-shellcheck`` 的 ``requires = ["shellcheck"]`` 仍由
  执行器先判一次,这里是第二层兜底。

使用示例
--------
``python scripts/run_shell_lints.py syntax``
``python scripts/run_shell_lints.py shellcheck``
"""

from __future__ import annotations

import argparse
import shutil
import subprocess
import sys
from pathlib import Path

#: 仓库根(``scripts/`` 的上一级)。
ROOT = Path(__file__).resolve().parent.parent
#: 两道门禁的 argv 前缀:``模式 → (工具, 参数...)``,文件路径拼在其后。
COMMANDS: dict[str, tuple[str, ...]] = {
    "syntax": ("bash", "-n"),
    "shellcheck": ("shellcheck", "-S", "error"),
}
#: 失败时的注解文本(与旧内联 bash 的 ::error 文案保持一致)。
FAILURE_LABELS: dict[str, str] = {
    "syntax": "bash -n 失败",
    "shellcheck": "shellcheck 报 error",
}
#: 缺外部工具时的退出码(与 ``run_gates.py`` 的 requires 判定一致)。
EXIT_MISSING_TOOL = 127


def discover(root: Path | None = None) -> list[str]:
    """用 ``git ls-files '*.sh'`` 列出要检查的 shell 脚本。

    参数说明:
        root: 仓库根目录(自测传临时目录);``None`` 表示用模块级 :data:`ROOT`。
            刻意不用默认参数绑定 —— 那样自测改 ``runner.ROOT`` 不会生效。

    返回参数:
        仓库相对路径列表,按 POSIX 字节序排序。

    使用示例:
        ``files = discover()``

    备注信息:
        ``git ls-files`` 非 0(不是 git 仓库 / git 不可用)时抛 ``RuntimeError``,
        由 :func:`main` 判红 —— 不能把「查不到」当成「没有文件」。
    """
    base = ROOT if root is None else root
    completed = subprocess.run(
        ["git", "ls-files", "*.sh"],
        cwd=str(base),
        capture_output=True,
        text=True,
    )
    if completed.returncode != 0:
        detail = (completed.stderr or "").strip() or f"退出码 {completed.returncode}"
        raise RuntimeError(f"git ls-files '*.sh' 失败:{detail}")
    files = [line.strip() for line in completed.stdout.splitlines() if line.strip()]
    return sorted(files, key=lambda value: value.encode("utf-8"))


def lint_files(mode: str, files: list[str], root: Path | None = None) -> list[str]:
    """对每个文件运行对应检查,返回失败的文件列表。

    参数说明:
        mode: ``syntax``(``bash -n``)或 ``shellcheck``(``shellcheck -S error``)。
        files: 仓库相对路径列表。
        root: 仓库根目录(自测传临时目录);``None`` 表示用模块级 :data:`ROOT`。

    返回参数:
        失败文件的仓库相对路径列表(保持传入顺序);空列表表示全部通过。

    使用示例:
        ``failed = lint_files("syntax", discover())``

    备注信息:
        传**仓库相对路径**而不是绝对路径:Windows 检出上绝对路径 ``D:\\...`` 到了
        WSL bash 反斜杠会被吃掉;相对路径配合 ``cwd`` 两边都能解析。
        每个失败文件都打一条 ``::error file=<path>::`` 注解,并转出工具原始输出。
    """
    base = ROOT if root is None else root
    prefix = COMMANDS[mode]
    label = FAILURE_LABELS[mode]
    failed: list[str] = []
    for relative in files:
        completed = subprocess.run(
            [*prefix, relative],
            cwd=str(base),
            capture_output=True,
            text=True,
        )
        if completed.returncode == 0:
            continue
        failed.append(relative)
        print(f"::error file={relative}::{label}", file=sys.stderr)
        for stream in (completed.stdout, completed.stderr):
            if stream and stream.strip():
                print(stream.rstrip(), file=sys.stderr)
    return failed


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    参数说明:
        argv: 参数列表;``None`` 表示读 ``sys.argv[1:]``。

    返回参数:
        进程退出码:``0`` 全部通过;``1`` 有失败 / 零命中 / git 不可用;
        ``127`` 缺少外部工具。

    使用示例:
        ``sys.exit(main())``

    备注信息:
        ``shellcheck`` 模式执行前先查 ``shutil.which``,避免一整套「命令找不到」
        被误报成语法问题;``run_gates.py`` 的 ``requires`` 判定是同一口径的第一层。
    """
    parser = argparse.ArgumentParser(description="对仓库内 .sh 跑语法 / shellcheck 门禁")
    parser.add_argument("mode", choices=tuple(COMMANDS), help="syntax = bash -n;shellcheck = shellcheck -S error")
    args = parser.parse_args(argv)

    try:
        files = discover()
    except (OSError, RuntimeError) as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    if not files:
        print("::error::git ls-files '*.sh' 零命中 —— fail-closed", file=sys.stderr)
        return 1

    tool = COMMANDS[args.mode][0]
    if shutil.which(tool) is None:
        print(
            f"::error::缺少外部工具:{tool}(安装:sudo apt-get install -y {tool})",
            file=sys.stderr,
        )
        return EXIT_MISSING_TOOL

    failed = lint_files(args.mode, files)
    print(f"shell lint({args.mode}):{len(files)} 个 .sh,失败 {len(failed)} 个")
    if failed:
        print(f"失败的脚本:{', '.join(failed)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
