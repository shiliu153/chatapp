"""建两个运营权限点:``bot.manage_model`` 与 ``bot.view_memory``。

设计要点:
    1. **两个点互不蕴含**(代码安全审查 §S8):能改模型出站地址的运营,不该顺带能读用户的
       长期记忆;能读记忆的运营,也不该顺带能把模型地址改成内网 —— 这两件事凑在同一个
       ``is_staff`` 上是权限粒度问题,不是认证绕过问题;
    2. 权限点用 ``Permission`` 行表达,挂在 ``Group`` 上(运营文档 docs/ops/bot-model.md
       给了建组与授权的复制粘贴命令);Django 只给模型自动生成
       ``add_/change_/delete_/view_``,这两个职责点是手工建的,所以要有这条迁移 ——
       没有 Permission 行时 ``user.has_perm("bot.manage_model")`` 恒为假,运营页会全 403;
    3. 反向迁移把两行删掉(回滚到旧代码时不留悬挂权限)。

关联文档:
    - 契约:docs/superpowers/archive/specs/2026-12-11-s8-s12-ops-auth-and-transcode-design.md §A.2
    - 运维口径:docs/ops/bot-model.md
"""

from django.db import migrations

#: ``(codename, 权限名, content_type 的 model)``
PERMISSIONS = (
    ("manage_model", "可管理感情 bot 的模型配置(保存 / 启停 / 设默认 / 测试连接)", "botmodelconfig"),
    ("view_memory", "可查看感情 bot 的 AI 记忆(含删除 / 清空)", "botbinding"),
)


def create_permissions(apps, schema_editor):
    """建两个权限点。

    参数说明:
        apps: 迁移时的历史 app registry。
        schema_editor: 迁移执行器(本迁移不改表结构,未使用)。

    返回参数:
        无返回值。

    使用示例:
        ``migrations.RunPython(create_permissions, delete_permissions)``(本文件 operations)

    备注信息:
        ``get_or_create``:同一条迁移在已有该权限行的库上重跑不会炸(例如手工建过)。
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission = apps.get_model("auth", "Permission")
    for codename, name, model in PERMISSIONS:
        content_type, _ = ContentType.objects.get_or_create(app_label="bot", model=model)
        Permission.objects.get_or_create(
            content_type=content_type, codename=codename, defaults={"name": name},
        )


def delete_permissions(apps, schema_editor):
    """删掉两个权限点(回滚用)。

    参数说明:
        apps: 迁移时的历史 app registry。
        schema_editor: 迁移执行器(本迁移不改表结构,未使用)。

    返回参数:
        无返回值。

    使用示例:
        ``python manage.py migrate bot 0004``(反向迁移,本函数被执行)

    备注信息:
        连带清掉 ``auth_group_permissions`` 里的关联行由 Django 的 CASCADE 负责;
        用户层面的 ``auth_user_user_permissions`` 同理。
    """
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.filter(
        content_type__app_label="bot",
        codename__in=[codename for codename, _name, _model in PERMISSIONS],
    ).delete()


class Migration(migrations.Migration):
    """建 / 删两个运营权限点。"""

    dependencies = [
        ("bot", "0004_botmemorypurge"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(create_permissions, delete_permissions),
    ]
