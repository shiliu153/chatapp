"""``bot_memory_audit``:按 binding 抽检长期记忆的实际效果(只读,不写库、不改 Qdrant)。

回答一个问题:**「该记住的,记住了吗?」** —— 按 binding 打印画像、置顶记忆、记忆总量与
最近几轮用户原话,再附几条一眼能看出问题的红旗。不用打开 Qdrant 控制台,也不用翻聊天记录。

这只是**抽检工具**,不是运维面板:看某个用户的记忆原文、删一条、清空一段,都在
``/ops/bots/memories/``(那个页面能改数据,本命令刻意不能)。

设计要点:
    1. **红旗判据写死在本文件里,不做成配置项**:六条红旗是「一眼能看出问题」的清单,
       不是可以按心情调的阈值 —— 做成开关之后,唯一的效果是没人再去核对它们是否还成立;
    2. **全程只读**:只查 ``BotTurn`` / ``BotBinding`` 与 Qdrant 的 scroll,不写库、不改点、
       不发消息。抽检动作本身不能改变被抽检的东西(用例断言前后 ``updated_at`` 不变);
    3. **打印与 ``--json`` 同源**:先攒成一份 ``payload`` 字典,打印与写文件都只读它,
       不写两套取数逻辑 —— 两套逻辑迟早会给出两个数,而对账时最怕这个;
    4. **口径与读路径对齐**:过期判定、画像白名单键、置顶条数都复用 ``bot.memory`` 的常量,
       抽检看到的就是聊天时真正会用的那几条。

注意事项:
    Qdrant 不可用时直接以 ``CommandError`` 退出(不静默成功):读不到记忆的抽检等于没跑,
    静默成功会让「记忆坏了」这件事继续藏着。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§6、§6.6)
    - 实施计划:docs/superpowers/archive/plans/2026-12-03-emotion-bot.md(§7,P3 记忆效果抽检)

文件信息:
    文件名称          bot/management/commands/bot_memory_audit.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:记忆效果抽检命令
"""

import json
from datetime import timedelta
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError
from django.db.models import Max
from django.utils import timezone

from bot import memory
from bot.models import BotBinding, BotTurn

#: 最近几轮用户原话进报告(打印与 JSON 共用这一份)
RECENT_TURNS = 5
#: 用户原话的截断长度:抽检看的是「聊了什么」,不是原文全文
TEXT_PREVIEW_CHARS = 40
#: 置顶记忆最多列几条(与 prompt 的 ``memory.PINNED_LIMIT`` 同口径)
PINNED_SHOW = memory.PINNED_LIMIT
#: 判「这个人在正常聊」的用户轮次门槛:``no-memory`` / ``no-card`` 共用
MIN_USER_TURNS = 10
#: 置顶超过多少条算「置顶洪水」
PINNED_FLOOD = 10
#: 「高显著度」的门槛(与抽取侧 salience 上限同一量纲)
COLD_SALIENCE = 4
#: 高显著度记忆超过多少天没用过算「冷」
COLD_AFTER_DAYS = 7

#: 六条红旗与它们的判据:写死在这里,不做成可配置项。
#: 键是 ``--json`` 里的代码,值给人看的一句话(判据 + 为什么值得看)。
RED_FLAGS = {
    "no-memory": "用户轮次 ≥ 10 但记忆总数为 0 —— 抽取没跑(开关 / 队列 / 模型失败)",
    "no-card": "用户轮次 ≥ 10 但画像点为空 —— 抽取跑了,card_patch 一直没命中白名单键",
    "cold-memory": "有 salience ≥ 4、从未用过、创建超过 7 天的记忆 —— 高价值记忆没被召回",
    "pinned-flood": "置顶记忆超过 10 条 —— 「记住」被误触发,置顶会永久挤占 prompt",
    "expired-only": "全部记忆都已过期 —— 保留期配置错了,等于没有记忆",
    "memory-off": "用户关了记忆但仍有记忆 —— 历史残留,可提示清空",
}


def red_flags(row: dict) -> list[str]:
    """按写死的判据算出这个 binding 命中的红旗代码。

    参数说明:
        row: ``audit_binding`` 攒出来的单条记录(用到 ``user_turns`` / ``memory_total`` /
            ``memory_alive`` / ``card_present`` / ``pinned_count`` / ``cold_count`` /
            ``memory_opt_out``)。

    返回参数:
        命中的红旗代码列表(顺序固定,便于打印与断言);都没命中时为空列表。

    使用示例:
        ``flags = red_flags(row)``(见 ``audit_binding``)

    备注信息:
        「有记忆」一律按**未过期**的条数算:过期点读路径与运营页都看不到,把它算成
        「还有记忆」会让 ``memory-off`` 与 ``expired-only`` 同时报警,读报告的人得先
        猜哪条才是真的。``no-memory`` 相反,按**含过期**的总数算 —— 抽取确实跑过,
        只是全过期了,那是 ``expired-only`` 该报的事。
    """
    flags: list[str] = []
    if int(row["user_turns"]) >= MIN_USER_TURNS and int(row["memory_total"]) == 0:
        flags.append("no-memory")
    if int(row["user_turns"]) >= MIN_USER_TURNS and not row["card_present"]:
        flags.append("no-card")
    if int(row["cold_count"]) > 0:
        flags.append("cold-memory")
    if int(row["pinned_count"]) > PINNED_FLOOD:
        flags.append("pinned-flood")
    if int(row["memory_total"]) > 0 and int(row["memory_alive"]) == 0:
        flags.append("expired-only")
    if bool(row["memory_opt_out"]) and int(row["memory_alive"]) > 0:
        flags.append("memory-off")
    return flags


def _card_keys(point) -> tuple[list[str], list[str]]:
    """把一个画像点拆成「有值的白名单键」与「空的键」。

    参数说明:
        point: ``{"id", "payload"}`` 形式的画像点;没有画像点时为 ``None``。

    返回参数:
        ``(有值的键列表, 空的键列表)``,两者都按 ``memory.CARD_KEYS`` 的顺序。

    使用示例:
        ``present, missing = _card_keys(card_point)``(见 ``audit_binding``)

    备注信息:
        这里不用 ``memory.load_card``:那个函数会把空值过滤掉并直接返回 ``None``,
        而抽检恰恰要看清「哪几个键一直是空的」。
    """
    raw = (point or {}).get("payload", {}).get("card")
    card = raw if isinstance(raw, dict) else {}
    present = [key for key in memory.CARD_KEYS if card.get(key) not in (None, "", [], {})]
    missing = [key for key in memory.CARD_KEYS if key not in present]
    return present, missing


def _memory_points(binding, now):
    """取该 binding 的全部记忆点(含过期),并拆出存活 / 过期两份。

    参数说明:
        binding: ``BotBinding`` 实例。
        now: 当前时间。

    返回参数:
        ``(全部点, 存活点, 过期条数)``;``expired_ok=True`` 才能拿到过期点。

    使用示例:
        ``points, alive, expired = _memory_points(binding, now)``(见 ``audit_binding``)

    备注信息:
        过期判定与 ``memory.prune_binding`` 逐字相同(``expires_at <= now`` 即过期),
        否则「抽检说还有 5 条、裁剪却删了 3 条」这种分叉没人解释得清。
    """
    points = memory.get_store().scroll(
        binding.pk, now=now, limit=memory.SCROLL_HARD_LIMIT, expired_ok=True)
    alive: list[dict] = []
    expired = 0
    for point in points:
        expires = memory._parse_ts(point["payload"].get("expires_at"))
        if expires is not None and expires <= now:
            expired += 1
            continue
        alive.append(point)
    return points, alive, expired


def audit_binding(binding, *, now, since) -> dict:
    """收集一个 binding 的抽检记录(只读:不写库、不改 Qdrant)。

    参数说明:
        binding: ``BotBinding`` 实例(调用方负责 ``select_related("instance")``)。
        now: 当前时间(用例注入,保证结果可复现)。
        since: 「最近对话」窗口的起点,只统计 ``created_at >= since`` 的轮次。

    返回参数:
        一份可直接 ``json.dumps`` 的字典,键见模块说明(``red_flags`` 已算好)。

    使用示例:
        ``row = audit_binding(binding, now=timezone.now(), since=now - timedelta(days=7))``

    备注信息:
        只做读:``BotTurn`` 两次聚合 + Qdrant 两次 scroll。``last_turn_at`` 为空表示
        该 binding 在窗口内没有任何轮次(主动消息也算轮次)。
    """
    store = memory.get_store()
    card_point = (store.scroll(binding.pk, kind=memory.KIND_CARD, limit=1) or [None])[0]
    present, missing = _card_keys(card_point)
    points, alive, expired = _memory_points(binding, now)

    kinds: dict[str, int] = {}
    for point in points:
        kind = str(point["payload"].get("kind") or memory.KIND_MEMORY)
        kinds[kind] = kinds.get(kind, 0) + 1

    pinned = [point for point in alive if point["payload"].get("pinned")]
    # 排序键带 salience 与正文:同一秒写进来的几条不该每次抽检换个顺序(报告要能上下对比)。
    pinned.sort(key=lambda point: (memory._parse_ts(point["payload"].get("created_at")) or now,
                                   int(point["payload"].get("salience") or 0),
                                   str(point["payload"].get("content") or "")),
                reverse=True)

    cold = 0
    cold_before = now - timedelta(days=COLD_AFTER_DAYS)
    for point in alive:
        payload = point["payload"]
        created = memory._parse_ts(payload.get("created_at"))
        if (int(payload.get("salience") or 0) >= COLD_SALIENCE
                and int(payload.get("use_count") or 0) == 0
                and created is not None and created <= cold_before):
            cold += 1

    turns = BotTurn.objects.filter(binding=binding, created_at__gte=since)
    user_turns = turns.filter(user_msg_id__isnull=False).count()
    last_turn = turns.aggregate(last=Max("created_at"))["last"]
    recent = [str(text or "")[:TEXT_PREVIEW_CHARS] for text in
              turns.filter(user_msg_id__isnull=False).order_by("-created_at")
              .values_list("user_text", flat=True)[:RECENT_TURNS]]

    row = {
        "binding_id": binding.pk,
        "user_id": binding.user_id,
        "bot_name": binding.instance.display_name,
        "status": binding.status,
        "memory_opt_out": bool(binding.memory_opt_out),
        "user_turns": user_turns,
        "last_turn_at": memory._iso(last_turn) if last_turn else None,
        "card_present": present,
        "card_missing": missing,
        "pinned": [
            {
                "content": str(point["payload"].get("content") or ""),
                "salience": int(point["payload"].get("salience") or 0),
                "created_at": memory._iso(memory._parse_ts(
                    point["payload"].get("created_at")) or now),
            }
            for point in pinned[:PINNED_SHOW]
        ],
        "pinned_count": len(pinned),
        "cold_count": cold,
        "memory_total": len(points),
        "memory_alive": len(alive),
        "memory_expired": expired,
        "kinds": kinds,
        "recent_user_texts": recent,
    }
    row["red_flags"] = red_flags(row)
    return row


def _local_time(stamp: str | None) -> str:
    """把记录里的 RFC3339(UTC)时间戳换成好读的本地时间。

    参数说明:
        stamp: ``memory._iso`` 产出的时间戳;``None`` 或解析失败返回空串。

    返回参数:
        ``YYYY-MM-DD HH:MM`` 形式的本地时间;没有时间戳时为空串。

    使用示例:
        ``_local_time(row["last_turn_at"])``(见 ``Command.handle``)

    备注信息:
        JSON 里保留 UTC 时间戳(给脚本),打印才转本地 —— 两边是同一个值,只是呈现不同。
    """
    moment = memory._parse_ts(stamp) if stamp else None
    if moment is None:
        return ""
    return timezone.localtime(moment).strftime("%Y-%m-%d %H:%M")


class Command(BaseCommand):
    """抽检长期记忆的实际效果(只读:打印 + 可选写 JSON)。"""

    help = ("按 binding 抽检记忆效果:画像、置顶、记忆总量、最近用户原话与红旗"
            "(只读,不写库;运维面板见 /ops/bots/memories/)")

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_memory_audit --days 7 --limit 20 --json /tmp/memory.json``

        备注信息:
            ``--binding`` 给了就只看那一条(不受 ``--limit`` 限制,也不要求它在窗口内活跃);
            ``--days`` 同时决定「哪些 binding 算活跃」与「用户轮次 / 原话的统计窗口」。
        """
        parser.add_argument("--binding", type=int, default=None,
                            help="只抽检这一个绑定(BotBinding 主键);省略为近 --days 天有对话的")
        parser.add_argument("--days", type=int, default=7,
                            help="活跃窗口与轮次统计窗口(天),默认 7")
        parser.add_argument("--limit", type=int, default=20,
                            help="最多抽检几个绑定(按最近活跃排序),默认 20")
        parser.add_argument("--json", default="",
                            help="把同一份数据写到这个路径(UTF-8 JSON)")

    def handle(self, *args, **options):
        """挑出要抽检的绑定,逐条打印,并按需写 JSON。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``binding`` / ``days`` / ``limit`` / ``json``。

        返回参数:
            无返回值;报告走 stdout,Qdrant 不可用时以 ``CommandError`` 退出 1。

        使用示例:
            ``python manage.py bot_memory_audit --binding 12 --json /tmp/b12.json``

        备注信息:
            全程只读:``BotTurn`` 只做 ``count`` / ``aggregate`` / ``values_list``,
            ``BotBinding`` 只做查询,不 ``save`` 任何东西(``updated_at`` 不会被这次抽检改动)。
        """
        days = int(options["days"])
        limit = int(options["limit"])
        if days < 1:
            raise CommandError("--days 必须 ≥ 1")
        if limit < 1:
            raise CommandError("--limit 必须 ≥ 1")

        now = timezone.now()
        since = now - timedelta(days=days)
        binding_id = options.get("binding")
        queryset = BotBinding.objects.select_related("instance")
        if binding_id:
            if not queryset.filter(pk=binding_id).exists():
                raise CommandError(f"没有绑定 #{binding_id}")
            bindings = list(queryset.filter(pk=binding_id))
        else:
            bindings = list(
                queryset.filter(turns__created_at__gte=since)
                .annotate(last_turn=Max("turns__created_at"))
                .order_by("-last_turn", "-pk")[:limit])

        rows = []
        try:
            for binding in bindings:
                rows.append(audit_binding(binding, now=now, since=since))
        except memory.MemoryUnavailable as exc:
            raise CommandError(f"Qdrant 不可用,抽检未完成:{exc}") from exc

        counts: dict[str, int] = {}
        for row in rows:
            for flag in row["red_flags"]:
                counts[flag] = counts.get(flag, 0) + 1
        payload = {
            "generated_at": memory._iso(now),
            "days": days,
            "limit": limit,
            "binding": binding_id,
            "bindings": rows,
            "summary": {
                "bindings": len(rows),
                "flagged": sum(1 for row in rows if row["red_flags"]),
                "flags": counts,
            },
        }

        self._render(payload)
        json_path = str(options.get("json") or "").strip()
        if json_path:
            self._write_json(Path(json_path), payload)

    def _render(self, payload: dict):
        """把同一份 ``payload`` 打印成给人看的报告。

        参数说明:
            payload: ``handle`` 攒出来的字典(与 ``--json`` 写的是同一份)。

        返回参数:
            无返回值;逐行写到 stdout。

        使用示例:
            ``self._render(payload)``(见 ``handle``)

        备注信息:
            只读 ``payload``,不重新查库:打印与 JSON 的每个数字必须来自同一个来源。
        """
        rows = payload["bindings"]
        if payload["binding"]:
            self.stdout.write(f"记忆抽检:binding#{payload['binding']}(单条指定,"
                              f"轮次窗口 {payload['days']} 天)")
        else:
            self.stdout.write(f"记忆抽检:近 {payload['days']} 天有对话的 {len(rows)} 个绑定"
                              f"(按最近活跃排序,最多 {payload['limit']} 个)")
        if not rows:
            self.stdout.write("没有符合条件的绑定:换个 --days,或用 --binding 指定一条")
            return
        for index, row in enumerate(rows, start=1):
            self._render_row(index, len(rows), row)
        summary = payload["summary"]
        flags_text = "、".join(f"{code} {count}" for code, count in sorted(summary["flags"].items()))
        self.stdout.write(f"汇总:{summary['bindings']} 个绑定,"
                          f"{summary['flagged']} 个命中红旗"
                          + (f"({flags_text})" if flags_text else ""))

    def _render_row(self, index: int, total: int, row: dict):
        """打印一个 binding 的抽检段落。

        参数说明:
            index: 当前序号(从 1 开始)。
            total: 本次抽检的绑定总数。
            row: ``audit_binding`` 返回的记录。

        返回参数:
            无返回值;逐行写到 stdout。

        使用示例:
            ``self._render_row(1, 3, row)``(见 ``_render``)

        备注信息:
            每段固定七行左右,顺序不变(轮次 / 画像 / 置顶 / 记忆 / 冷记忆 / 原话 / 红旗),
            便于两份报告直接上下对比。
        """
        head = (f"[{index}/{total}] binding#{row['binding_id']} 用户#{row['user_id']} · "
                f"{row['bot_name']}({row['status']})")
        if row["memory_opt_out"]:
            head += " 记忆已由用户关闭"
        self.stdout.write(head)
        last = _local_time(row["last_turn_at"]) or "窗口内没有对话"
        self.stdout.write(f"  最近对话 {last},窗口内用户轮次 {row['user_turns']}")
        if row["card_present"]:
            self.stdout.write(f"  画像:有 {'、'.join(row['card_present'])};"
                              f"空 {'、'.join(row['card_missing']) or '无'}")
        else:
            self.stdout.write("  画像:空(没有任何白名单键)")
        if row["pinned"]:
            shown = f"(列前 {len(row['pinned'])} 条)" if row["pinned_count"] > len(row["pinned"]) else ""
            self.stdout.write(f"  置顶 {row['pinned_count']} 条{shown}:")
            for item in row["pinned"]:
                self.stdout.write(f"    [{item['salience']}] {item['content']}"
                                  f"({_local_time(item['created_at'])})")
        else:
            self.stdout.write("  置顶 0 条")
        kinds = "、".join(f"{kind} {count}" for kind, count
                         in sorted(row["kinds"].items(), key=lambda pair: (-pair[1], pair[0])))
        self.stdout.write(f"  记忆 {row['memory_total']} 条(存活 {row['memory_alive']},"
                          f"过期 {row['memory_expired']}):{kinds or '无'}")
        self.stdout.write(f"  高显著度(salience ≥ {COLD_SALIENCE})但从未用过:{row['cold_count']} 条")
        if row["recent_user_texts"]:
            self.stdout.write(f"  最近 {len(row['recent_user_texts'])} 轮用户原话:")
            for text in row["recent_user_texts"]:
                self.stdout.write(f"    - {text}")
        else:
            self.stdout.write("  最近用户原话:无")
        if row["red_flags"]:
            for flag in row["red_flags"]:
                self.stdout.write(self.style.WARNING(f"  红旗 {flag}:{RED_FLAGS[flag]}"))
        else:
            self.stdout.write("  红旗:无")

    def _write_json(self, path: Path, payload: dict):
        """把同一份 ``payload`` 写成 UTF-8 JSON 文件。

        参数说明:
            path: 目标文件路径,父目录必须已存在。
            payload: ``handle`` 攒出来的字典(与打印读的是同一份)。

        返回参数:
            无返回值;写成功后往 stdout 打一行提示。

        使用示例:
            ``self._write_json(Path("/tmp/memory.json"), payload)``(见 ``handle``)

        备注信息:
            ``ensure_ascii=False``:报告里有中文,转义之后人工读不了。
        """
        try:
            with path.open("w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
                handle.write("\n")
        except OSError as exc:
            raise CommandError(f"写 JSON 失败:{exc}") from exc
        self.stdout.write(f"已写入 {path}")
