"""后台管理命令:帮助知识库的导入、评测、发布、撤回与回切(搭子扩展 P1)。

用法:
    python manage.py bot_knowledge list
    python manage.py bot_knowledge import --source chatapp/bot/data/knowledge/corpus
    python manage.py bot_knowledge eval --source <dir> --eval-set <json>
    python manage.py bot_knowledge publish --source <dir> --eval-set <json>
    python manage.py bot_knowledge index
    python manage.py bot_knowledge withdraw --slug memory-settings
    python manage.py bot_knowledge rollback --slug memory-settings --article-version 1

约束(spec §3.1):
    - 只接受显式 ``manifest.json`` 列出的本地 Markdown / 纯文本,不抓 URL、不整仓扫描;
    - ``publish`` 必须先过固定评测集(Recall@3 / 拒答率),过不了就留在候选版本不切换;
    - 开关沿用 ``BOT_AGENT_ENABLED`` + ``BotBinding.agent_enabled``,默认关:没开绑定的行为不变。

文件信息:
    文件名称          bot/management/commands/bot_knowledge.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P1:帮助知识库管理命令
"""

import json

from django.core.management.base import BaseCommand, CommandError

from ... import knowledge, knowledge_eval
from ...models import KnowledgeArticle


class Command(BaseCommand):
    """帮助知识库的导入 / 评测 / 发布 / 撤回 / 回切。"""

    help = "帮助知识库:导入候选版本、跑固定评测集、发布、撤回与回切"

    def add_arguments(self, parser):
        """登记位置参数与选项。

        参数说明:
            parser: argparse 的参数解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_knowledge publish --source DIR --eval-set FILE``

        备注信息:
            动作是位置参数(``list`` / ``import`` / ``eval`` / ``publish`` /
            ``withdraw`` / ``rollback``);没给 ``--source`` 的 ``eval`` 评当前发布版本。
        """
        parser.add_argument("action", choices=["list", "import", "eval", "publish", "index",
                                               "withdraw", "rollback"])
        parser.add_argument("--source", default="", help="审核过的帮助文档目录(含 manifest.json)")
        parser.add_argument("--eval-set", default="", help="固定评测集 JSON 路径")
        parser.add_argument("--slug", default="", help="文章代号(撤回 / 回切用)")
        parser.add_argument("--article-version", type=int, default=0, dest="article_version",
                            help="回切 / 发布指定版本")
        parser.add_argument("--candidate", action="store_true", help="评最新候选版本而不是当前发布版本")
        parser.add_argument("--split", default="holdout", help="放行判定用的 split(默认 holdout)")
        parser.add_argument("--json", action="store_true", help="以 JSON 输出指标")

    def handle(self, *args, **options):
        """按动作分派。

        参数说明:
            *args: Django 命令位置参数(未用)。
            **options: 命令选项(见 ``add_arguments``)。

        返回参数:
            无返回值;评测不达标抛 ``CommandError``(退出码非 0)。

        使用示例:
            ``call_command("bot_knowledge", "list")``

        备注信息:
            写操作只走 ``bot/knowledge.py`` 的函数:命令本身不做业务判断,
            免得 CLI 与调用方各有一套口径。
        """
        action = options["action"]
        if action == "list":
            return self._list()
        if action == "import":
            if not options["source"]:
                raise CommandError("import 需要 --source")
            versions = knowledge.import_source(options["source"])
            self.stdout.write(f"已写入候选版本:{json.dumps(versions, ensure_ascii=False)}")
            return None
        if action == "eval":
            return self._eval(options)
        if action == "publish":
            return self._publish(options)
        if action == "index":
            return self._index(options)
        if action == "withdraw":
            if not options["slug"]:
                raise CommandError("withdraw 需要 --slug")
            knowledge.withdraw_article(options["slug"])
            self.stdout.write(f"已撤回:{options['slug']}")
            return None
        if action == "rollback":
            if not options["slug"] or not options["article_version"]:
                raise CommandError("rollback 需要 --slug 与 --article-version")
            knowledge.publish_versions({options["slug"]: int(options["article_version"])})
            self.stdout.write(f"已回切:{options['slug']} → v{options['article_version']}")
            return None
        raise CommandError(f"未知动作:{action}")

    def _list(self):
        """打印全部文章的状态与版本。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_knowledge list``

        备注信息:
            只读摘要:不含正文与片段。
        """
        rows = knowledge.list_articles()
        if not rows:
            self.stdout.write("知识库还没有文章")
            return
        for row in rows:
            self.stdout.write(
                f"{row['slug']}\t{row['status']}\t生效 v{row['published_version']}"
                f"\t最新 v{row['latest_version']}\t{row['title']}")
        return None

    def _eval(self, options):
        """跑固定评测集并打印指标(不达标抛 ``CommandError``)。

        参数说明:
            options: 命令选项(``source`` / ``eval_set`` / ``split`` / ``json``)。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_knowledge eval --source DIR --eval-set FILE``

        备注信息:
            给了 ``--source`` 时先写候选版本再评候选(同样的导入路径,不绕过校验);
            否则评当前发布版本。
        """
        eval_path = options["eval_set"]
        if not eval_path:
            raise CommandError("eval 需要 --eval-set")
        version_map = None
        if options["source"]:
            version_map = knowledge.import_source(options["source"])
        elif options["candidate"]:
            version_map = self._candidate_versions() or None
        else:
            key = knowledge.current_version_key()
            if key:
                knowledge.build_vector_index(key)
        doc = knowledge_eval.load_eval_set(eval_path)
        metrics = knowledge_eval.run(doc, version_map=version_map)
        if options["json"]:
            self.stdout.write(json.dumps(metrics, ensure_ascii=False, indent=2))
        else:
            self.stdout.write(knowledge_eval.render(metrics, options["split"]))
        if not knowledge_eval.passes(metrics, options["split"]):
            raise CommandError("评测未达放行线:不切换生效版本")
        return None

    def _publish(self, options):
        """导入候选 → 评测 → 达标后原子切换生效版本。

        参数说明:
            options: 命令选项(``source`` / ``eval_set`` / ``slug`` / ``version`` / ``split``)。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_knowledge publish --source DIR --eval-set FILE``
            ``python manage.py bot_knowledge publish --slug memory-settings --article-version 2``

        备注信息:
            给 ``--slug`` + ``--article-version`` 时直接切换那个已存在的版本(回切 / 手工发布);
            否则必须给 ``--source`` 与 ``--eval-set``:评测不过就不切,候选版本留在库里。
        """
        if options["slug"] and options["article_version"]:
            knowledge.publish_versions({options["slug"]: int(options["article_version"])})
            self.stdout.write(f"已发布:{options['slug']} → v{options['article_version']}")
            return None
        if not options["source"] or not options["eval_set"]:
            raise CommandError("publish 需要 --source 与 --eval-set(或 --slug 与 --article-version)")
        versions = knowledge.import_source(options["source"])
        doc = knowledge_eval.load_eval_set(options["eval_set"])
        metrics = knowledge_eval.run(doc, version_map=versions)
        if options["json"]:
            self.stdout.write(json.dumps(metrics, ensure_ascii=False, indent=2))
        else:
            self.stdout.write(knowledge_eval.render(metrics, options["split"]))
        if not knowledge_eval.passes(metrics, options["split"]):
            raise CommandError("评测未达放行线:候选版本已保存但未切换")
        knowledge.publish_versions(versions)
        self.stdout.write(f"已切换生效版本:{json.dumps(versions, ensure_ascii=False)}")
        return None

    def _candidate_versions(self) -> dict[str, int]:
        """取全部文章的最新候选版本(``eval --candidate`` 语义)。

        返回参数:
            ``{slug: latest_version}``;没有任何候选时为空字典。

        使用示例:
            ``version_map = self._candidate_versions()``(见 ``_eval``)

        备注信息:
            只给 ``eval`` 用:评测候选版本不等于发布,发布还要过 ``publish`` 的门。
        """
        return {article.slug: article.latest_version
                for article in KnowledgeArticle.objects.filter(latest_version__gt=0)}

    def _index(self, options):
        """为当前发布版本(或指定文章的指定版本)建向量索引。

        参数说明:
            options: 命令选项(``slug`` / ``article_version``)。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py bot_knowledge index``
            ``python manage.py bot_knowledge index --slug memory-settings --article-version 2``

        备注信息:
            索引是幂等的(点 id 由版本指纹与片段派生);``publish`` 时会自动为候选版本建索引。
        """
        if options["slug"] and options["article_version"]:
            version_map = {article.slug: article.published_version
                           for article in KnowledgeArticle.objects.filter(
                               published_version__gt=0)}
            version_map[options["slug"]] = int(options["article_version"])
            count = knowledge.build_vector_index(knowledge.version_key_for(version_map),
                                                 version_map=version_map)
        else:
            key = knowledge.current_version_key()
            if not key:
                raise CommandError("还没有已发布版本:先 publish")
            count = knowledge.build_vector_index(key)
        self.stdout.write(f"已建向量索引:{count} 个片段")
        return None
