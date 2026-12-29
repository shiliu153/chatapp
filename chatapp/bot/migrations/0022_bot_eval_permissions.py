"""建 P1 评测运营权限点:查看报告 / 发起任务 / 处理异常 / 人工盲评 / 改变路由。

设计要点:
    1. 五个职责点互不蕴含(与既有 ``bot.manage_model`` / ``bot.view_memory`` 同口径):
       能看报告不等于能花预算发真实模型任务,能盲评不等于能取消他人任务,能改路由
       是 P1-E 单独授予的能力;
    2. 权限行用 ``get_or_create``，超级用户由 Django ``has_perm`` 自动放行;
    3. 反向迁移只删这五行权限，不动模型数据。

关联文档:
    - P1 方案:agent-audit/2026-12-28-agent-p1-evaluation-ops-plan.md(§4)

文件信息:
    文件名称          bot/migrations/0022_bot_eval_permissions.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-29        shiliu153          P1-B 新增评测五个运营权限点
"""

from django.db import migrations

#: ``(codename, 权限名, content_type 的 model)``
PERMISSIONS = (
    ("view_eval", "可查看模型测评报告、历史对比与匿名导出", "botevalrun"),
    ("run_eval", "可发起有成本的模型评测任务", "botevalrun"),
    ("handle_eval", "可取消评测与处理评测异常", "botevalrun"),
    ("review_eval", "可进行模型输出人工盲评", "botevalreview"),
    ("route_eval", "可调整模型主备与路由开关", "botevalrun"),
)


def create_permissions(apps, schema_editor):
    """建五个评测权限点。

    参数说明:
        apps: 迁移时的历史 app registry。
        schema_editor: 迁移执行器(本迁移不改表结构,未使用)。

    返回参数:
        无返回值。

    备注信息:
        ``get_or_create``:重复执行或手工建过同 codename 权限行时不会报错。
    """
    ContentType = apps.get_model("contenttypes", "ContentType")
    Permission = apps.get_model("auth", "Permission")
    for codename, name, model in PERMISSIONS:
        content_type, _ = ContentType.objects.get_or_create(app_label="bot", model=model)
        Permission.objects.get_or_create(
            content_type=content_type, codename=codename, defaults={"name": name},
        )


def delete_permissions(apps, schema_editor):
    """删除五个评测权限点(回滚用)。

    参数说明:
        apps: 迁移时的历史 app registry。
        schema_editor: 迁移执行器(未使用)。

    返回参数:
        无返回值。
    """
    Permission = apps.get_model("auth", "Permission")
    Permission.objects.filter(
        content_type__app_label="bot",
        codename__in=[codename for codename, _name, _model in PERMISSIONS],
    ).delete()


class Migration(migrations.Migration):
    """建 / 删五个评测运营权限点。"""

    dependencies = [
        ("bot", "0021_botevalresult_failure_kind_botevalrun_catalog_digest_and_more"),
        ("contenttypes", "0002_remove_content_type_name"),
        ("auth", "0012_alter_user_first_name_max_length"),
    ]

    operations = [
        migrations.RunPython(create_permissions, delete_permissions),
    ]
