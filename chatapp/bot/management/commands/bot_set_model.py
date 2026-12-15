"""``bot_set_model``:把模型地址、模型 id 与 API key 加密写进 ``BotModelConfig``。

**key 不进 ``.env``、不进代码、不进日志**:命令从 ``--api-key`` / 环境变量
``BOT_SET_MODEL_API_KEY`` / 交互式输入三处取,加密后只写库;输出只打指纹。

设计要点:
    1. 幂等:同一个 ``(base_url, model)`` 组合存在就更新那一行,不会每次跑出一堆重复配置;
    2. 设默认**在代码里**做(先把别人的 ``is_default`` 置 0):MySQL 不建条件唯一索引,
       库层面拦不住两条默认;
    3. 没有 ``BOT_SECRET_KEY`` 就拒绝写入 —— 不允许「先存明文,回头再加密」。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§8.7)

文件信息:
    文件名称          bot/management/commands/bot_set_model.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型配置写入
    2026-12-12        shiliu153          S8:写入前过出站白名单与 SSRF 判定
"""

import getpass
import os

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from bot import crypto, outbound
from bot.models import BotModelConfig

ENV_KEY = "BOT_SET_MODEL_API_KEY"
DEFAULT_BASE_URL = "https://wb.shiliu153.me/v1"
DEFAULT_MODEL = "cn:hy4flash-free"


class Command(BaseCommand):
    """加密写入模型配置(默认设为默认配置)。"""

    help = "加密写入 BotModelConfig:--base-url / --model / --api-key(key 也可用环境变量或交互输入)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_set_model --api-key sk-xxx``

        备注信息:
            ``--api-key`` 会留在 shell 历史里;更安全的两种写法是环境变量
            ``BOT_SET_MODEL_API_KEY`` 或直接省略该参数走交互式输入。
        """

        parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="OpenAI 兼容的 base_url")
        parser.add_argument("--model", default=DEFAULT_MODEL, help="对话模型 id")
        parser.add_argument("--api-key", default="", help="明文密钥(不推荐:会留在 shell 历史)")
        parser.add_argument("--provider", default="openai_compatible", help="供应商枚举")
        parser.add_argument("--temperature", type=float, default=None, help="采样温度")
        parser.add_argument("--max-output-tokens", type=int, default=None, help="单轮输出上限")
        parser.add_argument("--no-default", action="store_true", help="不设成默认配置")
        parser.add_argument("--disable", action="store_true", help="写入后停用这条配置")

    def handle(self, *args, **options):
        """执行写入。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项。

        返回参数:
            无返回值;缺 ``BOT_SECRET_KEY`` 或拿不到 key 时抛 ``CommandError``。

        使用示例:
            ``python manage.py bot_set_model --api-key "$KEY" --no-default``

        备注信息:
            输出只有掩码指纹,任何分支都不会把明文打到 stdout 或日志里。
            ``base_url`` 与运营页同一份出站判定(``bot/outbound.py``):不在
            ``BOT_LLM_ALLOWED_HOSTS`` 里、或解析到内网地址时直接 ``CommandError``。
        """
        if not crypto.has_secret_key():
            raise CommandError(
                "BOT_SECRET_KEY 未配置:先把它写进 .env(32+ 随机字符),否则无法加密密钥")

        api_key = str(options.get("api_key") or os.getenv(ENV_KEY) or "").strip()
        if not api_key:
            api_key = getpass.getpass("模型 API key(输入不回显):").strip()
        if not api_key:
            raise CommandError("没有拿到 API key:用 --api-key、环境变量或交互输入给一个")

        base_url = str(options["base_url"]).rstrip("/")
        model = str(options["model"]).strip()
        if not base_url or not model:
            raise CommandError("base-url 与 model 都不能为空")
        # 命令行是「入库」的另一条入口:守卫在运营页与 worker 各判一次,这里也要判,
        # 否则绕过运营页直接写库就能塞进内网地址(真正发请求前仍会再挡一次,但那时
        # 库里已经有一条不能用的配置,排障会先从「模型为什么不通」开始)。
        try:
            outbound.validate_base_url(base_url)
        except outbound.OutboundRejected as exc:
            raise CommandError(f"base-url 被出站守卫拒绝({exc.reason}):{exc.message}") from exc

        cipher = crypto.encrypt_secret(api_key)
        with transaction.atomic():
            row = (BotModelConfig.objects
                   .filter(chat_base_url=base_url, chat_model=model)
                   .order_by("-updated_at").first())
            if row is None:
                row = BotModelConfig(chat_base_url=base_url, chat_model=model)
            row.provider = str(options["provider"])
            row.chat_api_key_cipher = cipher
            if options.get("temperature") is not None:
                row.temperature = float(options["temperature"])
            if options.get("max_output_tokens") is not None:
                row.max_output_tokens = int(options["max_output_tokens"])
            row.enabled = not bool(options.get("disable"))
            row.save()
            if not options.get("no_default"):
                BotModelConfig.objects.exclude(pk=row.pk).update(is_default=False)
                row.is_default = True
                row.save(update_fields=["is_default"])

        self.stdout.write(self.style.SUCCESS(
            f"已写入配置 #{row.pk}:{row.chat_model} @ {row.chat_base_url};"
            f"密钥 {crypto.mask_secret(row.chat_api_key_cipher)};"
            f"{'默认' if row.is_default else '非默认'}/{'启用' if row.enabled else '停用'}"))
