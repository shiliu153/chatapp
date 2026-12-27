"""独立运行记忆抽取和向量召回测评，默认脚本模型与内存 Qdrant。"""

import json

from django.core.management.base import BaseCommand, CommandError

from bot import eval_data, evaluation


class Command(BaseCommand):
    """输出逐例 JSONL，最后一行是各组命中数与分母。"""

    help = "测评合成聊天的记忆读写和固定语料的召回。--real 将调用收费模型并创建临时集合。"

    def add_arguments(self, parser):
        """注册参数。

        参数说明:
            parser: Django 命令行解析器。
        """
        parser.add_argument("--real", action="store_true", help="使用默认模型和远程临时 Qdrant 集合")
        parser.add_argument("--suite", choices=("extract", "recall", "contrast", "all"), default="all")

    def handle(self, *args, **options):
        """运行串行测评。

        参数说明:
            args: 未使用的位置参数。
            options: 实时模式和选定的测评组。
        """
        def emit(row):
            self.stdout.write(json.dumps(row, ensure_ascii=False))
            self.stdout.flush()

        chosen = None if options["suite"] == "all" else [options["suite"]]
        sources = [eval_data.EVAL_DIR / name
                   for name in eval_data.category_files("memory", chosen)]
        result = evaluation.evaluate(sources, real=options["real"], emit=emit)
        if result["data"].get("leaks"):
            raise CommandError("召回结果包含其他绑定或过期记忆")
