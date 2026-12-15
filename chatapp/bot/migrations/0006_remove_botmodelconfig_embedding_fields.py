"""删掉 ``BotModelConfig`` 上四个从未接通的 embedding 字段。

设计要点:
    1. **先证伪再删**(代码安全与架构审查「架构复杂度」第二条,#743):``embedding_base_url`` /
       ``embedding_api_key_cipher`` / ``embedding_model`` / ``embedding_dim`` 自 0001 起只是
       建了列,全仓没有任何读写 —— 没有命令、运维页、序列化器或 worker 碰它们,数据必然是空的;
    2. 记忆检索的真实实现是「Qdrant 拉文档 + Python 字符打分」,不调 embedding,见
       ``bot/memory.py`` 模块 docstring;
    3. 反向迁移把四列按原定义加回去(默认值与 ``0001_initial`` 一致),回滚到旧代码时表结构对得上。

关联文档:
    - 设计与升级路径:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md §0.2 / §8.7
    - 审查报告:docs/reports/2026-12-10-code-security-architecture-review.md「架构复杂度」第二条
"""

from django.db import migrations


class Migration(migrations.Migration):
    """移除四个 embedding 字段。

    备注信息:
        只删列,不删数据:四列在旧数据里都是空值(Django 默认 ``""`` / ``NULL``),
        删列不会丢任何运营配置。
    """

    dependencies = [
        ("bot", "0005_bot_ops_permissions"),
    ]

    operations = [
        migrations.RemoveField(model_name="botmodelconfig", name="embedding_base_url"),
        migrations.RemoveField(model_name="botmodelconfig", name="embedding_api_key_cipher"),
        migrations.RemoveField(model_name="botmodelconfig", name="embedding_model"),
        migrations.RemoveField(model_name="botmodelconfig", name="embedding_dim"),
    ]
