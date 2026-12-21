"""关系对账:把 IM 侧的配对 / 黑名单与数据库真相做**双向**差集。

设计要点:
    1. 「补缺」与「删余」共用一条真相 —— 每条差异都交给 ``im/tasks.py`` 的
       ``sync_pair_now`` / ``sync_blacklist_now`` 重算,本模块只负责发现「这一对要重算」,
       加还是删由任务体读库决定,不另立第二套判据。配对腿的真相是 ``Match`` ∪ 未 ``closed``
       的 ``BotBinding``(AI 搭子有意不建 ``Match``,只认 ``Match`` 会把它们的 ``im_pair``
       整批删掉);
    2. IM 侧多出来的项只能按「DB 账号全集」枚举:只有把每个账号的 ``pair_list`` /
       ``blacklist_list`` 都翻一遍,才能发现「IM 有、DB 没有」的关系。账号注销后的 IM 残留
       由注销路径负责清理,不在本模块扩大范围(契约 §3.3);
    3. 每个账号两条腿各翻一次页(imserver 缺省 500 条一页),调用量 ≈ 账号数 × 2,
       属于夜间批处理规模,不要挂到请求路径上。

注意事项:
    - 列举接口失败时返回 ``None`` 而不是空集合:对账按差集行动,把失败当成「IM 侧什么都没有」
      会让补缺把所有关系重推一遍。失败时跳过该账号并计入 ``failed``;
    - 差异一律 ``logger.warning`` —— 有差异就说明信号链漏过某一环,需要人看;
    - ``dry_run`` 只统计不写 IM,差异明细仍打进日志。

关联文档:
    - 接口契约:docs/superpowers/archive/specs/2026-12-11-s3-relation-sync-reconcile-design.md(§3.2)
    - 命令手册:docs/standards/dev-commands.md

文件信息:
    文件名称          im/reconcile.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-11        shiliu655          S3 关系同步:双向对账引擎
"""

import logging
from dataclasses import dataclass

from django.contrib.auth import get_user_model
from django.db.models import Q

from bot.models import BotBinding
from discovery.models import Match
from moderation.models import Block

from . import client as im_client
from . import tasks as im_tasks

logger = logging.getLogger(__name__)

DEFAULT_BATCH = 500     # 每批处理的账号数(也是 ``--limit`` 的缺省值)
IM_PAGE_LIMIT = 500     # 每次列举的页大小:imserver 的缺省值,上限 2000
LEGS = ("pairs", "blacklist")


@dataclass
class ReconcileReport:
    """一轮对账的计数。

    Attributes:
        accounts: 扫过的账号数。
        pair_missing: DB 有、IM 缺的配对数(补缺方向)。
        pair_extra: IM 有、DB 没有的配对数(删余方向)。
        blacklist_missing: DB 有、IM 缺的黑名单条数(补缺方向)。
        blacklist_extra: IM 有、DB 没有的黑名单条数(删余方向)。
        failed: 列举或写入失败的对数(IM 不可用时非 0)。
        dry_run: 是否只统计不写入。
    """

    accounts: int = 0
    pair_missing: int = 0
    pair_extra: int = 0
    blacklist_missing: int = 0
    blacklist_extra: int = 0
    failed: int = 0
    dry_run: bool = False

    @property
    def diffs(self) -> int:
        """发现的差异总条数(补缺 + 删余,四条腿相加)。

        参数说明:
            无。

        返回参数:
            非负整数;``0`` 表示 IM 侧与 DB 完全一致。

        使用示例:
            ``if report.diffs:``(见本模块 ``reconcile``)

        备注信息:
            只统计「发现」的量,不含失败数 —— 失败另有 ``failed``,两者含义不同:
            差异代表信号链漏过,失败代表这一轮没跑完。
        """
        return (self.pair_missing + self.pair_extra
                + self.blacklist_missing + self.blacklist_extra)

    def as_dict(self) -> dict:
        """转成可序列化的字典(Celery 任务返回值与命令输出共用)。

        参数说明:
            无。

        返回参数:
            键为各计数字段名的字典,额外带 ``diffs``。

        使用示例:
            ``report.as_dict()``(见 ``im/tasks.py`` 的 ``reconcile_relations``)

        备注信息:
            任务返回值必须是可 JSON 序列化的简单类型,所以不直接回本对象。
        """
        return {
            "accounts": self.accounts,
            "pair_missing": self.pair_missing,
            "pair_extra": self.pair_extra,
            "blacklist_missing": self.blacklist_missing,
            "blacklist_extra": self.blacklist_extra,
            "diffs": self.diffs,
            "failed": self.failed,
            "dry_run": self.dry_run,
        }


def reconcile(*, dry_run: bool = False, limit: int | None = None,
              only: str | None = None) -> ReconcileReport:
    """跑一轮双向对账:DB→IM 补缺,再删掉 IM 侧多余项。

    参数说明:
        dry_run: 只统计差异、不写 IM。
        limit: 每批处理的账号数;``None`` 用 ``DEFAULT_BATCH``。
        only: ``pairs`` / ``blacklist`` 只跑一条腿;``None`` 两条都跑。

    返回参数:
        ``ReconcileReport``,含账号数与四条腿的差异计数。

    使用示例:
        ``report = reconcile(dry_run=True)``(见 ``im/management/commands/im_reconcile.py``)

    备注信息:
        按账号 id 升序分批遍历(keyset 分页,不用 OFFSET),每批先把 DB 真相批量查出来
        (配对 / 拉黑各一条查询),再逐个账号拉 IM 侧列表做差集。两条腿互相独立:一条腿
        列举失败不影响另一条腿。已知限制:只能在「DB 账号全集」范围内发现 IM 侧多余项,
        已注销账号的 IM 残留由注销路径负责。
        ValueError: ``only`` 不是 ``pairs`` / ``blacklist``。
    """
    if only is not None and only not in LEGS:
        raise ValueError(f"only 只能是 {' / '.join(LEGS)}")
    legs = LEGS if only is None else (only,)
    report = ReconcileReport(dry_run=dry_run)
    for users in _account_batches(int(limit or DEFAULT_BATCH)):
        ids = [user.id for user in users]
        pairs = _pair_truth(ids) if "pairs" in legs else {}
        owners = _blacklist_truth(ids) if "blacklist" in legs else {}
        for user in users:
            report.accounts += 1
            if "pairs" in legs:
                _reconcile_pairs(user, pairs.get(user.id, set()), report)
            if "blacklist" in legs:
                _reconcile_blacklist(user, owners.get(user.id, set()), report)
    _log_round(report)
    return report


def _log_round(report: ReconcileReport) -> None:
    """把这一轮的差异计数打进日志;有差异打 warning。

    参数说明:
        report: 本轮计数。

    返回参数:
        无返回值。

    使用示例:
        ``_log_round(report)``(见本模块 ``reconcile``)

    备注信息:
        有差异 = 说明某次关系变更的信号漏了(或有人手工改过 IM 库),按运维口径需要人看,
        所以用 warning;失败数非 0 同样提级到 warning,因为它意味着这一轮没覆盖全。
    """
    detail = ("配对 补 %d / 删 %d,黑名单 补 %d / 删 %d,失败 %d,账号 %d"
              % (report.pair_missing, report.pair_extra, report.blacklist_missing,
                 report.blacklist_extra, report.failed, report.accounts))
    if report.diffs or report.failed:
        logger.warning("IM 关系对账发现差异%s:%s",
                       "(dry-run,未写入)" if report.dry_run else "", detail)
    else:
        logger.info("IM 关系对账无差异:%s", detail)


def _account_batches(limit: int):
    """按账号 id 升序分批产出用户(keyset 分页,只取 id)。

    参数说明:
        limit: 每批多少个账号。

    返回参数:
        生成器,每次给出一批 ``User`` 实例(只加载 ``id``)。

    使用示例:
        ``for users in _account_batches(500):``(见本模块 ``reconcile``)

    备注信息:
        用 ``id__gt`` 而不是 ``OFFSET``:全表扫描时 OFFSET 会越翻越慢。
        只 ``only("id")``:``im_user_id`` 是 ``u{id}`` 派生的属性,不需要其它列。
    """
    last_id = 0
    while True:
        users = list(get_user_model().objects.filter(id__gt=last_id)
                     .only("id").order_by("id")[:limit])
        if not users:
            return
        yield users
        last_id = users[-1].id


def _pair_truth(ids: list[int]) -> dict[int, set[int]]:
    """本批账号「IM 侧应该有的配对」:有效配对且双方没有互相拉黑。

    参数说明:
        ids: 本批账号 id。

    返回参数:
        ``{账号 id: {对手 id, ...}}``;没有关系的账号不出现在字典里,取用时默认空集。

    使用示例:
        ``pairs = _pair_truth(ids)``(见本模块 ``reconcile``)

    备注信息:
        与 ``im/tasks.py::_pair_expected`` 同一口径:``Match`` 有效且双向无拉黑,**或**两人之间
        存在未 ``closed`` 的 ``BotBinding``(bot 绑定有意不建 ``Match``)。被拉黑的那一对
        **不算**应存在:IM 侧若还留着,本轮会删掉。bot 绑定的那一对不受 ``Block`` 影响 ——
        ``Block`` 是用户之间的产品关系,不会出现在「用户 ↔ bot」上。
    """
    blocked = _blocked_pairs(ids)
    pairs: dict[int, set[int]] = {}
    matches = (Match.objects.filter(Q(user_a_id__in=ids) | Q(user_b_id__in=ids),
                                    unmatched_at__isnull=True)
               .values_list("user_a_id", "user_b_id"))
    for user_a_id, user_b_id in matches:
        if (min(user_a_id, user_b_id), max(user_a_id, user_b_id)) in blocked:
            continue
        pairs.setdefault(user_a_id, set()).add(user_b_id)
        pairs.setdefault(user_b_id, set()).add(user_a_id)
    # 配对真相的第二条:AI 搭子的绑定不等同于 Match(见 bot/models.py),但 IM 侧的
    # im_pair 是绑定/解绑时直接建删的,所以对账必须把它算进来,否则删余会把它们删光。
    bindings = (BotBinding.objects.filter(Q(user_id__in=ids) | Q(instance__user_id__in=ids))
                .exclude(status=BotBinding.Status.CLOSED)
                .values_list("user_id", "instance__user_id"))
    for owner_id, bot_id in bindings:
        pairs.setdefault(owner_id, set()).add(bot_id)
        pairs.setdefault(bot_id, set()).add(owner_id)
    return pairs


def _blocked_pairs(ids: list[int]) -> set[tuple[int, int]]:
    """本批账号相关的拉黑对(按 (小 id, 大 id) 归一,两个方向都算)。

    参数说明:
        ids: 本批账号 id。

    返回参数:
        无序对的集合;配对判断时用它剔除「已拉黑但 Match 行还在」的那一对。

    使用示例:
        ``blocked = _blocked_pairs(ids)``(见本模块 ``_pair_truth``)

    备注信息:
        ``Block`` 是单方向存储(谁拉黑了谁),而配对权限只看「两人之间有没有拉黑」,
        所以这里归一成无序对。id 相同的一对不会出现(模型有 ``blocker != blocked`` 约束)。
    """
    rows = (Block.objects.filter(Q(blocker_id__in=ids) | Q(blocked_id__in=ids))
            .values_list("blocker_id", "blocked_id"))
    return {(min(blocker_id, blocked_id), max(blocker_id, blocked_id))
            for blocker_id, blocked_id in rows}


def _blacklist_truth(ids: list[int]) -> dict[int, set[int]]:
    """本批账号「IM 侧应有的黑名单发起方」:``Block`` 行 + 已解除配对的对方。

    参数说明:
        ids: 本批账号 id。

    返回参数:
        ``{被拉黑账号 id: {发起方 id, ...}}``。

    使用示例:
        ``owners = _blacklist_truth(ids)``(见本模块 ``reconcile``)

    备注信息:
        与 ``im/tasks.py::_blacklist_expected`` 同一口径。方向是「谁把 uid 拉黑了」,
        与 imserver 的 ``blacklist_list`` 同向;「解除配对 = 双向断开」意味着两个方向各记
        一条,所以已解除的配对在这里贡献两条(双方的视角各一条)。
    """
    owners: dict[int, set[int]] = {}
    for blocked_id, blocker_id in (Block.objects.filter(blocked_id__in=ids)
                                   .values_list("blocked_id", "blocker_id")):
        owners.setdefault(blocked_id, set()).add(blocker_id)
    unmatch_rows = (Match.objects.filter(Q(user_a_id__in=ids) | Q(user_b_id__in=ids),
                                         unmatched_at__isnull=False)
                    .values_list("user_a_id", "user_b_id"))
    for user_a_id, user_b_id in unmatch_rows:
        owners.setdefault(user_a_id, set()).add(user_b_id)
        owners.setdefault(user_b_id, set()).add(user_a_id)
    return owners


def _im_peers(lister, user) -> set[int] | None:
    """翻页取完一个账号在 IM 侧的某一份关系列举。

    参数说明:
        lister: ``im_client.pair_list`` 或 ``im_client.blacklist_list``。
        user: 要列举的账号(只用到 ``im_user_id``)。

    返回参数:
        id 集合;任意一页列举失败返回 ``None``。

    使用示例:
        ``actual = _im_peers(im_client.pair_list, user)``(见本模块 ``_reconcile_pairs``)

    备注信息:
        keyset 游标翻页,``next_cursor`` 为 ``0`` 表示到底。失败**不能**当成空集合返回,
        否则补缺会朝「IM 侧什么都没有」的方向把所有关系重推一遍。
    """
    peers: set[int] = set()
    cursor = 0
    while True:
        page = lister(user.im_user_id, cursor=cursor, limit=IM_PAGE_LIMIT)
        if page is None:
            return None
        ids, next_cursor = page
        peers.update(ids)
        if not next_cursor:
            return peers
        cursor = next_cursor


def _reconcile_pairs(user, expected: set[int], report: ReconcileReport) -> None:
    """收敛一个账号的配对关系(补缺 + 删余)。

    参数说明:
        user: 要收敛的账号。
        expected: DB 认为应该存在的对手 id 集合。
        report: 本轮计数,原地累加。

    返回参数:
        无返回值。

    使用示例:
        ``_reconcile_pairs(user, pairs.get(user.id, set()), report)``(见本模块 ``reconcile``)

    备注信息:
        补缺与删余都只发「这一对要重算」的信号(``sync_pair_now``),由它读库决定加还是删;
        本函数不判该加还是该删,避免与任务体形成两套判据。
    """
    actual = _im_peers(im_client.pair_list, user)
    if actual is None:
        report.failed += 1
        logger.warning("账号 %s 的配对列举失败,本轮跳过", user.id)
        return
    missing, extra = expected - actual, actual - expected
    report.pair_missing += len(missing)
    report.pair_extra += len(extra)
    for peers, label in ((missing, "配对补缺"), (extra, "配对删余")):
        for peer_id in sorted(peers):
            if report.dry_run:
                logger.info("对账(dry-run)%s uid=%s peer=%s", label, user.id, peer_id)
                continue
            _count(report, label, f"uid={user.id} peer={peer_id}",
                   im_tasks.sync_pair_now(user.id, peer_id))


def _reconcile_blacklist(user, expected: set[int], report: ReconcileReport) -> None:
    """收敛一个账号「谁把他拉黑了」这一份黑名单(补缺 + 删余)。

    参数说明:
        user: 要收敛的账号(被拉黑的一方)。
        expected: DB 认为应该存在的发起方 id 集合。
        report: 本轮计数,原地累加。

    返回参数:
        无返回值。

    使用示例:
        ``_reconcile_blacklist(user, owners.get(user.id, set()), report)``
        (见本模块 ``reconcile``)

    备注信息:
        方向固定:``blacklist_list`` 回的是「谁把 uid 拉黑了」,所以重算时传参是
        ``(发起方, 本人)``,别把两个位置写反 —— 反了就会去删对方的另一侧。
    """
    actual = _im_peers(im_client.blacklist_list, user)
    if actual is None:
        report.failed += 1
        logger.warning("账号 %s 的黑名单列举失败,本轮跳过", user.id)
        return
    missing, extra = expected - actual, actual - expected
    report.blacklist_missing += len(missing)
    report.blacklist_extra += len(extra)
    for owners, label in ((missing, "黑名单补缺"), (extra, "黑名单删余")):
        for owner_id in sorted(owners):
            if report.dry_run:
                logger.info("对账(dry-run)%s uid=%s owner=%s", label, user.id, owner_id)
                continue
            _count(report, label, f"uid={user.id} owner={owner_id}",
                   im_tasks.sync_blacklist_now(owner_id, user.id))


def _count(report: ReconcileReport, label: str, target: str, ok: bool | None) -> None:
    """登记一次重算的结果:失败与「账号已不存在」都记 warning 并计入 ``failed``。

    参数说明:
        report: 本轮计数,原地累加。
        label: 动作名(``配对补缺`` / ``配对删余`` / ``黑名单补缺`` / ``黑名单删余``)。
        target: 日志里用来定位这一条的 ``uid=… peer=…`` / ``uid=… owner=…``。
        ok: ``sync_*_now`` 的返回值;``None`` 表示有一方账号已不存在。

    返回参数:
        无返回值。

    使用示例:
        ``_count(report, "配对补缺", f"uid={user.id} peer={peer_id}", ok)``(见本模块
        ``_reconcile_pairs``)

    备注信息:
        ``None`` 多半是「IM 侧残留的对端账号已注销」:这类清理归注销路径,本模块只提示、
        不重复实现,所以文案里点明去处。
    """
    if ok is None:
        report.failed += 1
        logger.warning("%s 跳过:%s 有一方账号已不存在(归注销路径)", label, target)
    elif not ok:
        report.failed += 1
        logger.warning("%s 失败:%s", label, target)
