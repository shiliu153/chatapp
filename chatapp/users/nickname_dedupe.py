"""把存量重名昵称改成「原名-2」「原名-3」…,让唯一约束能加上去。

真源说明:昵称唯一的最终裁判是数据库索引(见 ``users/migrations`` 里的
``uniq_profile_nickname``)。本模块只负责在**加约束之前**把已有的重名清干净,
规则由设计文档拍板:保留 ``id`` 最小(注册最早)的那个,其余依次加数字后缀。

关联文档:
    - 设计与规则:docs/superpowers/specs/2026-12-14-nickname-unique-and-qr-friend-design.md §3.5
    - 接口契约:docs/api/users.md(昵称可用性一节)
"""

from django.db import transaction

from .models import Profile

MAX_NICKNAME_LENGTH = 20
MAX_SUFFIX_TRIES = 100


def _suffixed(nickname: str, suffix: str) -> str:
    """把后缀拼到昵称后面,总长不超 20(超了先截原名)。

    参数说明:
        nickname: 原昵称。
        suffix: 形如 ``-2`` 的后缀。

    返回参数:
        拼接后不超过 20 字的新昵称。

    使用示例:
        ``_suffixed("这是一个特别特别特别长的昵称", "-2")``

    备注信息:
        截断按 Python 字符(码点)计,与 ``Profile.nickname`` 的 ``max_length=20`` 同口径;
        中文昵称不会被截成半个字。
    """
    keep = MAX_NICKNAME_LENGTH - len(suffix)
    return f"{nickname[:keep]}{suffix}"


def _plan_rows() -> list[tuple[int, str, str]]:
    """算出需要改名的``(资料主键, 旧昵称, 新昵称)``清单,不写库。

    参数说明:
        无。

    返回参数:
        重名组里除保留者以外的改名计划,按 ``user_id`` 升序;
        每项是 ``(profile_id, 旧昵称, 新昵称)``。

    使用示例:
        ``for profile_id, old, new in _plan_rows(): ...``(见本模块 ``apply_renames``)

    备注信息:
        只处理非空昵称;空串在唯一索引里映射 ``NULL``,本身不会冲突。
        新昵称若已被占用(例如库内已有人真的叫 ``小明-2``)就继续递增。
        带上 ``profile_id`` 是为了让 ``apply_renames`` 能**逐行精确改名** —— 只拿
        ``(旧昵称, 新昵称)`` 二元组时,同组内「改哪一行」会变成猜测(按 ``user_id``
        取 ``first()`` 会改到保留者,取 ``last()`` 会把后缀装反)。
    """
    taken = set(Profile.objects.exclude(nickname="").values_list("nickname", flat=True))
    plan: list[tuple[int, str, str]] = []
    seen: set[str] = set()
    rows = (Profile.objects.exclude(nickname="")
            .order_by("nickname", "user_id").values_list("id", "nickname"))
    for profile_id, nickname in rows:
        if nickname not in seen:
            seen.add(nickname)
            continue
        for index in range(2, MAX_SUFFIX_TRIES + 1):
            candidate = _suffixed(nickname, f"-{index}")
            if candidate not in taken:
                break
        else:
            candidate = _suffixed(nickname, f"-u{profile_id}")
        taken.add(candidate)
        plan.append((profile_id, nickname, candidate))
    return plan


def plan_renames() -> list[tuple[str, str]]:
    """算出需要改名的``(旧昵称, 新昵称)``清单,不写库。

    参数说明:
        无。

    返回参数:
        重名组里除保留者以外的改名计划,按 ``user_id`` 升序。

    使用示例:
        ``python manage.py nickname_dedupe --dry-run`` 打印的就是这份清单。

    备注信息:
        只处理非空昵称;空串在唯一索引里映射 ``NULL``,本身不会冲突。
        新昵称若已被占用(例如库内已有人真的叫 ``小明-2``)就继续递增。
    """
    return [(old, new) for _profile_id, old, new in _plan_rows()]


def apply_renames() -> list[tuple[str, str]]:
    """按 :func:`plan_renames` 的规则真正改名。

    参数说明:
        无。

    返回参数:
        实际生效的``(旧昵称, 新昵称)``清单;已无重名时返回空表(幂等)。

    使用示例:
        ``apply_renames()``(见 ``users/migrations/0011_profile_nickname_unique.py``)

    备注信息:
        并发安全由迁移的部署时机保证(迁移窗口内没有写昵称的流量)。
        逐行 ``save(update_fields=["nickname"])``:不触发 ``Profile.save`` 的其它副作用,
        也不需要绕开唯一索引 —— 计划阶段已经保证新名字不与任何现有昵称重复。
    """
    plan = _plan_rows()
    if not plan:
        return []
    applied: list[tuple[str, str]] = []
    with transaction.atomic():
        for profile_id, old, new in plan:
            profile = Profile.objects.filter(id=profile_id).first()
            if profile is None or profile.nickname != old:
                continue
            profile.nickname = new
            profile.save(update_fields=["nickname"])
            applied.append((old, new))
    return applied
