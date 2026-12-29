"""评测运行快照:把一次评测的固定输入钉成只读指纹,并比较中途变化。

快照包含:代码提交、所有实际加载题库文件的摘要、判分规则版本、提示词文件摘要、人设、
模型配置(标识 / 版本时间 / 温度 / 输出上限 / 工具能力 / 启用状态)、工具注册表版本、
知识与检索配置、时钟与开关。快照只写版本号、摘要、数值与枚举,不含模型密钥、
提示全文、原始返回或用户数据。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.1)

文件信息:
    文件名称          bot/eval_snapshot.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 评测运行快照与中途变更比较
"""

import hashlib
import json
import subprocess
from copy import deepcopy
from datetime import timezone as dt_timezone
from pathlib import Path

from django.conf import settings

from . import eval_data
from .models import BotToolRegistryState

#: 快照结构版本(字段口径变化时递增，历史运行仍按当时快照解释)
SNAPSHOT_SCHEMA = "bot_eval_snapshot/v1"
#: 匿名回放文档的 schema 版本
REPLAY_SCHEMA = "bot_agent_replay/v1"
#: 判分规则版本(断言口径改动时递增，两版重判时用于识别不可直接比较)
GRADING_VERSION = "replay-grade/2026-12-28"
#: 回放实际加载到模块里的题库文件来源(快照全部取摘要)
CATALOG_SOURCES = ("persona:dialogue", "knowledge", "replay:local",
                   "replay:longmemeval", "replay:bfcl", "replay:dates")
#: 知识夹具固定的两条评测知识条目(与回放夹具一致)
KNOWLEDGE_EVAL_ITEMS = ("a-tune-03", "r-tune-01")
#: 快照里允许随时间变化、但不影响配对归因的字段(知识发布指纹随库内版本号)
VOLATILE_FIELDS = ("snapshot_digest", "knowledge_release.version_key")


class SnapshotFileError(RuntimeError):
    """快照读取依赖文件失败。"""


def code_sha() -> str:
    """取当前代码提交 SHA。

    返回参数:
        40 位提交 SHA;没有 git 或命令失败时返回空串(不让评测失败)。

    使用示例:
        ``sha = code_sha()``(见 ``build_snapshot``)
    """
    try:
        out = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=settings.BASE_DIR,
                                      text=True, timeout=5)
        return out.strip()
    except Exception:  # noqa: BLE001 没有 git 也能跑回放
        return ""


def file_sha256(path) -> str:
    """算一个文件的完整 sha256。

    参数说明:
        path: 文件路径(字符串或 ``Path``)。

    返回参数:
        64 位十六进制摘要;文件不存在或不可读时返回空串。

    使用示例:
        ``digest = file_sha256(catalog_path)``
    """
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _tree_sha(directory: Path) -> str:
    """算一个目录下全部文件(按相对路径排序)的合成摘要。"""
    digest = hashlib.sha256()
    if not directory.is_dir():
        return ""
    for path in sorted(p for p in directory.rglob("*") if p.is_file()):
        rel = path.relative_to(directory).as_posix()
        digest.update(rel.encode("utf-8"))
        digest.update(b"\0")
        digest.update(file_sha256(path).encode("ascii"))
        digest.update(b"\n")
    return digest.hexdigest()


def _display_path(path: Path) -> str:
    """把路径显示为相对 ``settings.BASE_DIR`` 的 POSIX 路径。"""
    try:
        return Path(path).resolve().relative_to(Path(settings.BASE_DIR).resolve()).as_posix()
    except ValueError:
        return Path(path).name


def catalog_file_digests() -> list[dict]:
    """列出回放实际加载的题库文件及其摘要。

    返回参数:
        ``[{"name": 相对路径, "sha256": 完整摘要}, ...]``(含 manifest.json)。

    使用示例:
        ``files = catalog_file_digests()``(见 ``build_snapshot``)
    """
    paths = [Path(eval_data.MANIFEST_FILE)]
    for source in CATALOG_SOURCES:
        try:
            path = eval_data.resolve_source(source)
        except eval_data.EvalDataError:
            continue
        if path not in paths:
            paths.append(path)
    return [{"name": _display_path(path), "sha256": file_sha256(path)} for path in paths]


def _catalog_digest(files: list[dict]) -> str:
    """把题目文件摘要列表压成一个稳定摘要。"""
    payload = json.dumps(files, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def knowledge_release_default() -> dict:
    """构造创建任务时可见的知识/检索夹具配置(不含数据库发布版本号)。

    返回参数:
        ``{"fixture": 语料相对路径, "corpus_sha": 语料树摘要, "eval_items": [...]}``。

    使用示例:
        ``release = knowledge_release_default()``(见 ``build_snapshot``)
    """
    corpus = Path(settings.BASE_DIR) / "bot" / "data" / "knowledge" / "corpus"
    return {
        "fixture": "bot/data/knowledge/corpus",
        "corpus_sha": _tree_sha(corpus),
        "eval_items": list(KNOWLEDGE_EVAL_ITEMS),
    }


def model_snapshot(model_mode: str, config=None) -> dict:
    """生成模型配置的只读快照(不含密钥与接口密钥密文)。

    参数说明:
        model_mode: ``scripted`` 或 ``real``。
        config: 真实模式的 ``BotModelConfig`` 实例或字典;脚本模式传 ``None``。

    返回参数:
        模型快照字典(模式、名称、配置版本、温度、输出上限、工具能力、启用状态)。

    使用示例:
        ``snap = model_snapshot("real", config)``
    """
    if model_mode != "real" or config is None:
        return {
            "mode": "scripted", "name": "fake-model", "config_id": None,
            "version": "scripted/v1", "updated_at": None,
            "temperature": None, "max_output_tokens": None,
            "tools_verified": None, "enabled": True,
        }

    def _get(name, default=None):
        """兼容 ORM 实例与字典行。"""
        if isinstance(config, dict):
            return config.get(name, default)
        return getattr(config, name, default)

    updated = _get("updated_at")
    if hasattr(updated, "isoformat"):
        if getattr(updated, "tzinfo", None) is None:
            # 裸 SQL 读回的 DATETIME(隔离子进程 LiveGuard._live_config)不带时区;数据库按
            # UTC 存储,与 ORM 返回的 aware UTC 对齐,否则真实测评会误判 model.updated_at 变化。
            updated = updated.replace(tzinfo=dt_timezone.utc)
        updated_text = updated.isoformat()
    else:
        updated_text = str(updated) if updated else ""
    config_id = int(_get("pk") or _get("id") or 0)
    version = f"config:{config_id}:{updated_text}" if config_id else f"config:unknown:{updated_text}"
    return {
        "mode": "real", "name": str(_get("chat_model", "") or ""),
        "config_id": config_id or None, "version": version,
        "updated_at": updated_text or None,
        "temperature": float(_get("temperature", 0.0) or 0.0),
        "max_output_tokens": int(_get("max_output_tokens", 0) or 0),
        "tools_verified": bool(_get("tools_verified", False)),
        "enabled": bool(_get("enabled", False)),
    }


def tool_registry_revision() -> int:
    """读取工具注册表当前版本号(只读，不创建状态行)。

    返回参数:
        整型版本号;没有状态行时为 0。

    使用示例:
        ``revision = tool_registry_revision()``
    """
    value = (BotToolRegistryState.objects.filter(pk=1)
             .values_list("revision", flat=True).first())
    return int(value or 0)


def build_snapshot(*, model_mode: str, config=None, repeat: int = 1, inject: str | None = None,
                   knowledge_release: dict | None = None) -> dict:
    """构造一次评测运行的只读快照。

    参数说明:
        model_mode: ``scripted`` 或 ``real``。
        config: 真实模式的 ``BotModelConfig`` 实例或字典;脚本模式传 ``None``。
        repeat: 每个用例重复次数。
        inject: 故障注入短码或 ``None``。
        knowledge_release: 覆盖默认知识夹具元信息(运行内传入实际 ``version_key``)。

    返回参数:
        含 ``snapshot_digest`` 的快照字典，可直接存入 ``BotEvalRun.snapshot``。

    使用示例:
        ``snapshot = build_snapshot(model_mode="scripted")``

    备注信息:
        题库摘要、提示词摘要与语料树摘要每次按磁盘当前内容现算，用于中途变更检测;
        模型密钥与密文永不进入快照。
    """
    from .agent import replay

    files = catalog_file_digests()
    prompt_path = Path(__file__).resolve().parent / "agent" / "prompts.py"
    prompt_sha = file_sha256(prompt_path)[:16]
    release = knowledge_release_default()
    if knowledge_release:
        release.update({key: value for key, value in knowledge_release.items()
                        if value is not None})
    snapshot = {
        "schema": REPLAY_SCHEMA,
        "snapshot_schema": SNAPSHOT_SCHEMA,
        "code_sha": code_sha(),
        "grading_version": GRADING_VERSION,
        "catalog": {
            "version": int(replay.CATALOG["version"]),
            "sha": file_sha256(replay.CASE_FILE)[:16],
            "digest": _catalog_digest(files),
            "files": files,
            "sources": replay.CATALOG["sources"],
            "adaptations": replay.CATALOG["adaptations"],
        },
        "model": model_snapshot(model_mode, config),
        "prompt_sha": prompt_sha,
        "prompt_sha256": file_sha256(prompt_path),
        "persona": {"slug": replay.PERSONA_SLUG, "version": replay.PERSONA_VERSION},
        "knowledge_release": release,
        "tool_registry_revision": tool_registry_revision(),
        "embedding": {"kind": "fake_hash", "dim": replay.FAKE_EMBED_DIM},
        "retrieval": {"top_k": int(getattr(settings, "BOT_KNOWLEDGE_TOP_K", 3)),
                      "min_similarity": replay.REPLAY_MIN_SIMILARITY},
        "isolation": {"memory_store": "in_memory", "knowledge_store": "in_memory_qdrant",
                      "sender": "simulated", "transaction": "rolled_back"},
        "clock": {"utc": replay.DEFAULT_CLOCK_UTC.isoformat(),
                  "timezone": replay.DEFAULT_CLOCK_ZONE, "label": replay.DEFAULT_CLOCK_LABEL},
        "switches": {
            "BOT_AGENT_ENABLED": True,
            "BOT_MEMORY_ENABLED": True,
            "BOT_CHAT_SCENES": True,
            "BOT_TURN_MAX_MODEL_CALLS": int(getattr(settings, "BOT_TURN_MAX_MODEL_CALLS", 0)),
            "BOT_TOOL_TODAY_TIMEZONE": replay.DEFAULT_CLOCK_ZONE,
            "binding.agent_enabled": "per_case",
        },
        "repeat": int(repeat),
        "fault_injection": inject,
        "verdict_scale": ["pass", "fail", replay.CHECK_UNTESTED],
        "manual_fields": ["task", "expression"],
    }
    snapshot["snapshot_digest"] = compute_digest(snapshot)
    return snapshot


def normalize_snapshot(snapshot: dict) -> dict:
    """去掉摘要自身与易变发布指纹，得到可稳定比较的快照副本。

    参数说明:
        snapshot: 快照字典。

    返回参数:
        规范化的深拷贝(移除 ``snapshot_digest`` 与 ``knowledge_release.version_key``)。

    使用示例:
        ``same = normalize_snapshot(a) == normalize_snapshot(b)``
    """
    copy = deepcopy(snapshot or {})
    copy.pop("snapshot_digest", None)
    release = copy.get("knowledge_release")
    if isinstance(release, dict):
        release.pop("version_key", None)
    return copy


def compute_digest(snapshot: dict) -> str:
    """计算快照的稳定摘要。

    参数说明:
        snapshot: 快照字典;``snapshot_digest`` 与知识发布 ``version_key`` 会被忽略。

    返回参数:
        64 位十六进制摘要。

    使用示例:
        ``digest = compute_digest(snapshot)``
    """
    payload = json.dumps(normalize_snapshot(snapshot), ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _flatten(value, prefix: str = "") -> dict:
    """把嵌套字典/列表压平成 ``{点分路径: 值}``(列表整体比较)。"""
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            child = f"{prefix}.{key}" if prefix else str(key)
            result.update(_flatten(item, child))
        return result
    return {prefix: value}


def diff_fields(left: dict, right: dict, *, ignore=()) -> list[str]:
    """比较两份快照，返回不同字段的点分路径列表。

    参数说明:
        left: 基准快照。
        right: 待比较快照。
        ignore: 忽略的字段路径前缀/精确路径(默认忽略易变与摘要字段)。

    返回参数:
        排序后的差异路径列表;空列表表示一致。

    使用示例:
        ``diff_fields(recorded, live, ignore=VOLATILE_FIELDS)``
    """
    ignored = set(ignore) if ignore else set(VOLATILE_FIELDS)
    flat_left = _flatten(normalize_snapshot(left))
    flat_right = _flatten(normalize_snapshot(right))

    def _ignored(path: str) -> bool:
        """判断字段路径是否在忽略集合内。"""
        return any(path == item or path.startswith(f"{item}.") for item in ignored)

    keys = (set(flat_left) | set(flat_right))
    changed = [key for key in keys
               if not _ignored(key) and flat_left.get(key) != flat_right.get(key)]
    return sorted(changed)


def normalize_live_snapshot(snapshot: dict) -> dict:
    """去掉运行内才有的知识发布指纹，便于与创建时快照比较。

    参数说明:
        snapshot: 快照字典。

    返回参数:
        同 ``normalize_snapshot``(就地不修改入参)。

    使用示例:
        ``normalize_live_snapshot(run.snapshot)``
    """
    return normalize_snapshot(snapshot)


__all__ = ["CATALOG_SOURCES", "GRADING_VERSION", "KNOWLEDGE_EVAL_ITEMS", "REPLAY_SCHEMA",
           "SNAPSHOT_SCHEMA", "SnapshotFileError", "VOLATILE_FIELDS", "build_snapshot",
           "catalog_file_digests", "code_sha", "compute_digest", "diff_fields",
           "file_sha256", "knowledge_release_default", "model_snapshot",
           "normalize_live_snapshot", "normalize_snapshot", "tool_registry_revision"]
