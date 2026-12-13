"""部署闸门:确认「要上线的那个 SHA」真的来自默认分支、且**这次改动必跑的轨**全绿。

为什么需要它
------------
``README.md`` §8 与 ``docs/ops/release.md`` 都写着「部署只认 ``origin/main`` 的 SHA」,
但那是**人的纪律**:2026-11-11 的 1.0.13 就是在 ``main`` 的 web 轨已经红着的情况下
完成上线的(P0 审计记录)。纪律没有机械执行 = 没有纪律。

这个脚本把那条纪律变成一条命令:部署前跑一次,不过就别上。

它查四件事
----------
1. 目标 SHA 是 ``origin/<默认分支>`` 的**祖先或相等**(禁止拿未合并提交上线);
2. 该 SHA 上**至少有 1 个 check run**(paths 过滤会把不相关的轨整个跳过 ——
   「没有 check」不等于「CI 绿」);
3. **这次改动必跑的那几条轨真的跑了而且绿**(S7 §3,2026-12-12 起):
   ``contract`` 恒为必跑,其余栈按改动面判定;必跑轨 ``skipped`` / ``neutral`` /
   整条缺失都算**不通过**。此前只要求「返回的 check 都在允许结论里」,于是必跑轨被
   ``skipped``、只剩一条无关 check 全绿也能过 —— 覆盖身份不成立(见
   ``docs/reports/2026-12-10-code-security-architecture-review.md`` §S7)。
4. 任何一条 check 的结论不在 ``OK_CONCLUSIONS`` 里(``failure`` / ``cancelled`` /
   ``timed_out`` / ``stale`` …)⇒ 不通过,**与必不必跑无关**。

必跑集合从哪来
--------------
不另写一份「哪个文件属于哪条栈」的映射 —— 那是 ``scripts/ci-scope.sh`` 的 owner
(``docs/standards/sources-of-truth.md`` §2.3)。做法:

1. 用 GitHub compare API 取「父提交 → 目标 SHA」的改动文件清单;
2. 逐栈跑 ``FILES_FROM=<清单文件> bash scripts/ci-scope.sh <stack>``(离线用法,不联网),
   问它「这次该不该跑」;
3. ``run=true`` 的栈 + ``contract`` = 必跑集合,再拿它逐条核对 check run。

名字对得上靠两件事:``ci-scope.sh`` 的栈名与本文件的 ``STACK_CHECKS`` 一一对应(自测里
解析它的用法行);``STACK_CHECKS`` 的值 = check run 的 ``name`` = 对应 job 的 ``name:``
= ruleset 的 required context(``scripts/apply_ruleset.py``),自测里三方对撞。

fail-closed
-----------
拿不到改动面(目标提交没有父提交 / compare API 报错 / 文件数打到 API 的 300 上限)⇒
按「全部栈必跑」判,并在输出里写明「按最严口径」。判定器自己坏掉时**宁可误拒**(人看一眼),
不要误放(红着的树上了线)。

用法::

    python scripts/deploy_gate.py                 # 查 origin/main 的 HEAD
    python scripts/deploy_gate.py --sha e7456f6   # 查指定提交(部署脚本里用)
    python scripts/deploy_gate.py --offline       # 只做 git 侧校验,不查 GitHub

退出码:0 通过;1 不通过(原因逐条打印);2 用法/环境错误。

仓库名 / API 基址 / token 文件与解析逻辑住在 ``scripts/lib/repo.py``(2026-11-14 治理第 5 节:
这四个 GitHub 常量以前在四个脚本里各抄一份,见 ``sources-of-truth.md`` §4 C7)。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Iterable

# `python scripts/deploy_gate.py` 时 sys.path[0] 是 scripts/,显式把仓库根放进去,
# 这样 `from scripts.lib import repo` 在直接跑与 unittest 两种方式下都成立(见 lib/__init__.py)。
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from scripts.lib import repo as lib_repo  # noqa: E402  (必须在 sys.path 修好之后)

REPO_ROOT = Path(__file__).resolve().parent.parent
#: 「不判红」的结论集合。``skipped`` 是 GitHub 在 job 级 if 跳过时给的值,
#: 「该跳过」时它是正常结论 —— 但它**不能**证明这一轨验过,所以必跑轨另有一套更严的判据
#: (:data:`REQUIRED_OK`)。这个集合与 ``scripts/l4_intake.py::RED_CONCLUSIONS`` 互补
#: (同一字段两个方向),由 ``scripts/test_l4_intake.py`` 对撞。
OK_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
#: 必跑轨只认这个结论。``skipped`` / ``neutral`` 说明这一轨**实际没验** ——
#: GitHub required check 的「skipped 也算满足」只在「该跳过」时才成立,而必跑轨本来就不该跳过。
REQUIRED_OK = frozenset({"success"})
#: 恒为必跑的 check:``contract`` 是唯一对所有 PR 都触发的轨(秒级,全跑不心疼)。
ALWAYS_REQUIRED = ("contract",)
#: ``scripts/ci-scope.sh`` 支持的栈 → 该栈在 check run 列表里的**名字**。
#: 名字 = 对应 job 的 ``name:``(``backend.yml`` / ``web.yml`` 已显式命名),
#: 也就是 ruleset 的 required context;``test_check_names_are_registered_contexts`` 守着三方一致。
STACK_CHECKS = {
    "backend": "backend",
    "web": "web",
}
#: compare API 一次最多返回这么多文件;打满就说明「看不全」,不能拿它当完整改动面。
MAX_COMPARE_FILES = 300


class GateError(Exception):
    """无法完成校验(用法错 / 网络错 / 拿不到 token);由 main 转成退出码 2。"""


def git(repo: Path, *args: str, check: bool = True) -> str:
    """在仓库里跑一条 git 命令。

    Args:
        repo: 仓库根目录。
        *args: 传给 git 的参数。
        check: 为 True 时非零退出抛 :class:`GateError`。

    Returns:
        标准输出(去空白);``check=False`` 且失败时返回空串。
    """
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if completed.returncode != 0:
        if check:
            raise GateError(
                f"git {' '.join(args)} 失败:{completed.stderr.strip() or completed.stdout.strip()}"
            )
        return ""
    return completed.stdout.strip()


def resolve_target_sha(repo: Path, branch: str, sha: str | None) -> str:
    """确定要校验的目标 SHA。

    Args:
        repo: 仓库根目录。
        branch: 默认分支名(如 ``main``)。
        sha: 显式指定的提交;``None`` 表示用 ``origin/<branch>``。

    Returns:
        完整 SHA。

    Raises:
        GateError: 拿不到目标 ref。
    """
    if sha:
        full = git(repo, "rev-parse", "--verify", f"{sha}^{{commit}}", check=False)
        if not full:
            raise GateError(f"找不到提交 {sha}")
        return full
    full = git(repo, "rev-parse", "--verify", f"refs/remotes/origin/{branch}", check=False)
    if not full:
        raise GateError(f"拿不到 origin/{branch} —— 先 git fetch origin")
    return full


def is_ancestor(repo: Path, sha: str, branch: str) -> bool:
    """判断 ``sha`` 是否属于 ``origin/<branch>`` 的历史。

    Args:
        repo: 仓库根目录。
        sha: 目标提交。
        branch: 默认分支名。

    Returns:
        True 表示是祖先或相等(可以部署)。
    """
    completed = subprocess.run(
        ["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, f"origin/{branch}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return completed.returncode == 0


def parent_commit(repo: Path, sha: str) -> str | None:
    """取改动面的左端:目标提交的第一个父提交。

    Args:
        repo: 仓库根目录。
        sha: 目标提交。

    Returns:
        父提交 SHA;根提交(没有父提交)或查不到时返回 ``None`` —— 调用方按 fail-closed 处理。
    """
    out = git(repo, "rev-list", "--parents", "-n", "1", sha, check=False)
    if not out:
        return None
    parts = out.split()
    return parts[1] if len(parts) > 1 else None


def read_token() -> str:
    """按优先级取 GitHub token(环境变量优先,其次 DSH 的 token 文件)。

    Returns:
        PAT 字符串。

    Raises:
        GateError: 两处都没有。
    """
    try:
        return lib_repo.resolve_token()
    except lib_repo.TokenError as error:
        raise GateError(f"{error};只想做 git 侧校验可加 --offline") from error


def request_json(url: str, token: str) -> dict:
    """对 GitHub REST 发一次 GET 并解析 JSON(网络抖动重试,判据不变)。

    只对**网络层**失败(TLS/连接被掐断、超时)与 5xx 重试:这类失败与「这次改动动了什么」
    无关。重试完仍失败照样抛 :class:`GateError`,调用方仍按 fail-closed 处理 —— 重试是为了
    少一次无意义的误拒,不是把判据放宽。

    Args:
        url: 完整 URL。
        token: GitHub PAT。

    Returns:
        解析后的响应体。

    Raises:
        GateError: 重试后仍失败(网络错误 / 5xx / 4xx / 响应不是 JSON)。
    """
    attempts = 3
    for attempt in range(1, attempts + 1):
        request = urllib.request.Request(url)
        request.add_header("Authorization", f"Bearer {token}")
        request.add_header("Accept", "application/vnd.github+json")
        request.add_header("X-GitHub-Api-Version", "2022-11-28")
        request.add_header("User-Agent", "chatapp-deploy-gate")
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as error:
            if error.code < 500 or attempt == attempts:
                raise GateError(f"请求 {url} 失败:HTTP {error.code}") from error
        except ValueError as error:
            raise GateError(f"请求 {url} 的响应不是 JSON:{error}") from error
        except (urllib.error.URLError, OSError) as error:
            # SSL 的 EOF 在 urllib 里走 OSError,连接被掐断走 URLError,两种一起重试。
            if attempt == attempts:
                reason = getattr(error, "reason", error)
                raise GateError(f"请求 {url} 失败:{reason}") from error
        time.sleep(1.5 * attempt)
    raise GateError(f"请求 {url} 失败:重试 {attempts} 次仍不成功")


def fetch_check_runs(repo_slug: str, sha: str, token: str) -> list[dict]:
    """拉取某个提交上的全部 check run(自动翻页)。

    Args:
        repo_slug: ``owner/name``。
        sha: 提交 SHA。
        token: GitHub PAT。

    Returns:
        check run 列表。

    Raises:
        GateError: 网络错误或非 2xx。
    """
    runs: list[dict] = []
    page = 1
    while True:
        url = (
            f"{lib_repo.API}/repos/{repo_slug}/commits/{urllib.parse.quote(sha)}/check-runs"
            f"?per_page=100&page={page}"
        )
        payload = request_json(url, token)
        batch = payload.get("check_runs") or []
        runs.extend(batch)
        if len(batch) < 100:
            return runs
        page += 1


def fetch_changed_files(repo_slug: str, base: str, sha: str, token: str) -> list[str] | None:
    """取「base → sha」的改动文件清单(GitHub compare API)。

    Args:
        repo_slug: ``owner/name``。
        base: 左端提交(通常是目标提交的父提交)。
        sha: 右端提交(要部署的那个 SHA)。
        token: GitHub PAT。

    Returns:
        文件名列表;``None`` 表示**拿不到或看不全**(网络错 / 非 2xx / 响应里没有 ``files`` /
        文件数打到 compare API 的上限)—— 调用方必须按 fail-closed 处理。
    """
    url = f"{lib_repo.API}/repos/{repo_slug}/compare/{base}...{sha}"
    try:
        payload = request_json(url, token)
    except GateError:
        return None
    files = payload.get("files")
    if not isinstance(files, list):
        return None
    names = [
        item["filename"] for item in files
        if isinstance(item, dict) and item.get("filename")
    ]
    if len(files) >= MAX_COMPARE_FILES:
        # 打到上限 = 看不全;「只看到 300 个」不能当「只有这 300 个」用。
        return None
    return names


def scope_runs(stack: str, files: list[str], repo_root: Path) -> bool:
    """问 ``scripts/ci-scope.sh``:这次改动该不该跑这条栈(离线用法,不联网)。

    Args:
        stack: ``ci-scope.sh`` 认的栈名(``backend`` / ``web``)。
        files: 改动文件清单。
        repo_root: 仓库根(用它定位 ``scripts/ci-scope.sh``)。

    Returns:
        True 表示该跑。脚本不存在 / 非零退出 / 输出不是 ``run=false`` ⇒ 一律 True(fail-closed):
        只有它**明确说**「不必跑」才算不必跑。
    """
    script = repo_root / "scripts" / "ci-scope.sh"
    if not script.exists():
        return True
    handle = tempfile.NamedTemporaryFile(
        "w", suffix=".txt", encoding="utf-8", delete=False,
    )
    try:
        with handle:
            # 空清单不能写成一行空行 —— ci-scope.sh 对「空文件」是 fail-closed(跑),
            # 对「一个空行」是「一个文件都匹配不上」(不跑),两者语义相反。
            if files:
                handle.write("\n".join(files) + "\n")
        env = {**os.environ, "FILES_FROM": handle.name}
        completed = subprocess.run(
            ["bash", str(script), stack],
            capture_output=True, text=True, encoding="utf-8", errors="replace", env=env,
        )
    finally:
        Path(handle.name).unlink(missing_ok=True)
    if completed.returncode != 0:
        return True
    return completed.stdout.strip() != "run=false"


def derive_required(files: list[str] | None, repo_root: Path = REPO_ROOT) -> tuple[list[str], list[str]]:
    """先算「这次改动必跑的 check」集合。

    Args:
        files: 改动文件清单;``None`` 或空列表表示拿不到改动面。
        repo_root: 仓库根(定位 ``scripts/ci-scope.sh``)。

    Returns:
        ``(必跑的 check 名字列表, 给人看的说明列表)``。``contract`` 恒在列表里;
        拿不到改动面时返回**全部栈** + 一条含「最严口径」的说明(fail-closed)。
    """
    names = list(ALWAYS_REQUIRED)
    if not files:
        names.extend(STACK_CHECKS.values())
        return names, [
            "取不到改动文件清单 —— 按最严口径判:全部栈都算必跑(宁可误拒,不要误放)",
        ]
    for stack, check in STACK_CHECKS.items():
        if scope_runs(stack, files, repo_root):
            names.append(check)
    return names, [f"改动面 {len(files)} 个文件;必跑:{'、'.join(names)}"]


def evaluate(check_runs: list[dict], required: Iterable[str]) -> list[str]:
    """判定 check run 集合是否允许部署(先看必跑集合,再逐条核对)。

    Args:
        check_runs: GitHub check-runs API 返回的 ``check_runs`` 列表。
        required: 这次改动**必跑**的 check 名字(``contract`` 恒在其中),
            来自 :func:`derive_required`。

    Returns:
        问题描述列表;空列表表示通过。
    """
    if not check_runs:
        return [
            "该提交上没有任何 check run —— 「没有 check」不等于「CI 绿」,"
            "可能是 paths 过滤把整条轨跳过了,或 workflow 没触发",
        ]
    required = set(required)
    problems: list[str] = []
    seen: set[str] = set()
    for run in check_runs:
        name = run.get("name") or "?"
        seen.add(name)
        status = run.get("status")
        conclusion = run.get("conclusion")
        if status != "completed":
            problems.append(f"{name}:尚未完成(status={status})")
            continue
        if conclusion not in OK_CONCLUSIONS:
            # 与必跑集合无关:红就是红。
            problems.append(f"{name}:结论是 {conclusion}")
            continue
        if name in required and conclusion not in REQUIRED_OK:
            reason = "被跳过" if conclusion == "skipped" else "没有真的跑"
            problems.append(f"{name} 必跑但{reason}(结论 {conclusion})")
    for name in sorted(required - seen):
        problems.append(f"{name} 必跑但没有出现在 check run 列表里 —— 这条轨这次根本没跑")
    return problems


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    Args:
        argv: 参数列表;``None`` 表示取 ``sys.argv[1:]``。

    Returns:
        0 通过;1 不通过;2 用法/环境错误。
    """
    parser = argparse.ArgumentParser(description="部署闸门:默认分支 + 必跑轨全绿")
    parser.add_argument("--repo", default=lib_repo.DEFAULT_REPO, help="owner/name")
    parser.add_argument("--branch", default="main", help="默认分支名,默认 main")
    parser.add_argument("--sha", help="要校验的提交;默认 origin/<branch>")
    parser.add_argument("--offline", action="store_true", help="只做 git 侧校验,不查 GitHub")
    parser.add_argument("--dir", type=Path, default=REPO_ROOT, help="仓库根,默认本仓库")
    args = parser.parse_args(argv)

    try:
        repo = args.dir.resolve()
        target = resolve_target_sha(repo, args.branch, args.sha)
        print(f"[deploy-gate] 目标提交 {target[:12]}(origin/{args.branch})")
        if not is_ancestor(repo, target, args.branch):
            print(
                f"[deploy-gate] 拒绝:{target[:12]} 不在 origin/{args.branch} 的历史里 —— "
                "只部署合并后的提交",
                file=sys.stderr,
            )
            return 1
        print(f"[deploy-gate] 属于 origin/{args.branch} ✓")
        if args.offline:
            print("[deploy-gate] --offline:跳过 GitHub check 校验(不能证明 CI 绿)")
            return 0
        token = read_token()
        base = parent_commit(repo, target)
        if base is None:
            print("[deploy-gate] 提示:目标提交没有父提交(根提交),取不到改动面")
        files = fetch_changed_files(args.repo, base, target, token) if base else None
        required, notes = derive_required(files, repo)
        for note in notes:
            print(f"[deploy-gate] {note}")
        print(f"[deploy-gate] 必跑 check:{'、'.join(required)}")
        problems = evaluate(fetch_check_runs(args.repo, target, token), required)
        if problems:
            print("[deploy-gate] 拒绝:CI 不是全绿", file=sys.stderr)
            for problem in problems:
                print(f"  - {problem}", file=sys.stderr)
            return 1
        print("[deploy-gate] 必跑轨全绿 ✓ 可以部署")
        print("[deploy-gate] 别忘了先记回滚点:旧 SHA / 旧镜像 tag / .env 备份")
        return 0
    except GateError as error:
        print(f"[deploy-gate] 错误:{error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
