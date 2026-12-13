"""准入机制的部署期安全检查:把「固定码 + 名单空」从静默 fail-open 变成 check 红。

命中条件的五项同时成立才报错:
    1. 不是 ``DEBUG``(开发环境本来就该放行);
    2. 不是测试运行(``TESTING``,用例会临时改设置,不能因此变红);
    3. ``SMS_DEV_MODE`` 为真 —— 固定码 ``123456`` 这条路还开着。注意它现在**只覆盖
       还没生成 PIN 的号码**(报告 S1 起准入凭证是每账号 PIN),所以本检查的前提是
       「名单为空 / 没配种子」这种必然漏配,而不是「固定码还存在」本身;
    4. ``SMS_PHONE_WHITELIST`` 为空 —— 连兜底种子都没有;
    5. ``SMS_ALLOWLIST_STRICT`` 不是显式 ``"0"`` —— 那代表运营已确认这是封闭测试。

此时如果库内 ``accounts.PhoneAllowlist`` 也是空的,准入名单就形同虚设(库与种子都空,
严格模式下谁都进不来、非严格模式下谁都能进)。前一种情况是部署事故,后一种是安全缺口,
两者都不该静默通过 —— 所以宁可 ``manage.py check`` 变红,也不要在生产上悄悄全开。

例外是「运营已经把风险显式认下来」:``SMS_ALLOWLIST_STRICT=0`` 表示这个实例是封闭测试、
名单为空也放行,运行时本来就谁都能用固定码登录;此时报错不增加任何安全性,只会让照 hint
操作的人卡在 ``migrate`` 上(issue #290),所以本检查也认这个开关(显式 ``"0"`` 才放行)。

与「每账号 PIN」的关系(报告 S1,2026-12-12),别在这里说第二套真话:
    - 固定码只在**迁移窗口**内有效:名单里还有启用中且 ``pin_hash`` 为空的号码时才开,
      全都有 PIN 之后**自动失效**(判定唯一实现在
      ``accounts.pins.fixed_code_window_open``),不需要人记得去关 ``SMS_DEV_MODE``;
    - 本检查不试图在「窗口还开着」时报错:迁移窗口**就是**刚部署完的正常状态,
      那时报错会把 ``migrate`` 与 ``allowlist_pins_issue`` 一起卡住(E001 那条老坑),
      反而拖长窗口。窗口的收口办法是一次 ``allowlist_pins_issue``,写在
      docs/ops/runbook.md §6。

为什么放在 check 而不是启动即崩(``raise ImproperlyConfigured``):``migrate`` /
``allowlist_seed_import`` 等运维命令本身要在「名单还没配好」的机器上跑,硬崩会把
自己锁死;``check`` 既能进部署流水线当门禁,又能用 ``--skip-checks`` 应急绕过。

关联文档:
    - 整改依据:docs/security/2026-11-08-api-security-audit-round4.md §4.2 M-1
    - 运维入口:docs/ops/runbook.md「准入名单的日常运维」

文件信息:
    文件名称          accounts/checks.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-11-14        shiliu153          补齐文件头与函数注释
"""

from django.conf import settings
from django.core.checks import Error, Tags, register

#: 检查项标识;部署流水线与文档统一引用它(``manage.py check --deploy`` 输出里可见)。
DEV_SMS_WITHOUT_ALLOWLIST_ID = "accounts.E001"


@register(Tags.security)
def check_dev_sms_requires_allowlist(app_configs, **kwargs):
    """固定验证码已开、而准入名单种子为空时报警。

    两个开关的语义**不同,别混**:

    - ``SMS_ALLOWLIST_STRICT``(判定口唯一实现见 ``accounts/services.py::_strict``)
      回答的是「**运行时名单为空**时,放行还是拒绝」,即「注册面到底关没关死」。
      显式写 ``"0"`` = 运营确认这是封闭测试实例,名单为空也放行任意号码;
      留空按 ``DEBUG`` 自动、其它非空值一律严格。
    - 本检查(``accounts.E001``)回答的是更窄的一件事:「**连兜底种子都没有**」——
      名单主数据源是数据库 ``accounts.PhoneAllowlist``,``SMS_PHONE_WHITELIST``
      只是首批种子;两条都空多半是漏配,而不是「有意不限制」。

    两者的关系:``SMS_ALLOWLIST_STRICT`` 决定「空名单在运行时怎么处理」,本检查决定
    「空名单要不要在部署期喊出来」。所以显式 ``"0"`` 时本检查直接放行 —— 那时运行时
    的既定行为就是「谁都能进」,继续报错既不更安全,又会让照 hint 操作的人卡住
    (issue #290:设了 ``SMS_ALLOWLIST_STRICT=0`` 却仍然红)。

    参数说明:
        app_configs: Django 传入的待检查 app 列表;本检查看全局设置,不按 app 过滤。
        **kwargs: 检查框架的其它关键字参数(``databases`` 等),本检查不使用。

    返回参数:
        list:命中时一条 ``checks.Error``(id ``accounts.E001``),否则空列表。

    使用示例:
        ``check_dev_sms_requires_allowlist(app_configs=None)``

    备注信息:
        由 ``@register(Tags.security)`` 注册,``manage.py check`` 与
        ``check --deploy`` 都会跑到;``DEBUG`` / ``TESTING`` 下恒返回空列表。
        显式 ``SMS_ALLOWLIST_STRICT=0`` 时同样直接放行(issue #290)
        —— 那是运营已确认「封闭测试、名单为空也放行任意号码」。
    """
    if settings.DEBUG or getattr(settings, "TESTING", False):
        return []
    if not getattr(settings, "SMS_DEV_MODE", False):
        return []
    if str(getattr(settings, "SMS_ALLOWLIST_STRICT", "") or "").strip() == "0":
        return []
    if settings.SMS_PHONE_WHITELIST:
        return []
    return [
        Error(
            "生产开启了固定验证码(SMS_DEV_MODE=1),但没有任何准入名单种子",
            hint=(
                "准入闸门是长期机制,必须配好名单再上线。三条出路任选其一:"
                "① 在 .env 设 SMS_PHONE_WHITELIST=13x...,13y... 当兜底种子;"
                "② 跑 python manage.py allowlist_seed_import 把种子导入数据库"
                "(名单仍为空时本检查会拦住所有管理命令,先加 --skip-checks);"
                "③ 确认这是封闭测试实例,显式设 SMS_ALLOWLIST_STRICT=0 ——"
                "本检查随之放行,同时意味着运行时「名单为空也放行任意号码」。"
                "不管走哪条,进库后都要立刻跑 python manage.py allowlist_pins_issue"
                "给这些号码生成 PIN —— 固定码只在「名单里还有没生成 PIN 的号码」时有效,"
                "全部生成后自动失效(判定见 accounts.pins.fixed_code_window_open)。"
            ),
            obj=None,
            id=DEV_SMS_WITHOUT_ALLOWLIST_ID,
        )
    ]
