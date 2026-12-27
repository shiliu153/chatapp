"""统一评测题库的定位与 JSON 读取。

所有测评题都放在 ``bot/data/eval/`` 下，由 ``manifest.json`` 按职责分类；
``evaluation.evaluate`` 根据文件顶层的 ``type`` / ``category`` 自动分派。
本模块只负责数据定位与解析，不包含任何评分逻辑。
"""

import json
from functools import lru_cache
from pathlib import Path

EVAL_DIR = Path(__file__).resolve().parent / "data" / "eval"
MANIFEST_FILE = EVAL_DIR / "manifest.json"
KNOWN_TYPES = ("persona", "knowledge", "memory", "replay")


class EvalDataError(ValueError):
    """统一题库的路径、清单或 JSON 格式不合法。"""


@lru_cache(maxsize=1)
def load_manifest() -> dict:
    """读取统一题库清单 ``manifest.json``。

    返回参数:
        清单字典；包含 ``categories`` 与 ``defaults``。

    使用示例:
        ``manifest = load_manifest()``
    """
    try:
        payload = json.loads(MANIFEST_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalDataError(f"题库清单读取失败:{exc}") from exc
    if not isinstance(payload, dict) or not isinstance(payload.get("categories"), dict):
        raise EvalDataError("题库清单缺少 categories")
    return payload


def resolve_source(source) -> Path:
    """把路径、分类名或 ``type:category`` 解析为题库 JSON 文件路径。

    参数说明:
        source: 本地 JSON 路径，或清单中的分类键（如 ``knowledge`` /
            ``memory:contrast`` / ``replay:local``）。

    返回参数:
        解析后的本地 ``Path``；文件不存在或来源不合法时抛 ``EvalDataError``。

    使用示例:
        ``path = resolve_source("memory:contrast")``
    """
    raw = str(source or "").strip()
    if not raw or "://" in raw:
        raise EvalDataError("测评题只接受本地 JSON 文件或清单分类")
    manifest = load_manifest()
    categories = manifest["categories"]
    if raw in manifest.get("defaults", {}):
        return EVAL_DIR / str(manifest["defaults"][raw])
    if ":" in raw:
        kind, category = raw.split(":", 1)
        bucket = categories.get(kind)
        if isinstance(bucket, dict) and category in bucket:
            return EVAL_DIR / str(bucket[category])
    for kind, bucket in categories.items():
        if isinstance(bucket, dict) and raw in bucket:
            return EVAL_DIR / str(bucket[raw])
    path = Path(raw).expanduser()
    if path.is_file():
        return path
    candidate = EVAL_DIR / raw
    if candidate.is_file():
        return candidate
    raise EvalDataError(f"测评题不存在:{raw}")


def load_cases(source) -> tuple[dict, Path]:
    """读取并做通用结构校验的测评题文件。

    参数说明:
        source: 本地 JSON 路径或清单分类键。

    返回参数:
        ``(payload, path)``；``payload`` 顶层必须有合法 ``type``，除记忆召回
        引用文件外必须有非空对象列表 ``items``。

    使用示例:
        ``suite, path = load_cases("knowledge")``
    """
    path = resolve_source(source)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise EvalDataError(f"测评题解析失败:{exc}") from exc
    if not isinstance(payload, dict):
        raise EvalDataError("测评题文件必须是 JSON 对象")
    kind = str(payload.get("type") or "").strip()
    if kind not in KNOWN_TYPES:
        raise EvalDataError(f"未知测评类型:{kind or '空'}")
    if kind != "memory" or str(payload.get("category") or "") != "recall":
        items = payload.get("items")
        if not isinstance(items, list) or not items:
            raise EvalDataError("测评题缺少非空的 items 列表")
        if any(not isinstance(item, dict) for item in items):
            raise EvalDataError("items 的每一项必须是对象")
    return payload, path


def category_files(kind: str, categories=None) -> list[str]:
    """列出某类测评下的文件清单（按清单中的顺序）。

    参数说明:
        kind: ``persona`` / ``knowledge`` / ``memory`` / ``replay``。
        categories: 要筛选的 category 列表；为空表示该类型下全部文件。

    返回参数:
        文件名列表。

    使用示例:
        ``files = category_files("memory", ["extract", "recall"])``
    """
    bucket = load_manifest()["categories"].get(kind) or {}
    want = list(categories) if categories else list(bucket)
    missing = [name for name in want if name not in bucket]
    if missing:
        raise EvalDataError(f"未知分类:{','.join(missing)}")
    return [str(bucket[name]) for name in want]


__all__ = ["EVAL_DIR", "EvalDataError", "MANIFEST_FILE", "category_files",
           "load_cases", "load_manifest", "resolve_source"]
