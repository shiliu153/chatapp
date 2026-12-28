"""注释规范门禁:模块头与函数/类 docstring 的覆盖率检查。

判定规则见 docs/standards/python.md。本模块只依赖标准库,可直接命令行运行:

    python config/comment_coverage.py              # 全量检查(含 参数说明 小节)
    python config/comment_coverage.py --app im     # 只检查某个 app
    python config/comment_coverage.py --warnings   # 附带口语词提示(不拦截)
    python config/comment_coverage.py --structure  # 只查 参数说明 小节,不跑其余检查
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
import tokenize
from collections.abc import Iterator
from pathlib import Path

BACKEND_ROOT = Path(__file__).resolve().parents[1]
SKIP_DIRS = {"migrations", "__pycache__", ".venv", "venv"}

DECORATION_RE = re.compile("[\U0001F300-\U0001FAFF\u2600-\u27BF\uFE0F\u26A0]")
# 单字口语词仅在其前一字为「踩」时豁免 —— 「踩坑记录:docs/pitfalls/...」是规范模板要求的写法
CASUAL_RE = re.compile(r"(别用|别在|别把|别出|够用|我们|压根|悄悄|顺手|其实|干脆|偷懒|(?<!踩)坑)")
# Google 风格的小节标题已不再被接受:命中时报告要指向五小节写法,而不是泛泛说「缺少」
LEGACY_SECTION_RE = re.compile(r"^\s*(Args|Returns|Raises):\s*$", re.MULTILINE)

# unittest / Django 的测试生命周期钩子:由框架调用,不是对外 API
LIFECYCLE_NAMES = frozenset({"setUp", "tearDown", "setUpClass", "tearDownClass",
                             "setUpTestData", "asyncSetUp", "asyncTearDown"})

# 框架读取的声明式内部类:给 model+fields 这类配置写 docstring 只是样板
DECLARATIVE_CLASS_NAMES = frozenset({"Meta"})


def _is_exempt(node: ast.AST, inside_function: bool) -> bool:
    """判断节点是否豁免 docstring 要求(规则见 docs/standards/python.md §6)。

    参数说明:
        node: 待判定的函数或类节点。
        inside_function: 该节点是否嵌套在某个函数体内。

    返回参数:
        True 表示豁免。

    使用示例:
        ``if _is_exempt(node, inside_function): continue``(见本模块 ``check_file``)

    备注信息:
        只依据名称与嵌套形态判定,不依据文件路径:路径特判是门禁脚本最容易出错的地方。
    """
    if inside_function:
        return True          # 闭包与局部类:所属函数的实现细节,不是对外 API
    if isinstance(node, ast.ClassDef) and node.name in DECLARATIVE_CLASS_NAMES:
        return True          # Meta 等声明式内部类:框架读取,docstring 是样板
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        if node.name.startswith("test_") or node.name in LIFECYCLE_NAMES:
            return True
    return False


def _iter_symbols(node: ast.AST,
                  inside_function: bool = False) -> Iterator[tuple[ast.AST, bool]]:
    """递归产出文件中的全部函数与类,并标记其是否嵌套在函数体内。

    参数说明:
        node: 当前遍历到的 AST 节点。
        inside_function: 当前节点是否已处于某个函数体内。

    返回参数:
        生成器,逐步产出 ``(函数或类节点, 是否嵌套在函数体内)``。

    使用示例:
        ``for node, inside_function in _iter_symbols(tree):``(见本模块 ``check_file``)

    备注信息:
        ``inside_function`` 一旦为真就沿子树继续为真:闭包与局部类一律豁免,
        判定口径与 ``_is_exempt`` 配套。
    """
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            yield child, inside_function
            deeper = inside_function or isinstance(
                child, (ast.FunctionDef, ast.AsyncFunctionDef))
            yield from _iter_symbols(child, deeper)
        else:
            yield from _iter_symbols(child, inside_function)


def _display_path(path: Path) -> str:
    """给出门禁报错用的展示路径。

    参数说明:
        path: 待展示的文件路径。

    返回参数:
        相对 chatapp/ 的路径;不在其下时(单元测试用临时目录)降级为文件名。

    使用示例:
        ``rel = _display_path(path)``(见本模块 ``check_file``)

    备注信息:
        报错信息里只出现相对路径,同一份输出在 CI 与本地才能直接对上。
    """
    try:
        return path.relative_to(BACKEND_ROOT).as_posix()
    except ValueError:
        return path.name


def iter_target_files(root: Path = BACKEND_ROOT, app: str | None = None) -> Iterator[Path]:
    """产出需要检查的 .py 文件。

    跳过 migrations、缓存目录与空白文件(空的 __init__.py 无内容可写)。

    参数说明:
        root: 后端根目录,默认 chatapp/。
        app: 只检查该 app 子目录;None 表示全量。

    返回参数:
        生成器,按路径升序逐步产出待检查的文件路径。

    使用示例:
        ``for path in iter_target_files(root, app):``(见本模块 ``find_problems``)

    备注信息:
        按路径排序是为了让报错顺序稳定;``strip()`` 为空的文件一律跳过
        (实际命中的都是 0 字节的 ``__init__.py``)。
    """
    base = root / app if app else root
    for path in sorted(base.rglob("*.py")):
        if SKIP_DIRS & set(path.parts):
            continue
        if not path.read_text(encoding="utf-8").strip():
            continue
        yield path


def check_file(path: Path) -> list[str]:
    """检查单个文件的注释覆盖情况。

    参数说明:
        path: 待检查的 .py 文件。

    返回参数:
        缺口描述列表,格式 ``相对路径:行号 说明``;空列表表示通过。

    使用示例:
        ``problems.extend(check_file(path))``(见本模块 ``find_problems``)

    备注信息:
        只查模块 docstring 与符号 docstring 的有无和装饰符号;
        「参数说明」结构缺口由 ``find_structure_warnings`` 单独判定。
    """
    problems: list[str] = []
    rel = _display_path(path)
    tree = ast.parse(path.read_text(encoding="utf-8"))

    module_doc = ast.get_docstring(tree)
    if module_doc is None:
        problems.append(f"{rel}:1 缺少模块 docstring")
    elif DECORATION_RE.search(module_doc):
        problems.append(f"{rel}:1 模块 docstring 含装饰符号")

    for node, inside_function in _iter_symbols(tree):
        if _is_exempt(node, inside_function):
            continue
        name = node.name
        doc = ast.get_docstring(node)
        if doc is None:
            problems.append(f"{rel}:{node.lineno} {name} 缺少 docstring")
        elif DECORATION_RE.search(doc):
            problems.append(f"{rel}:{node.lineno} {name} 的 docstring 含装饰符号")
    return problems


def _iter_comments(path: Path) -> Iterator[tuple[int, str]]:
    """产出文件中的 # 注释。

    参数说明:
        path: 待扫描的 .py 文件。

    返回参数:
        生成器,逐步产出 ``(行号, 注释原文)``;无法 tokenize 时结束产出。

    使用示例:
        ``for lineno, text in _iter_comments(path):``(见本模块 ``find_tone_warnings``)

    备注信息:
        用 ``tokenize`` 而不是正则,避免把字符串里的 ``#`` 当成注释;
        ``TokenError`` 直接结束产出,不抛给调用方。
    """
    with path.open(encoding="utf-8") as handle:
        try:
            for token in tokenize.generate_tokens(handle.readline):
                if token.type == tokenize.COMMENT:
                    yield token.start[0], token.string
        except tokenize.TokenError:
            return


def find_problems(root: Path = BACKEND_ROOT, app: str | None = None) -> list[str]:
    """汇总全部注释缺口:docstring 覆盖、装饰符号与公开函数的 参数说明 小节。

    参数说明:
        root: 后端根目录,默认 chatapp/。
        app: 只检查该 app 子目录;None 表示全量。

    返回参数:
        缺口描述列表;空列表表示全部通过。

    使用示例:
        ``problems = find_problems()``(见 ``config/tests.py::CommentCoverageTests``)

    备注信息:
        这是门禁的默认入口:结构缺口已并入本函数,命令行不加 ``--structure``
        也会拦 ``参数说明`` 缺失。
    """
    problems: list[str] = []
    for path in iter_target_files(root, app):
        problems.extend(check_file(path))
    problems.extend(find_structure_warnings(root, app))
    return problems


def find_tone_warnings(root: Path = BACKEND_ROOT, app: str | None = None) -> list[str]:
    """汇总口语词命中项(只提示,不参与门禁断言)。

    黑名单会有误报(如「兜底」在技术语境里合法),因此只报告不拦截。

    参数说明:
        root: 后端根目录,默认 chatapp/。
        app: 只检查该 app 子目录;None 表示全量。

    返回参数:
        形如 ``相对路径:行号 口语词「命中词」`` 的提示列表。

    使用示例:
        ``python config/comment_coverage.py --warnings``(命令行入口会调用它)

    备注信息:
        docstring 与 ``#`` 注释两处都扫;「踩坑」里的「坑」按规范模板豁免。
    """
    warnings: list[str] = []
    for path in iter_target_files(root, app):
        rel = _display_path(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, (ast.Module, ast.ClassDef,
                                 ast.FunctionDef, ast.AsyncFunctionDef)):
                doc = ast.get_docstring(node)
                match = CASUAL_RE.search(doc) if doc else None
                if match:
                    warnings.append(
                        f"{rel}:{getattr(node, 'lineno', 1)} 口语词「{match.group(1)}」")
        for lineno, text in _iter_comments(path):
            match = CASUAL_RE.search(text)
            if match:
                warnings.append(f"{rel}:{lineno} 口语词「{match.group(1)}」")
    return warnings


def find_structure_warnings(root: Path = BACKEND_ROOT, app: str | None = None) -> list[str]:
    """汇总公开函数的 参数说明 小节缺失项。

    判定口径见 ``docs/standards/python.md`` §3 与 §7:公开函数只要带参数就必须写
    ``参数说明:`` 小节。这里只判「有没有这个小节」,不判内容质量,因此可以进硬门禁;
    Google 风格的 ``Args:`` / ``Returns:`` / ``Raises:`` 一律**不算合规**,命中时报告
    里会直接点名该用哪一小节。结果已并入 ``find_problems`` 的默认路径,
    本函数保留为只查结构的单独入口。
    私有函数、``test_*`` 用例、生命周期钩子、无参函数、``@property`` 与函数内闭包
    不在检查范围内。

    参数说明:
        root: 后端根目录,默认 chatapp/。
        app: 只检查该 app 子目录;None 表示全量。

    返回参数:
        形如 ``相对路径:行号 函数名 缺少 参数说明 小节`` 的列表。

    使用示例:
        ``python config/comment_coverage.py --structure``(命令行入口会调用它)

    备注信息:
        只判小节是否存在,不判内容质量;``self`` / ``cls`` 不计入参数,
        私有函数、``test_*`` 用例、生命周期钩子、无参函数与 ``@property`` 不在范围内。
    """
    warnings: list[str] = []
    for path in iter_target_files(root, app):
        rel = _display_path(path)
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node, inside_function in _iter_symbols(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                continue
            if _is_exempt(node, inside_function) or node.name.startswith("_"):
                continue
            if any(isinstance(item, ast.Name) and item.id == "property"
                   for item in node.decorator_list):
                continue
            params = [arg.arg for arg in node.args.posonlyargs + node.args.args
                      + node.args.kwonlyargs if arg.arg not in ("self", "cls")]
            if node.args.vararg:
                params.append(node.args.vararg.arg)
            if node.args.kwarg:
                params.append(node.args.kwarg.arg)
            if not params:
                continue
            doc = ast.get_docstring(node)
            if not doc or "参数说明:" in doc:
                continue
            legacy = LEGACY_SECTION_RE.search(doc)
            if legacy:
                warnings.append(
                    f"{rel}:{node.lineno} {node.name} 用了 {legacy.group(1)}: 小节,"
                    f"请改成五小节的 参数说明(见 docs/standards/python.md §3)")
            else:
                warnings.append(f"{rel}:{node.lineno} {node.name} 缺少 参数说明 小节")
    return warnings


def main(argv: list[str] | None = None) -> int:
    """命令行入口。

    参数说明:
        argv: 参数列表;None 表示取 sys.argv。

    返回参数:
        进程退出码:0 表示通过,1 表示存在缺口。

    使用示例:
        ``python config/comment_coverage.py --app im``;脚本末尾即
        ``sys.exit(main())``。

    备注信息:
        ``--structure`` 只是一个更窄的入口(同一份判定,排除 docstring 覆盖与
        装饰符号两项检查),不改变默认路径的拦截范围。
    """
    parser = argparse.ArgumentParser(description="检查 Python 注释规范覆盖情况")
    parser.add_argument("--app", default=None, help="只检查指定 app 子目录")
    parser.add_argument("--warnings", action="store_true",
                        help="附带口语词提示(不拦截)")
    parser.add_argument("--structure", action="store_true",
                        help="只检查公开函数的 参数说明 小节(不跑其余检查)")
    args = parser.parse_args(argv)

    if args.warnings:
        for warning in find_tone_warnings(app=args.app):
            print(f"[提示] {warning}")

    # --structure 是「只查结构」的窄入口:同一份判定,排除 docstring 覆盖与装饰符号
    check = find_structure_warnings if args.structure else find_problems
    label = "结构缺口" if args.structure else "注释缺口"
    problems = check(app=args.app)
    if problems:
        print(f"发现 {len(problems)} 处{label}:")
        for problem in problems:
            print(f"  {problem}")
        return 1

    print("无缺口")
    return 0


if __name__ == "__main__":
    sys.exit(main())
