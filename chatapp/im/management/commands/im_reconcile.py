"""``im_reconcile``:把 IM 侧的配对 / 黑名单与数据库真相做双向对账。

什么时候用:关系变更的信号可能丢(队列丢投递、worker 停止消费、旧任务重试),IM 侧的
配对权限与黑名单就会与库里不一致。本命令按**数据库真相**收敛 IM 侧 —— 先补缺(DB 有、IM
没有),再删多余(IM 有、DB 没有)。

与 ``im_sync_pairs`` 的分工:

- ``im_sync_pairs`` 是**一次性回填**入口(imserver 开始校验配对的那次上线),只把有效配对
  单向推过去,不管黑名单,也不删多余;跑完就不必再跑。
- ``im_reconcile`` 是**日常对账**入口,双向、同时管配对与黑名单,给 cron / Celery beat 每天
  跑一次。两者调的函数不同,不要拿 ``im_sync_pairs`` 当对账用。

关联文档:
    - 契约:docs/superpowers/archive/specs/2026-12-11-s3-relation-sync-reconcile-design.md(§3.2)
    - 命令手册:docs/standards/dev-commands.md

文件信息:
    文件名称          im/management/commands/im_reconcile.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-11        shiliu655          S3 关系同步:双向对账命令
"""

from django.core.management.base import BaseCommand

from im.reconcile import LEGS, reconcile


class Command(BaseCommand):
    """跑一轮关系对账并打印差异计数。"""

    help = "把 IM 侧的配对 / 黑名单与数据库真相双向对账(补缺 + 删多余)"

    def add_arguments(self, parser):
        """注册命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py im_reconcile --dry-run --only pairs``(见
            ``docs/standards/dev-commands.md``)

        备注信息:
            ``--limit`` 是**每批账号数**(不是总条数):命令会把账号全集分批跑完,批大小只影响
            单次查询与翻页的粒度。``--only`` 的取值与 ``im/reconcile.py::LEGS`` 同一来源。
        """
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印差异,不写 imserver")
        parser.add_argument("--limit", type=int, default=None,
                            help="每批处理的账号数(缺省 500)")
        parser.add_argument("--only", choices=LEGS, default=None,
                            help="只跑配对(pairs)或只跑黑名单(blacklist)")

    def handle(self, *args, **options):
        """跑对账并按四条腿打印计数。

        参数说明:
            *args: 位置参数,未使用。
            **options: 已解析的命令行参数(``dry_run`` / ``limit`` / ``only``)。

        返回参数:
            无返回值;汇总行写到标准输出。

        使用示例:
            ``python manage.py im_reconcile --dry-run``(上线前先看差异真实规模)

        备注信息:
            差异与失败数都体现为 warning 级输出与 ``logger.warning``:有差异说明信号链漏过,
            需要人看。命令始终以 0 退出 —— 差异是「要人判断」而不是「命令执行失败」,
            让 cron 把它当失败会掩盖真正的运行错误。
        """
        report = reconcile(dry_run=options["dry_run"], limit=options["limit"],
                           only=options["only"])
        style = self.style.WARNING if (report.diffs or report.failed) else self.style.SUCCESS
        prefix = "对账(dry-run)" if report.dry_run else "对账完成"
        self.stdout.write(style(
            f"{prefix}:账号 {report.accounts},"
            f"配对 补 {report.pair_missing} / 删 {report.pair_extra},"
            f"黑名单 补 {report.blacklist_missing} / 删 {report.blacklist_extra},"
            f"失败 {report.failed}"))
