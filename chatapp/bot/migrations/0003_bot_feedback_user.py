"""``BotFeedback`` 补 ``user`` 字段:幂等键从 ``(turn, binding)`` 换成 ``(turn, user)``。

设计要点:
    1. P0 建表时只留了 ``turn`` / ``binding``,没有 ``user``;``POST /api/v1/bots/feedback``
       的幂等按 **同一用户 + 同一轮次** 判定,所以把 ``user`` 显式落到行上 ——
       ``(turn, user)`` 是唯一约束,重复提交走 ``update_or_create`` 覆盖,不堆重复行;
    2. ``(turn, binding)`` 与 ``(turn, user)`` 等价(一条 ``turn`` 只属于一条 ``binding``,
       而 ``binding`` 只属于一个用户),两条约束同时留着只是多一个索引,故旧约束一并删掉;
    3. ``user`` 由 ``binding.user`` 回填:建表以来没有任何写入路径(接口本单才补),
       理论上表是空的;回填是为了「万一有人手工塞过行」时迁移也不炸。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§7.1)
    - 接口契约:docs/api/bot.md(§5)
"""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


def backfill_user(apps, schema_editor):
    """把已有评价行的 ``user`` 从 ``binding.user`` 补上。

    参数说明:
        apps: 迁移状态里的 app 注册表(取历史模型,不碰当前代码里的类)。
        schema_editor: 数据库连接包装,本函数不用它。

    返回参数:
        无返回值;就地写库。

    备注信息:
        逐条 ``save`` 而不是 ``update(user_id=F("binding__user_id"))``:后者在 MySQL 上
        跨表 UPDATE 的写法随版本而变,迁移要的是「哪都能跑」,不是「一条 SQL」。
    """
    BotFeedback = apps.get_model("bot", "BotFeedback")
    for row in BotFeedback.objects.filter(user__isnull=True).select_related("binding"):
        row.user_id = row.binding.user_id
        row.save(update_fields=["user"])


def noop(apps, schema_editor):
    """回滚占位:``user`` 会被整列删掉,不需要把数据倒回去。

    参数说明:
        apps: 迁移状态里的 app 注册表(未使用)。
        schema_editor: 数据库连接包装(未使用)。

    返回参数:
        无返回值。

    备注信息:
        反向迁移的语义是「丢掉这份数据」,不是「恢复旧结构」—— 旧结构里根本没有这一列。
    """


class Migration(migrations.Migration):

    dependencies = [
        ('bot', '0002_bot_proactive_scan_index'),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.AddField(
            model_name='botfeedback',
            name='user',
            field=models.ForeignKey(
                null=True, on_delete=django.db.models.deletion.CASCADE,
                related_name='bot_feedback', to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RunPython(backfill_user, noop),
        migrations.AlterField(
            model_name='botfeedback',
            name='user',
            field=models.ForeignKey(
                on_delete=django.db.models.deletion.CASCADE,
                related_name='bot_feedback', to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.RemoveConstraint(
            model_name='botfeedback',
            name='uniq_bot_feedback_turn',
        ),
        migrations.AddConstraint(
            model_name='botfeedback',
            constraint=models.UniqueConstraint(
                fields=('turn', 'user'), name='uniq_bot_feedback_turn_user',
            ),
        ),
    ]
