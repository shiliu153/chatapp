"""``bot_retry_turn``:人工重发某一轮失败的回复(设计稿 §8.4)。

什么时候用它:``BotTurn`` 停在 ``failed``(IM 发不出去、密钥解不开、模型抽风),
而这一轮的正文其实已经生成好了 —— 重发只需再走一次发送,不必再花一次模型调用。
``bot/tasks.py`` 的 ``_respond`` 本来就带这条路:``bot_text`` 非空时直接复用,
所以这个命令只负责「把状态推回 pending 再交给它」。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§8.4)

文件信息:
    文件名称          bot/management/commands/bot_retry_turn.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P1:人工重发某一轮
"""

from django.core.management.base import BaseCommand, CommandError

from bot import tasks
from bot.models import BotBinding, BotTurn, BotTurnDelivery

#: 允许重发的失败/待恢复状态:``failed`` 与 ``deferred``;``sent`` 只在 ``--force`` 下允许
RETRYABLE = (BotTurn.Status.FAILED, BotTurn.Status.DEFERRED)


class Command(BaseCommand):
    """把某一轮推回 pending 并重新走一次发送。"""

    help = "人工重发某一轮失败的 bot 回复(发送失败时用;不重新调模型)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_retry_turn 128 --force``

        备注信息:
            ``--force`` 允许对非 ``failed`` 的轮次动手(例如 ``sent`` 但用户说没收到),
            这是唯一能重发已发出轮次的口子,所以它必须显式给。
        """
        parser.add_argument("turn_id", type=int, help="BotTurn 主键")
        parser.add_argument("--force", action="store_true",
                            help="允许重发非 failed 的轮次(默认只认 failed)")

    def handle(self, *args, **options):
        """执行重发并打印结果。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``turn_id`` 与 ``force``。

        返回参数:
            无返回值;结果打印为本次 ``_respond`` 的终态。

        使用示例:
            ``python manage.py bot_retry_turn 128``

        备注信息:
            四个前置检查各自对应一种「重发没有意义」的情形:轮次不存在、绑定已结束、
            状态不可重发、没有可复用的正文也没有模型可用(那会变成一次新的生成,
            而重发命令不该偷偷花钱)。
        """
        turn_id = int(options["turn_id"])
        force = bool(options.get("force"))
        turn = (BotTurn.objects.select_related("binding__instance", "binding__instance__persona")
                .filter(pk=turn_id).first())
        if turn is None:
            raise CommandError(f"没有这一轮:#{turn_id}")
        binding = turn.binding
        if binding.status != BotBinding.Status.ACTIVE:
            raise CommandError(f"绑定 #{binding.pk} 已结束({binding.status}),重发没有意义")
        if turn.status not in RETRYABLE and not force:
            raise CommandError(
                f"轮次状态是 {turn.status},只重发 failed/deferred(要强制重发加 --force)")
        has_deliveries = BotTurnDelivery.objects.filter(turn=turn).exists()
        if not str(turn.bot_text or "").strip() and not has_deliveries:
            raise CommandError("这一轮没有可复用的正文:重发会变成一次新的生成,"
                               "请用 imserver 的事件重投或等用户再发一条")

        turn.status = BotTurn.Status.PENDING
        turn.error = ""
        turn.save(update_fields=["status", "error", "updated_at"])
        outcome = tasks._respond(binding, turn)      # noqa: SLF001  与 handle_turn 同一条链路
        self.stdout.write(self.style.SUCCESS(f"重发完成:turn#{turn.pk} → {outcome}"))
