"""``bot_persona_eval``:用真实模型跑搭子人设的固定身份评测。

为什么要有这个命令:人设是否稳、会不会自曝模型名,只能靠真实模型验证。
每次改 prompt / 换模型后跑一遍;不通过就回滚或调参,不要等用户偶遇。
命令只在运维执行,不写库、不发消息。

关联文档:
    - 评测问题与判定:``bot/persona_eval.py``
    - 人设注入:``bot/agent/prompts.py::persona_block`` / ``identity_anchor``
"""

from django.core.management.base import BaseCommand, CommandError

from bot import persona_eval, services
from bot.agent.models import build_chat_model
from bot.models import BotBinding, BotModelConfig


class Command(BaseCommand):
    """对一条绑定跑固定身份问题集,不通过返回非 0。"""

    help = "用真实模型跑搭子人设的固定身份问答评测(不写库、不发消息)"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_persona_eval --binding-id 1``

        备注信息:
            不传 ``--binding-id`` 时取第一条 active 绑定;不传 ``--config-id`` 时用默认模型配置。
        """
        parser.add_argument("--binding-id", type=int, default=None,
                            help="要评测的 BotBinding 主键;省略取第一条 active 绑定")
        parser.add_argument("--config-id", type=int, default=None,
                            help="评测用的 BotModelConfig 主键;省略用默认配置")
        parser.add_argument("--dialogue", action="store_true",
                            help="改跑合成的场景与偏好用例，检查原始 JSON 和关键短语，不读取真实聊天历史")

    def handle(self, *args, **options):
        """跑评测并打印逐题结果与通过率。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项,用到 ``binding_id`` 与 ``config_id``。

        返回参数:
            无返回值;有任何一题不通过时抛 ``CommandError``(进程退出码非 0)。

        使用示例:
            ``python manage.py bot_persona_eval --binding-id 3 --config-id 1``

        备注信息:
            会真的调模型网关,产生少量 token 用量;不写 ``BotTurn``,不影响用户会话。
        """
        binding_id = options.get("binding_id")
        query = BotBinding.objects.select_related(
            "instance", "instance__persona", "instance__user")
        if binding_id is not None:
            binding = query.filter(pk=int(binding_id)).first()
            if binding is None:
                raise CommandError(f"绑定 #{binding_id} 不存在")
        else:
            binding = query.filter(status=BotBinding.Status.ACTIVE).order_by("id").first()
            if binding is None:
                raise CommandError("没有 active 绑定可评测;请先绑定一个搭子或传 --binding-id")
        config_id = options.get("config_id")
        if config_id is not None:
            config = BotModelConfig.objects.filter(pk=int(config_id)).first()
            if config is None:
                raise CommandError(f"模型配置 #{config_id} 不存在")
        else:
            config = services.default_config()
            if config is None:
                raise CommandError("没有可用的模型配置;先用 bot_set_model 配一条")
        model = build_chat_model(config)
        try:
            questions = persona_eval.DIALOGUE_QUESTIONS if options["dialogue"] else persona_eval.QUESTIONS
            results = persona_eval.evaluate(binding, model=model, questions=questions,
                                            strict_json=options["dialogue"])
        except persona_eval.PersonaEvalUnavailable as exc:
            raise CommandError(str(exc)) from exc
        for item in results:
            mark = "OK" if item["ok"] else "FAIL"
            self.stdout.write(
                f"[{mark}] {item['question']} -> {' / '.join(item['bubbles']) or '(空)'}")
            for problem in item["problems"]:
                self.stdout.write(f"    - {problem}")
            if not item["ok"]:
                self.stdout.write(f"    原始返回: {item['raw']}")
        summary = persona_eval.summarize(results)
        text = (f"人设评测(binding={binding.pk}, config={config.pk}, "
                f"model={config.chat_model}):{summary['passed']}/{summary['total']} 通过")
        if summary["failed"]:
            raise CommandError(text + ";有未通过项,请检查 prompt 或模型")
        self.stdout.write(self.style.SUCCESS(text))
