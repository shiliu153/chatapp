"""``bot_eval_compare``:比较两份匿名回放 JSON，输出两版配对差异。

用于 P1-A 的离线比较:读取基线 / 候选的匿名文档，按用例、变体、重复与轮次配对，
输出改善 / 持平 / 退步 / 缺证及分母，并标注是否仅模型身份不同(可归因)。

关联文档:
    - 差异算法:``bot/eval_compare.py``
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§3.1)

文件信息:
    文件名称          bot/management/commands/bot_eval_compare.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-A 两版匿名报告配对差异命令
"""

import json
from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from bot import eval_compare


class Command(BaseCommand):
    """比较两份匿名回放 JSON，输出配对差异(JSON)。"""

    help = "比较基线与候选匿名回放 JSON，输出改善/持平/退步/缺证与归因判定"

    def add_arguments(self, parser):
        """声明命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_eval_compare base.json cand.json --out diff.json``
        """
        parser.add_argument("baseline", help="基线匿名回放 JSON 路径")
        parser.add_argument("candidate", help="候选匿名回放 JSON 路径")
        parser.add_argument("--out", default=None, help="把差异 JSON 另存到该路径")

    def handle(self, *args, **options):
        """读取两份文档并输出配对差异。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(``baseline`` / ``candidate`` / ``out``)。

        返回参数:
            无返回值;文件缺失或 JSON 不合法时抛 ``CommandError``。

        使用示例:
            ``python manage.py bot_eval_compare base.json cand.json``
        """
        docs = []
        for label in ("baseline", "candidate"):
            path = Path(str(options.get(label) or ""))
            try:
                payload = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise CommandError(f"{label} 文档读取失败:{exc}") from exc
            if not isinstance(payload, dict):
                raise CommandError(f"{label} 文档必须是 JSON 对象")
            docs.append(payload)
        diff = eval_compare.compare_docs(docs[0], docs[1])
        text = json.dumps(diff, ensure_ascii=False, indent=2)
        if options.get("out"):
            Path(str(options["out"])).write_text(text, encoding="utf-8")
        self.stdout.write(text)
