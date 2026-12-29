"""``bot_agent_replay``:整轮对话回放执行器命令，支持核心集与完整试评表。

命令只在评测 / 运维时执行:脚本模式用假模型、假嵌入与内存 Qdrant(不出网),
真实模式用默认模型配置(``--model real``,单测不跑)。所有夹具在事务内建并回滚,
不碰真实聊天、真实记忆与生产库。

关联文档:
    - 执行器与用例定义:``bot/agent/replay.py``
    - 匿名记录 schema:``bot_agent_replay/v1``

文件信息:
    文件名称          bot/management/commands/bot_agent_replay.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-26        shiliu153          首期 8 个核心用例的整轮回放命令
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from bot import evaluation
from bot.agent import replay


class Command(BaseCommand):
    """跑整轮对话回放用例,输出匿名逐轮记录(``--json`` 导出结构化文档)。"""

    help = "跑 AI 搭子整轮对话回放，默认核心集，--all 覆盖完整试评表"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 的解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_agent_replay --case D01 --json``

        备注信息:
            ``--case`` 可重复也可逗号分隔;``--repeat`` 只用于观察稳定性,不挑最好一次;
            ``--model real`` 需要库里已有默认模型配置,单测一律用默认 ``scripted``。
        """
        group = parser.add_mutually_exclusive_group()
        group.add_argument("--case", action="append", default=None,
                           help="用例编号及其全部变体，可重复或逗号分隔，如 D01,T01")
        group.add_argument("--all", action="store_true",
                           help="全部本地与改编题，含独立变体，K03 和 T03 强制请求使用受控脚本")
        group.add_argument("--suite", choices=tuple(replay.SUITES),
                           help="local 原试评表，public 两个公开改编集，或单选 longmemeval、bfcl、dates")
        parser.add_argument("--json", action="store_true",
                            help="按匿名 JSON 文档输出(默认输出逐轮摘要文本)")
        parser.add_argument("--repeat", type=int, default=1,
                            help="每个用例重复跑几次(默认 1;正式对比建议 3 次交替)")
        parser.add_argument("--model", choices=("scripted", "real"), default="scripted",
                            help="模型注入模式:scripted 假模型(默认) / real 默认配置真实模型")
        parser.add_argument("--config-id", type=int, default=None,
                            help="真实模式显式指定模型配置主键(不改全局默认，必须已启用)")
        parser.add_argument("--out", default=None,
                            help="把匿名 JSON 文档另存到该路径(仍需 --json 才打印到 stdout)")

    def handle(self, *args, **options):
        """执行回放并输出匿名记录。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(``case`` / ``json`` / ``repeat`` / ``model`` /
                ``config_id`` / ``out``)。

        返回参数:
            无返回值;用例跑出 fail 不抛异常(判定结果本身是评测产出)。

        使用示例:
            ``python manage.py bot_agent_replay --case K01 --json --out /tmp/k01.json``

        备注信息:
            参数不合法或真实模式缺少模型配置时抛 ``CommandError``;输出不含提示全文、
            原始模型返回、记忆原文、检索原文、工具参数与凭据。
        """
        raw_repeat = options.get("repeat")
        repeat = 1 if raw_repeat is None else int(raw_repeat)
        if repeat < 1:
            raise CommandError("--repeat 必须 >= 1")
        model_mode = str(options.get("model") or "scripted")
        case_ids = options.get("case")
        if options.get("all"):
            case_ids = replay.ALL_CASE_IDS
        elif options.get("suite"):
            case_ids = replay.SUITES[options["suite"]]
        try:
            result = evaluation.evaluate("replay:local", case_ids=case_ids,
                                         repeat=repeat, model_mode=model_mode,
                                         config_id=options.get("config_id"))
            doc = result["data"]
        except ValueError as exc:
            raise CommandError(str(exc)) from exc
        except replay.ReplayUnavailable as exc:
            raise CommandError(str(exc)) from exc
        if options.get("out"):
            path = Path(str(options["out"]))
            path.write_text(json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8")
        if options.get("json"):
            self.stdout.write(json.dumps(doc, ensure_ascii=False, indent=2))
        else:
            self.stdout.write(result["text"])
