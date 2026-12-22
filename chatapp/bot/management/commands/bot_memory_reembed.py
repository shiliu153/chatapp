"""后台管理命令:把存量 payload-only 记忆点重新生成向量并写回(幂等、可 dry-run)。

用法:
    python manage.py bot_memory_reembed --dry-run
    python manage.py bot_memory_reembed --batch-size 64 --limit 1000

口径:
    - ``--dry-run`` 只统计缺向量 / 可处理点数,不写任何数据;
    - ``--batch-size`` 每批 embed 多少条(默认 64);``--limit`` 最多处理多少个点;
    - 幂等:已有正确维度向量的点跳过(第二次运行 ``updated=0``);
    - 单条失败只记 ``failed`` 不中断;结束打印 ``scanned/updated/skipped/failed``。
"""

import json
import logging

from django.core.management.base import BaseCommand, CommandError

from ... import memory

logger = logging.getLogger(__name__)


def _point_text(payload: dict) -> str:
    """取一个记忆点的嵌入文本(画像点用画像 JSON,记忆点用正文)。

    参数说明:
        payload: 点的 payload。

    返回参数:
        要嵌入的文本。

    使用示例:
        ``_point_text({"content": "她叫林夏"})``
    """
    if str(payload.get("kind") or "") == memory.KIND_CARD:
        return json.dumps(payload.get("card") or {}, ensure_ascii=False, sort_keys=True)
    return str(payload.get("content") or "")


def _has_vector(point: dict, dim: int) -> bool:
    """判断一个点是否已有正确维度的非零向量。

    参数说明:
        point: ``scroll_all`` 产出的点(``{"id", "payload", "vector"}``)。
        dim: 期望维度。

    返回参数:
        True 表示已嵌入(可跳过)。

    使用示例:
        ``_has_vector(point, 1024)``
    """
    vector = point.get("vector")
    if not isinstance(vector, list) or len(vector) != int(dim):
        return False
    return any(abs(float(value)) > 1e-9 for value in vector)


class Command(BaseCommand):
    """把存量 payload-only 记忆点重新生成向量并写回。"""

    help = "把存量 payload-only 记忆点重新生成向量并写回（幂等、可 dry-run）"

    def add_arguments(self, parser):
        """登记命令行选项。

        参数说明:
            parser: argparse 的参数解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_memory_reembed --dry-run``
        """
        parser.add_argument("--dry-run", action="store_true", dest="dry_run",
                            help="只统计不写数据")
        parser.add_argument("--batch-size", type=int, default=64, dest="batch_size",
                            help="每批 embed 多少条(默认 64)")
        parser.add_argument("--limit", type=int, default=0,
                            help="最多处理多少个点(0 表示不限)")

    def handle(self, *args, **options):
        """执行重嵌入:scroll 全集合 → 缺向量的批量 embed → 带向量 upsert。

        参数说明:
            *args: Django 命令位置参数(未用)。
            **options: 命令选项(见 ``add_arguments``)。

        返回参数:
            无返回值;embedding 不可用时抛 ``CommandError``。

        使用示例:
            ``call_command("bot_memory_reembed", "--dry-run")``
        """
        try:
            dim = len(memory._embed_query("ping"))
        except memory.MemoryUnavailable as exc:
            raise CommandError(f"embedding 不可用,无法重嵌入:{exc}") from exc
        store = memory.get_store()
        limit = int(options.get("limit") or 0)
        points = store.scroll_all(max_points=(limit or None))
        scanned = len(points)
        missing = [point for point in points if not _has_vector(point, dim)]
        skipped = scanned - len(missing)
        if options.get("dry_run"):
            self.stdout.write(
                f"dry-run: scanned={scanned} missing={len(missing)} skipped={skipped}")
            return None
        batch_size = max(1, int(options.get("batch_size") or 64))
        updated = 0
        failed = 0
        for start in range(0, len(missing), batch_size):
            batch = missing[start:start + batch_size]
            texts = [_point_text(point.get("payload") or {}) for point in batch]
            try:
                vectors = memory._embed_documents(texts)
            except memory.MemoryUnavailable as exc:
                logger.warning("批量 embedding 失败,本批记失败 batch=%s:%s", start, exc)
                failed += len(batch)
                continue
            for point, vector in zip(batch, vectors):
                try:
                    store.upsert(point["id"], point.get("payload") or {}, vector=vector)
                    updated += 1
                except Exception as exc:  # noqa: BLE001  单条失败不中断整批
                    logger.warning("重嵌入写回失败 point=%s err=%s", point.get("id"),
                                   type(exc).__name__)
                    failed += 1
        self.stdout.write(
            f"scanned={scanned} updated={updated} skipped={skipped} failed={failed}")
        return None
