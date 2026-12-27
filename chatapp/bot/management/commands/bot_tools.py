"""``bot_tools``:查看内置工具登记表,并验证模型配置的原生工具调用能力。

为什么要有这个命令:``BotModelConfig.tools_verified`` 默认 False —— 没有验证过的模型
配置拿不到任何工具(spec §5「为实际使用的模型配置验证原生工具能力,验证失败时保留普通
对话与 RAG」)。验证要打真模型网关,所以只在运维命令里做,响应路径绝不碰第三方。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§5)
    - 运维手册:docs/ops/bot-tools.md

文件信息:
    文件名称          bot/management/commands/bot_tools.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P2:工具登记表与原生工具能力验证命令
"""

from django.core.management.base import BaseCommand, CommandError

from bot import services
from bot.agent import tools
from bot.agent.models import verify_native_tools
from bot.models import BotModelConfig


class Command(BaseCommand):
    """列出内置工具,或对一个模型配置执行原生工具能力验证。"""

    help = "查看内置工具登记表 / 验证模型配置的原生工具调用能力"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_tools list``
            ``python manage.py bot_tools verify --config-id 1``

        备注信息:
            ``verify`` 会真的调一次模型网关(要打模型流量);不指定 ``--config-id`` 时
            用默认配置。验证结果写回 ``BotModelConfig.tools_verified``。
        """
        parser.add_argument("action", choices=["list", "verify"],
                            help="list=查看登记表;verify=验证原生工具能力")
        parser.add_argument("--config-id", type=int, default=None,
                            help="verify 用的模型配置 id;默认取当前默认配置")

    def handle(self, *args, **options):
        """执行 list 或 verify 并打印结果。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``action`` 与 ``config_id``。

        返回参数:
            无返回值;输出逐行工具信息或验证结论。

        使用示例:
            ``python manage.py bot_tools list``

        备注信息:
            不打印任何密钥与请求参数:验证只回一行可用 / 不可用。
        """
        action = options.get("action")
        if action == "list":
            for spec in tools.all_tools():
                self.stdout.write(
                    f"{spec.name} v{spec.version} status={spec.status} type={spec.executor_type} "
                    f"scenarios={','.join(spec.scenarios)} "
                    f"timeout={spec.timeout_seconds}s max_result_tokens={spec.max_result_tokens} "
                    f"scope={spec.data_scope}")
                self.stdout.write(f"  {spec.description}")
            self.stdout.write(self.style.SUCCESS(
                f"共 {len(tools.all_tools())} 个内置工具(策略版本 {tools.POLICY_VERSION})"))
            return
        config_id = options.get("config_id")
        if config_id is not None:
            config = BotModelConfig.objects.filter(pk=int(config_id)).first()
            if config is None:
                raise CommandError(f"模型配置 #{config_id} 不存在")
        else:
            config = services.default_config()
            if config is None:
                raise CommandError("没有可用的模型配置;先用 bot_set_model 配一条")
        ok = verify_native_tools(config)
        if ok:
            self.stdout.write(self.style.SUCCESS(
                f"配置 #{config.pk}({config.chat_model})原生工具调用可用,已写 tools_verified=True"))
            return
        self.stdout.write(self.style.WARNING(
            f"配置 #{config.pk}({config.chat_model})验证失败:保留普通对话与 RAG,"
            "不向它提供工具(已写 tools_verified=False)"))
