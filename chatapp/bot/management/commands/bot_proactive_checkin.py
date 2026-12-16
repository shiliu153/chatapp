"""``bot_proactive_checkin``:跑一遍主动消息扫描,或只打印「命中 / 跳过原因」。

两个用途:

1. **代 beat**:服务器上目前没有常驻 beat(见 ``config/settings.py`` 的说明),
   把本命令挂进 crontab(每 30 分钟)就等价于 beat 里的 ``bot-proactive-checkin``,
   两者调的是同一个 ``bot.tasks.proactive_checkin``;
2. **线上排查**:``--dry-run`` 逐条打印每个 active 绑定这一轮为什么发、为什么不发,
   一条消息都不发、一个字都不写库 —— 排查「为什么他没收到」时不用猜。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§5.9)

文件信息:
    文件名称          bot/management/commands/bot_proactive_checkin.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:主动消息扫描与排查命令
"""

from django.core.management.base import BaseCommand
from django.utils import timezone

from bot import services, tasks
from bot.models import BotBinding


class Command(BaseCommand):
    """跑一次主动消息扫描,或只打印判定结果。"""

    help = "跑一次主动消息扫描(默认只排队);--dry-run 只打印每个绑定的命中 / 跳过原因,不发任何消息"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_proactive_checkin --dry-run``

        备注信息:
            ``--dry-run`` 列的是**全部 active 绑定**(不只是 SQL 候选):排查时最想知道的
            恰恰是「他明明沉默 5 小时了为什么没发」,而这类绑定会被候选查询直接排除;
            判定本身仍走 ``tasks.evaluate_proactive``,与线上是同一份实现。
        """
        parser.add_argument("--dry-run", action="store_true",
                            help="只打印判定结果,不发消息、不写库、不排队")
        parser.add_argument("--binding-id", type=int, default=None,
                            help="只看这一条绑定(排查单个用户时用)")
        parser.add_argument("--limit", type=int, default=500,
                            help="--dry-run 最多列多少条,防止刷屏(默认 500)")

    def handle(self, *args, **options):
        """执行扫描或打印判定清单。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``dry_run`` / ``binding_id`` / ``limit``。

        返回参数:
            无返回值;结果打印到 stdout。

        使用示例:
            ``python manage.py bot_proactive_checkin --dry-run --binding-id 12``

        备注信息:
            真实扫描(不加 ``--dry-run``)只把候选排进 ``bot`` 队列,自己不生成内容 ——
            与 beat 完全同一条路径,命令卡住也不代表发送卡住。
        """
        if options.get("dry_run"):
            self._dry_run(options.get("binding_id"), int(options.get("limit") or 500))
            return
        binding_id = options.get("binding_id")
        outcome = tasks.proactive_checkin(binding_id)
        self.stdout.write(self.style.SUCCESS(f"主动消息扫描:{outcome}"))

    def _dry_run(self, binding_id, limit):
        """打印判定清单(不发、不写、不排队)。

        参数说明:
            binding_id: 只判这一条;``None`` 判全部 active 绑定。
            limit: 最多打印多少条。

        返回参数:
            无返回值。

        使用示例:
            ``self._dry_run(None, 500)``(见 ``handle``)

        备注信息:
            每行格式 ``binding#<id> 用户<id>→bot<id> ⟶ 命中 / 跳过:原因(说明)``,
            末尾一行汇总。``now`` 只取一次,整张表里的「多久没聊」才有统一的基准。
        """
        now = timezone.now()
        config = services.default_config()
        bindings = BotBinding.objects.select_related("instance").order_by("pk")
        if binding_id is not None:
            bindings = bindings.filter(pk=binding_id)
        else:
            bindings = bindings.filter(status=BotBinding.Status.ACTIVE)
        quiet = services.in_quiet_hours(now)
        model_ok = services.llm_available(config)
        prefix = "[dry-run] "
        self.stdout.write(
            f"{prefix}扫描时刻 {timezone.localtime(now):%Y-%m-%d %H:%M}"
            f";静默时段 {'是' if quiet else '否'}"
            f";模型 {'可用' if model_ok else '不可用'}"
        )
        hit = skipped = 0
        for binding in bindings[:max(1, int(limit))]:
            reason, detail = tasks.evaluate_proactive(binding, config=config, now=now)
            sent_today = services.proactive_count_today(binding.pk)
            head = (f"  binding#{binding.pk} 用户{binding.user_id}"
                    f"→bot{binding.instance.user_id}({binding.status}"
                    f",今日 {sent_today} 条)")
            if reason:
                skipped += 1
                self.stdout.write(f"{prefix}{head} 跳过:{tasks.PROACTIVE_REASONS.get(reason, reason)}"
                                  f" —— {detail}")
            else:
                hit += 1
                self.stdout.write(self.style.SUCCESS(f"{prefix}{head} 命中:会发一条 —— {detail}"))
        self.stdout.write(f"{prefix}汇总:命中 {hit} 条 / 跳过 {skipped} 条(未发任何消息)")
