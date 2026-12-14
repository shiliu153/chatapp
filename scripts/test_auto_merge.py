#!/usr/bin/env python3
"""``.github/workflows/auto-merge.yml`` 的「合并绑定已审头提交」门禁(报告 S7 §2)。

为什么要有它
------------
旧版自动合并只带 PR 编号与合并方式:它先读一次 checks(读到全绿),再发一次合并请求,
两次之间如果有人 push / force-push,合进去的是**没审过的树**。修法是把读筛选条件那一次拿到
的 ``headRefOid`` 当 ``sha`` 参数带给合并 API —— GitHub 在它与当前头不一致时回 **409**,
于是「审的是 A、合的是 A」由 API 机械保证,不再是纪律。

这条门禁守的是**判据本身**。workflow 是 YAML 里的 bash,没有类型、没有单测,三个方向都会
静默坏掉:

- **漏报**:删掉 ``-f sha=``、把 ``headRefOid`` 从 ``--json`` 里去掉、把「读筛选条件那次」
  改成「合并前再查一次」、把 409 分支的 ``continue`` 改成 ``break``(放弃整轮)——
  每一种都让绑定悄悄消失,而日志全绿;
- **误报**:换成 ``-F sha=``、换个变量名、``--json`` 字段顺序变了、多写几条注释就判红 ——
  人只能把门禁关掉,门禁也就没了;
- **自己坏掉**:workflow 读不到、注册表读不到时必须退出码 **2**(执行器故障),
  不能冒充「合规」(0)或「门禁红」(1),否则人会去修错的东西。

判定口径(全部机械,纯标准库,秒级)
--------------------------------
1. 合并调用里必须有 ``sha=<变量>``,且该变量**只赋值一次**;
2. 那次赋值必须是从 ``gh pr view --json ...`` 的同一个响应里取 ``.headRefOid``
   (赋值语句里出现 ``gh`` 就是「合并前再查一次」= 没绑定);
3. 提供响应的那次 ``gh pr view`` 的 ``--json`` 列表里必须有 ``headRefOid``;
4. 三处顺序必须是「读筛选条件 → 取 headRefOid → 合并」;
5. 合并失败分支必须认 ``409``、记「跳过:头提交已变」并 ``continue``(不许 ``break``);
6. 审计评论与 dry-run 那一行都必须打印被绑定的 SHA 前缀。

用法::

    python scripts/test_auto_merge.py --check     # 判当前 workflow(门禁本体)
    python -m unittest scripts.test_auto_merge -v # 判判定器(含「删掉 -f sha= 必须红」)
"""

from __future__ import annotations

import argparse
import contextlib
import io
import re
import sys
import tempfile
import tomllib
import unittest
from dataclasses import dataclass, field
from pathlib import Path

#: 仓库根(本文件在 ``scripts/`` 下)。
ROOT = Path(__file__).resolve().parent.parent
#: 被检查的 workflow。
DEFAULT_WORKFLOW = ROOT / ".github" / "workflows" / "auto-merge.yml"
#: 门禁注册表(门禁自己有没有人跑,也在这里判)。
DEFAULT_REGISTRY = ROOT / "scripts" / "gates.toml"

#: 判据本体在注册表里的 id。
GATE_CHECK_ID = "contract-auto-merge-binding"
#: 自测的注册位置(2026-12-14 流程精简批次 1):不再单独占一个 ``[[gate]]``,
#: 而是走发现制入口 —— 本文件按 ``scripts/test_*.py`` 命名,自动被它的 discover 收进组。
#: 这样「自测有没有人跑」仍被判定,但新增自测不必再改注册表。
GATE_SELFTEST_ID = "contract-selftests"
#: 两条门禁的期望命令(逐字)。
GATE_CHECK_COMMAND = "python scripts/test_auto_merge.py --check"
GATE_SELFTEST_COMMAND = "python -m unittest discover -s scripts -t . -p 'test_*.py' -v"
#: 门禁归属的轨。
EXPECTED_SCOPE = "contract"

EXIT_OK = 0
EXIT_PROBLEM = 1
EXIT_TOOLING = 2

#: 合并调用的端点标记。
MERGE_ENDPOINT = "/merge"
#: 绑定用的字段名(GitHub API 的 ``sha`` 参数)。
SHA_PARAM = "sha"
#: 头提交字段。
HEAD_FIELD = "headRefOid"
#: 409 在 ``gh`` 的错误输出里以 ``(HTTP 409)`` 形式出现。
CONFLICT_MARK = "409"


@dataclass(frozen=True)
class Command:
    """一条**逻辑命令**:反斜杠续行已拼好,注释行已剔除。

    Attributes:
        text: 拼接后的命令文本(行内多余空白折成一个空格)。
        line: 该命令起始的物理行号(1 起),用于判三处顺序。
        indent: 起始行的缩进宽度,用于找 ``if`` 块对应的 ``fi``。
    """

    text: str
    line: int
    indent: int


@dataclass
class Report:
    """一次检查的结果。

    Attributes:
        problems: workflow 本身的违例(空 = 绑定还在)。
        gate_problems: 门禁注册表的违例(门禁没人跑 = 白写)。
        sha_var: 判定出的「绑定用变量」名(便于排障;判不出来时是空串)。
    """

    problems: list[str] = field(default_factory=list)
    gate_problems: list[str] = field(default_factory=list)
    sha_var: str = ""

    def render(self) -> str:
        """把两组问题拼成一段可打印的文本。

        返回参数:
            每行一个 ``- …``;没有问题返回空串。

        使用示例:
            ``print(report.render())``

        备注信息:
            ``problems`` 与 ``gate_problems`` 用不同的前缀区分,免得修错地方。
        """
        lines = [f"- workflow:{item}" for item in self.problems]
        lines += [f"- 注册表:{item}" for item in self.gate_problems]
        return "\n".join(lines)


def logical_commands(text: str) -> list[Command]:
    """把 workflow 里那段 bash 切成逻辑命令(续行拼好、注释行剔除)。

    参数说明:
        text: workflow 全文。

    返回参数:
        :class:`Command` 列表,顺序即出现顺序。

    使用示例:
        ``[cmd.text for cmd in logical_commands(Path(p).read_text())]``

    备注信息:
        只在**行尾**是反斜杠时续行;注释与空行不算命令(否则注释里写个 ``409``
        就能骗过判定)。多行 jq 过滤器会被拼成一行,判定只看子串,不受影响。
    """
    commands: list[Command] = []
    buffer: list[str] = []
    start_line = 0
    indent = 0
    for number, raw in enumerate(text.splitlines(), start=1):
        stripped = raw.strip()
        if not buffer:
            if not stripped or stripped.startswith("#"):
                continue
            start_line = number
            indent = len(raw) - len(raw.lstrip())
        if raw.rstrip().endswith("\\"):
            buffer.append(raw.rstrip()[:-1].strip())
            continue
        buffer.append(stripped)
        commands.append(Command(" ".join(buffer).strip(), start_line, indent))
        buffer = []
    if buffer:
        commands.append(Command(" ".join(buffer).strip(), start_line, indent))
    return commands


def _assignment_target(text: str) -> str:
    """取出命令开头的赋值目标(``if x=$(…)`` 与 ``x=$(…)`` 两种形态都认)。

    参数说明:
        text: 一条逻辑命令的文本。

    返回参数:
        变量名;这条命令不是赋值时返回空串。

    使用示例:
        ``_assignment_target('head_oid=$(echo "$json" | jq -r .headRefOid)')``

    备注信息:
        ``local x=…`` / ``export x=…`` 也认 —— 只是包一层前缀。
    """
    match = re.match(
        r"^(?:if\s+|elif\s+|local\s+|export\s+|declare\s+)?([A-Za-z_][A-Za-z0-9_]*)=\$\(",
        text.strip(),
    )
    return match.group(1) if match else ""


def _json_fields(text: str) -> list[str]:
    """取出命令里 ``--json`` 后的字段列表。

    参数说明:
        text: 一条逻辑命令的文本。

    返回参数:
        字段名列表(去空白);没有 ``--json`` 时返回空列表。

    使用示例:
        ``"headRefOid" in _json_fields(cmd.text)``

    备注信息:
        兼容 ``--json a,b`` 与 ``--json=a,b`` 两种写法。
    """
    match = re.search(r"--json[=\s]+([^\s)]+)", text)
    if not match:
        return []
    return [part.strip() for part in match.group(1).split(",") if part.strip()]


def _sha_value(merge_text: str) -> str:
    """取出合并调用里 ``sha=`` 右侧的原文。

    参数说明:
        merge_text: 合并那条逻辑命令的文本。

    返回参数:
        ``sha=`` 之后的原文(不含引号);没有 ``sha=`` 时返回空串。

    使用示例:
        ``_sha_value('-f sha="$head_oid" -f merge_method=squash')``

    备注信息:
        ``-f`` / ``-F`` / ``--field`` / ``--raw-field`` 都走同一个 ``sha=`` 形态,
        所以只按 ``sha=`` 找。
    """
    match = re.search(
        rf"(?<![A-Za-z0-9_-]){SHA_PARAM}=(?:[\"']([^\"']+)[\"']|([^\s\"']+))",
        merge_text,
    )
    if not match:
        return ""
    return match.group(1) or match.group(2)


def _var_reference(value: str) -> str:
    """把 ``$head_oid`` / ``${head_oid}`` 解成变量名。

    参数说明:
        value: ``sha=`` 右侧的原文。

    返回参数:
        变量名;不是「单个变量」时返回空串(字面量、内联命令都算不是)。

    使用示例:
        ``_var_reference('${head_oid}')``

    备注信息:
        内联 ``$(gh pr view …)`` 必然解不出变量名 —— 那正是「合并前再查一次」,
        调用方会把它单独报成违例。
    """
    match = re.fullmatch(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", value)
    return match.group(1) if match else ""


def _region(commands: list[Command], index: int) -> list[Command]:
    """取「从这条命令起到同缩进的 ``fi``」这一段(含两端)。

    参数说明:
        commands: 全部逻辑命令。
        index: 起始命令的下标(合并调用)。

    返回参数:
        该 ``if`` 块内的命令(找不到 ``fi`` 时给到末尾)。

    使用示例:
        ``_region(commands, merge_index)``

    备注信息:
        按缩进配对而不是按 ``if``/``fi`` 计数:这段 bash 里 ``elif`` / ``else``
        与 ``if`` 同缩进,``fi`` 也同缩进,缩进即边界。
    """
    start = commands[index]
    for cursor in range(index + 1, len(commands)):
        current = commands[cursor]
        if current.indent == start.indent and current.text.startswith("fi"):
            return commands[index : cursor + 1]
    return commands[index:]


def analyse(text: str) -> Report:
    """判定一段 workflow 文本有没有守住「合并绑定已审头提交」。

    参数说明:
        text: workflow 全文。

    返回参数:
        :class:`Report`(``problems`` 为空即合规)。

    使用示例:
        ``analyse(Path("auto-merge.yml").read_text(encoding="utf-8"))``

    备注信息:
        纯文本判定,不起容器、不联网、不读 git。判不出来时给**具体**原因
        (缺哪一条、顺序错在哪),不写「未通过」这种没法修的话。
    """
    report = Report()
    commands = logical_commands(text)

    merges = [
        (index, cmd)
        for index, cmd in enumerate(commands)
        if MERGE_ENDPOINT in cmd.text and "gh api" in cmd.text
    ]
    if not merges:
        report.problems.append(f"找不到合并调用(gh api …{MERGE_ENDPOINT})")
        return report
    if len(merges) > 1:
        lines = "、".join(str(cmd.line) for _, cmd in merges)
        report.problems.append(f"合并调用不止一处(第 {lines} 行),绑定无从判定")
        return report

    merge_index, merge = merges[0]
    if not re.search(r"(?:-X|--method)\s+PUT|(?:-X|--method)=PUT", merge.text):
        report.problems.append("合并调用不是 PUT(端点写错则绑定无从谈起)")

    sha_raw = _sha_value(merge.text)
    if not sha_raw:
        report.problems.append(
            f"合并调用没有 `{SHA_PARAM}=`:没绑定头提交,"
            "「审的是 A、合的是 B」的空窗又回来了"
        )
        return report
    if "$(" in sha_raw or "`" in sha_raw:
        report.problems.append(
            f"合并调用里的 `{SHA_PARAM}=` 是内联命令:等于合并前再查一次,没绑定"
        )
        return report
    sha_var = _var_reference(sha_raw)
    if not sha_var:
        report.problems.append(
            f"合并调用里的 `{SHA_PARAM}=` 不是变量({sha_raw}):读到的头提交没被固定下来"
        )
        return report
    report.sha_var = sha_var

    # 头提交必须来自「读筛选条件那一次」的响应,且只赋值一次。
    assignments = [
        cmd
        for cmd in commands
        if _assignment_target(cmd.text) == sha_var
    ]
    if not assignments:
        report.problems.append(f"`{sha_var}` 没有赋值 —— 合并参数里引用了一个凭空变出来的变量")
        return report
    if len(assignments) > 1:
        lines = "、".join(str(cmd.line) for cmd in assignments)
        report.problems.append(
            f"`{sha_var}` 被赋值 {len(assignments)} 次(第 {lines} 行):"
            "合并前再查一次等于没绑定,只许在读筛选条件那一次取"
        )
    capture = assignments[0]
    if re.search(r"(?<![\w/])gh\s", capture.text):
        report.problems.append(
            f"`{sha_var}` 是从另一次 gh 调用取的(第 {capture.line} 行):"
            "必须是读筛选条件那次响应的同一个字段,不能二次查询"
        )
    if HEAD_FIELD not in capture.text:
        report.problems.append(
            f"`{sha_var}` 的赋值里没有 `.{HEAD_FIELD}`(第 {capture.line} 行)"
        )

    sources = re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", capture.text)
    read = None
    for cmd in commands:
        if "gh pr view" not in cmd.text or not _json_fields(cmd.text):
            continue
        if _assignment_target(cmd.text) in sources:
            read = cmd
            break
    if read is None:
        report.problems.append(
            f"找不到为 `{sha_var}` 提供字段的 `gh pr view --json …` 调用"
            "(头提交必须来自筛选条件那一次的响应)"
        )
    else:
        if HEAD_FIELD not in _json_fields(read.text):
            report.problems.append(
                f"读筛选条件那一次(第 {read.line} 行)的 `--json` 列表里没有 `{HEAD_FIELD}`"
            )
        if not read.line < capture.line < merge.line:
            report.problems.append(
                f"顺序不对:`gh pr view`({read.line}) → 取 {HEAD_FIELD}({capture.line}) → "
                f"合并({merge.line}) 必须依次排列"
            )

    # 409:记跳过、继续下一个 PR(不是放弃整轮)。
    branch = _region(commands, merge_index)
    branch_text = " ".join(cmd.text for cmd in branch)
    if not (CONFLICT_MARK in branch_text and "grep" in branch_text):
        report.problems.append(
            f"合并失败分支没有认 {CONFLICT_MARK}:头变了只会记一句泛泛的失败,下轮照样撞"
        )
    if "头提交已变" not in branch_text or "跳过" not in branch_text:
        report.problems.append(
            "合并失败分支没有记「跳过:头提交已变(读时 X、现为 Y)」—— 事后对不上账"
        )
    if not any(cmd.text.strip() == "continue" for cmd in branch):
        report.problems.append(
            "合并失败分支没有 `continue`:409 只是这一条跳过,不是放弃整轮"
        )
    if any(
        cmd.text.strip() == "break" or cmd.text.strip().startswith("exit ")
        for cmd in branch
    ):
        report.problems.append(
            "合并失败分支里出现 `break` / `exit`:一条头变了就结束整轮扫描,后面的 PR 没人管"
        )

    # 审计评论与 dry-run 都要写 SHA(演练才看得出这条生效没有)。
    audit = [
        cmd
        for cmd in commands
        if "gh pr comment" in cmd.text
        and cmd.line < merge.line
        and re.search(rf"\$\{{?{sha_var}\b", cmd.text)
    ]
    if not audit:
        report.problems.append(
            f"合并前的审计评论没写被绑定的 `{sha_var}` 前缀:事后没法对账"
        )
    dry_run = [cmd for cmd in commands if "dry-run" in cmd.text and "row " in cmd.text]
    if not dry_run:
        report.problems.append("找不到 dry-run 分支(演练路径消失了)")
    for cmd in dry_run:
        if not re.search(rf"\$\{{?{sha_var}\b", cmd.text):
            report.problems.append(
                f"dry-run 分支(第 {cmd.line} 行)没有打印将绑定的 `{sha_var}`:演练看不出生效没有"
            )

    return report


def check_registry(path: Path = DEFAULT_REGISTRY) -> list[str]:
    """判定两条门禁是否按期望命令注册在 ``contract`` 轨。

    参数说明:
        path: 注册表路径(自测传临时文件)。

    返回参数:
        违例列表(空 = 注册正确)。读不出来时抛 :class:`RegistryBroken`。

    使用示例:
        ``check_registry()``

    备注信息:
        只看 ``id`` / ``scope`` / ``command`` 三样 —— 判据写在自己身上,
        没有任何东西会替你发现「门禁没被接进流水线」。
    """
    try:
        with path.open("rb") as handle:
            raw = tomllib.load(handle)
    except OSError as exc:
        raise RegistryBroken(f"读不到注册表 {path}:{exc}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise RegistryBroken(f"注册表不是合法 TOML {path}:{exc}") from exc

    entries = raw.get("gate")
    if not isinstance(entries, list) or not entries:
        raise RegistryBroken(f"{path} 里没有任何 [[gate]] 条目")

    problems: list[str] = []
    for gate_id, command in (
        (GATE_CHECK_ID, GATE_CHECK_COMMAND),
        (GATE_SELFTEST_ID, GATE_SELFTEST_COMMAND),
    ):
        matched = [
            entry
            for entry in entries
            if isinstance(entry, dict) and entry.get("id") == gate_id
        ]
        if not matched:
            problems.append(f"门禁 {gate_id} 没注册(判据没人跑 = 白写)")
            continue
        if len(matched) > 1:
            problems.append(f"门禁 {gate_id} 注册了 {len(matched)} 次")
            continue
        entry = matched[0]
        if entry.get("scope") != EXPECTED_SCOPE:
            problems.append(
                f"门禁 {gate_id} 的 scope 不是 {EXPECTED_SCOPE}"
                f"(现在 {entry.get('scope')!r}):它要随每个 PR 都跑"
            )
        if command not in str(entry.get("command", "")):
            problems.append(f"门禁 {gate_id} 的命令不含 `{command}`")
    return problems


class RegistryBroken(RuntimeError):
    """注册表读不出来 —— 属于门禁自己坏了(退出码 2),不是门禁红。"""


def inspect(
    workflow: Path = DEFAULT_WORKFLOW, registry: Path = DEFAULT_REGISTRY
) -> Report:
    """读 workflow 与注册表并判定(测试与 CLI 共用同一入口)。

    参数说明:
        workflow: workflow 文件路径。
        registry: 注册表路径。

    返回参数:
        :class:`Report`,``problems`` 与 ``gate_problems`` 都已填好。

    使用示例:
        ``inspect().problems``

    备注信息:
        workflow 读不到时抛 :class:`FileNotFoundError`(调用方按退出码 2 处理):
        「文件不见了」不能算合规。
    """
    report = analyse(workflow.read_text(encoding="utf-8"))
    report.gate_problems = check_registry(registry)
    return report


def main(argv: list[str] | None = None) -> int:
    """CLI 入口:判一次当前仓库的 workflow 与注册表。

    参数说明:
        argv: 命令行参数(缺省取 ``sys.argv[1:]``)。

    返回参数:
        退出码:0 合规 / 1 有违例 / 2 工具自己坏了。

    使用示例:
        ``sys.exit(main(["--check"]))``

    备注信息:
        退出码 2 与 1 必须分开:否则 workflow 被改名、注册表写坏时,
        人会去改一个其实没问题的判定器。
    """
    parser = argparse.ArgumentParser(
        description="判 .github/workflows/auto-merge.yml 有没有把合并绑定到已审头提交(S7 §2)"
    )
    parser.add_argument("--check", action="store_true", help="判定并打印结果(默认动作)")
    parser.add_argument("--workflow", type=Path, default=DEFAULT_WORKFLOW, help=argparse.SUPPRESS)
    parser.add_argument("--registry", type=Path, default=DEFAULT_REGISTRY, help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    try:
        report = inspect(args.workflow, args.registry)
    except RegistryBroken as exc:
        print(f"::error::{exc}")
        return EXIT_TOOLING
    except OSError as exc:
        print(f"::error::读不到 workflow {args.workflow}:{exc}")
        return EXIT_TOOLING

    if report.problems or report.gate_problems:
        print(report.render())
        return EXIT_PROBLEM
    print(
        "合规:合并调用绑定 `--json` 里读到的 headRefOid"
        f"(`{report.sha_var or 'sha'}`),409 记跳过并继续下一个 PR,评论与 dry-run 都写 SHA。"
    )
    return EXIT_OK


def _workflow_text() -> str:
    """真实 workflow 的原文。

    返回参数:
        ``.github/workflows/auto-merge.yml`` 的全文。

    使用示例:
        ``_workflow_text().replace("-f sha=", "")``

    备注信息:
        所有「改成坏的」用例都从**真文件**派生,不另养一份样本 —— 样本漂了,
        门禁就成了在测自己编的故事。
    """
    return DEFAULT_WORKFLOW.read_text(encoding="utf-8")


def _run_check(
    workflow: Path = DEFAULT_WORKFLOW, registry: Path = DEFAULT_REGISTRY
) -> tuple[int, str]:
    """跑一次 ``main()`` 并捕获输出。

    参数说明:
        workflow: workflow 路径。
        registry: 注册表路径。

    返回参数:
        二元组 ``(退出码, stdout)``。

    使用示例:
        ``_run_check(workflow=missing)[0]``

    备注信息:
        ``stderr`` 一起并进返回值,方便断言「工具自己出错」的原因。
    """
    stream = io.StringIO()
    argv = ["--check", "--workflow", str(workflow), "--registry", str(registry)]
    with contextlib.redirect_stdout(stream), contextlib.redirect_stderr(stream):
        code = main(argv)
    return code, stream.getvalue()


class BaselineTests(unittest.TestCase):
    """合规样本必须判绿 —— 否则「误报」那一半就是坏的。"""

    def test_repository_workflow_is_clean(self) -> None:
        report = analyse(_workflow_text())
        self.assertEqual(report.problems, [], report.render())
        self.assertEqual(report.sha_var, "head_oid")

    def test_repository_passes_check(self) -> None:
        report = inspect()
        self.assertEqual(report.problems, [], report.render())
        self.assertEqual(report.gate_problems, [], report.render())
        code, output = _run_check()
        self.assertEqual(code, EXIT_OK, output)
        self.assertIn("合规", output)


class MutationTests(unittest.TestCase):
    """「绑定被拿掉」的每一种写法都必须判红(漏报方向)。"""

    def mutated(self, old: str, new: str) -> Report:
        """把真文件里的一处改坏,再判一次。

        参数说明:
            old: 必须存在于真文件中的片段。
            new: 替换成什么(空串 = 删掉)。

        返回参数:
            改坏后的 :class:`Report`。

        使用示例:
            ``self.mutated('-f sha="$head_oid"', '')``

        备注信息:
            ``old`` 不在文件里时直接失败:样本被改动过却没同步用例,
            比门禁判绿更糟。
        """
        text = _workflow_text()
        self.assertIn(old, text, f"真文件里找不到样本片段,用例已过期:{old!r}")
        return analyse(text.replace(old, new, 1))

    def assert_red(self, report: Report, needle: str) -> None:
        """断言判红且原因点到了某件事。

        参数说明:
            report: 判定结果。
            needle: 期望出现在问题文本里的关键词。

        返回参数:
            无返回值。

        使用示例:
            ``self.assert_red(self.mutated(...), "没有 `sha=`")``

        备注信息:
            只断言「红了」不够:红在别的地方等于这条用例没钉住它想钉的东西。
        """
        self.assertTrue(report.problems, "本该判红却全绿")
        self.assertIn(needle, "\n".join(report.problems))

    def test_missing_sha_parameter_is_red(self) -> None:
        """§2 的核心:删掉 `-f sha=` 必须红。"""
        report = self.mutated('-f sha="$head_oid" \\\n', "")
        self.assert_red(report, "没有 `sha=`")

    def test_missing_head_field_in_json_is_red(self) -> None:
        report = self.mutated(",headRefName,headRefOid)", ",headRefName)")
        self.assert_red(report, "没有 `headRefOid`")

    def test_requery_instead_of_same_read_is_red(self) -> None:
        """「合并前再查一次」等于没绑定。"""
        report = self.mutated(
            'head_oid=$(echo "$json" | jq -r .headRefOid)',
            'head_oid=$(gh pr view "$pr" --repo "$REPO" --json headRefOid --jq .headRefOid)',
        )
        self.assert_red(report, "另一次 gh 调用")

    def test_second_fetch_before_merge_is_red(self) -> None:
        report = self.mutated(
            "            title=$(echo \"$json\" | jq -r .title)",
            '            head_oid=$(gh pr view "$pr" --repo "$REPO" --json headRefOid '
            '--jq .headRefOid)\n            title=$(echo "$json" | jq -r .title)',
        )
        self.assert_red(report, "被赋值 2 次")

    def test_inline_query_in_sha_parameter_is_red(self) -> None:
        report = self.mutated(
            '-f sha="$head_oid"',
            '-f sha="$(gh pr view "$pr" --repo "$REPO" --json headRefOid --jq .headRefOid)"',
        )
        self.assert_red(report, "内联命令")

    def test_literal_sha_is_red(self) -> None:
        report = self.mutated(
            '-f sha="$head_oid"',
            '-f sha="0000000000000000000000000000000000000000"',
        )
        self.assert_red(report, "不是变量")

    def test_break_instead_of_continue_is_red(self) -> None:
        """409 是「这一条跳过」,不是放弃整轮。"""
        report = self.mutated('下轮重试"\n              continue', '下轮重试"\n              break')
        self.assert_red(report, "`break` / `exit`")

    def test_missing_conflict_detection_is_red(self) -> None:
        report = self.mutated("grep -q 'HTTP 409'", "grep -q 'HTTP 500'")
        self.assert_red(report, "没有认 409")

    def test_missing_skip_reason_is_red(self) -> None:
        report = self.mutated(
            'row "$pr" "跳过" "头提交已变(读时 ${head_oid:0:8}、现为 ${now_oid:0:8}),下轮重试"',
            'row "$pr" "跳过" "合并失败,下轮重试"',
        )
        self.assert_red(report, "跳过:头提交已变")

    def test_merge_without_endpoint_is_red(self) -> None:
        report = self.mutated(
            '"repos/$REPO/pulls/$pr/merge"', '"repos/$REPO/pulls/$pr/update-branch"'
        )
        self.assert_red(report, "找不到合并调用")

    def test_dry_run_without_sha_is_red(self) -> None:
        report = self.mutated(
            '"白名单命中 · checks 全绿 · 绑定头提交 ${head_oid:0:8}"',
            '"白名单命中 · checks 全绿"',
        )
        self.assert_red(report, "dry-run 分支")

    def test_comment_without_sha_is_red(self) -> None:
        report = self.mutated('"$WL_REGEX" "${head_oid:0:8}" "$BASE"', '"$WL_REGEX" "$BASE"')
        self.assert_red(report, "审计评论")


class StricterTests(unittest.TestCase):
    """「加严」与等价改写不算违规(误报方向)。"""

    def mutated(self, old: str, new: str) -> Report:
        """等价改写后再判一次。

        参数说明:
            old: 真文件里的片段。
            new: 改写成什么。

        返回参数:
            改写后的 :class:`Report`。

        使用示例:
            ``self.mutated("-f sha=", "-F sha=")``

        备注信息:
            这些改写都不改变语义,判红就说明判定器认的是**格式**而不是**行为**。
        """
        text = _workflow_text()
        self.assertIn(old, text, f"真文件里找不到样本片段,用例已过期:{old!r}")
        report = analyse(text.replace(old, new))
        self.assertEqual(report.problems, [], report.render())
        return report

    def test_renamed_variable_is_accepted(self) -> None:
        report = self.mutated("head_oid", "pinned_oid")
        self.assertEqual(report.sha_var, "pinned_oid")

    def test_uppercase_field_flag_is_accepted(self) -> None:
        self.mutated("-f sha=", "-F sha=")

    def test_long_field_flag_is_accepted(self) -> None:
        self.mutated("-f sha=", "--field sha=")

    def test_json_field_order_is_accepted(self) -> None:
        self.mutated(",headRefName,headRefOid)", ",headRefOid,headRefName)")

    def test_braced_variable_is_accepted(self) -> None:
        self.mutated(
            'head_oid=$(echo "$json" | jq -r .headRefOid)',
            'head_oid=$(echo "${json}" | jq -r \'.headRefOid\')',
        )

    def test_comment_mentioning_409_and_dry_run_is_ignored(self) -> None:
        """注释里写 409 / dry-run 不能充当判据,也不能变成误报。"""
        text = _workflow_text().replace(
            "            title=$(echo \"$json\" | jq -r .title)",
            "            # 注:409 与 dry-run 的说明写在这里不算数\n"
            "            title=$(echo \"$json\" | jq -r .title)",
            1,
        )
        self.assertEqual(analyse(text).problems, [])


class ToolingTests(unittest.TestCase):
    """判据或输入读不出来时必须退出码 2,不许伪装成绿。"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def registry(self, text: str) -> Path:
        """写一份临时注册表。

        参数说明:
            text: 注册表的 TOML 文本。

        返回参数:
            写入的路径。

        使用示例:
            ``self.registry(VALID_REGISTRY)``

        备注信息:
            只给自测用,不落仓库。
        """
        path = self.root / "gates.toml"
        path.write_text(text, encoding="utf-8")
        return path

    def test_missing_workflow_is_tooling_error(self) -> None:
        code, output = _run_check(workflow=self.root / "nope.yml")
        self.assertEqual(code, EXIT_TOOLING, output)

    def test_broken_registry_is_tooling_error(self) -> None:
        broken = self.registry("[gate]\nid = 1\n")
        code, output = _run_check(registry=broken)
        self.assertEqual(code, EXIT_TOOLING, output)


class RegistrationTests(unittest.TestCase):
    """门禁注册也要在:守卫自己没人跑,就白写了。"""

    #: 一份最小的合法注册表(两条门禁都在)。
    VALID_REGISTRY = f"""\
[[gate]]
id = "{GATE_CHECK_ID}"
scope = "contract"
kind = "python"
command = "{GATE_CHECK_COMMAND}"
reason = "判据本体"

[[gate]]
id = "{GATE_SELFTEST_ID}"
scope = "contract"
kind = "python"
command = "{GATE_SELFTEST_COMMAND}"
reason = "自测"
"""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.path = Path(self._tmp.name) / "gates.toml"
        self.path.write_text(self.VALID_REGISTRY, encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def rewrite(self, old: str, new: str) -> None:
        """改写临时注册表的一处。

        参数说明:
            old: 原片段。
            new: 新片段。

        返回参数:
            无返回值。

        使用示例:
            ``self.rewrite('scope = "contract"', 'scope = "web"')``

        备注信息:
            每次从干净的样本重写,用例之间互不污染。
        """
        self.path.write_text(self.VALID_REGISTRY.replace(old, new), encoding="utf-8")

    def test_current_registry_registers_both_gates(self) -> None:
        self.assertEqual(check_registry(), [])

    def test_missing_gate_is_reported(self) -> None:
        self.rewrite(f'id = "{GATE_SELFTEST_ID}"', 'id = "contract-auto-merge-other"')
        self.assertIn("没注册", "\n".join(check_registry(self.path)))

    def test_wrong_scope_is_reported(self) -> None:
        self.rewrite('scope = "contract"', 'scope = "web"')
        self.assertIn("scope 不是 contract", "\n".join(check_registry(self.path)))

    def test_wrong_command_is_reported(self) -> None:
        self.rewrite(GATE_CHECK_COMMAND, "python scripts/test_auto_merge.py")
        self.assertIn("命令不含", "\n".join(check_registry(self.path)))

    def test_broken_registry_is_tooling_error(self) -> None:
        self.path.write_text("[gate]\nid = 1\n", encoding="utf-8")
        with self.assertRaises(RegistryBroken):
            check_registry(self.path)


if __name__ == "__main__":
    sys.exit(main())
