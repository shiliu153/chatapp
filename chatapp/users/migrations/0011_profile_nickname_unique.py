"""昵称唯一:``NULLIF(nickname,'')`` 上的唯一索引 + 存量重名清洗。

为什么是函数索引:MySQL 不支持部分唯一索引(``UNIQUE ... WHERE ...``),
而 ``Profile.nickname`` 允许空串,普通 ``UNIQUE(nickname)`` 会让第二个空昵称账号插入失败。
``NULLIF(nickname,'')`` 把空串变成 ``NULL``,``NULL`` 在唯一索引里可以重复。

为什么 ``atomic = False``:MySQL 的 DDL 不可回滚,``AddConstraint`` 会隐式提交;
把清洗与建约束放进同一个事务只会得到一个「看起来能回滚但实际不会」的假象。
"""

from django.db import migrations, models
from django.db.models import F, Value
from django.db.models.functions import NullIf

from users.nickname_dedupe import apply_renames


def clean_duplicates(apps, schema_editor):
    """加约束之前把存量重名清干净。

    参数说明:
        apps: 迁移期的 app registry(未使用,清洗走真实模型以保证代码只有一份)。
        schema_editor: 数据库连接包装(未使用)。

    返回参数:
        无返回值。

    使用示例:
        ``migrations.RunPython(clean_duplicates, migrations.RunPython.noop)``

    备注信息:
        刻意不用 ``apps.get_model``:改名规则(``users.nickname_dedupe``)只维护一份,
        走历史模型会让规则出现第二份实现。迁移窗口内没有写昵称的流量,所以直接用真实
        模型是安全的。
    """
    apply_renames()


class Migration(migrations.Migration):
    """破坏性迁移:会改掉存量重名账号的昵称(见设计文档 §3.5)。"""

    atomic = False

    dependencies = [("users", "0010_profilevoice_pending_token")]

    operations = [
        # 先把列排序规则改成逐字节口径:表默认的 ``utf8mb4_unicode_ci`` 会让
        # ``Ming`` / ``ｍing`` 在唯一索引里撞车,与「大小写、全半角视为不同昵称」相反。
        migrations.AlterField(
            model_name="profile",
            name="nickname",
            field=models.CharField(blank=True, db_collation="utf8mb4_bin",
                                   max_length=20, verbose_name="昵称"),
        ),
        migrations.RunPython(clean_duplicates, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="profile",
            constraint=models.UniqueConstraint(
                NullIf(F("nickname"), Value("")),
                name="uniq_profile_nickname",
            ),
        ),
    ]
