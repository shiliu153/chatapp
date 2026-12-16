"""绑定那一刻的确定性抽样:选哪个原型,以及名字 / 城市 / 职业 / 年龄 / 头像。

**预览与绑定必须抽到同一个人**:两者都用 ``seed = sha256(user_id:日期:slug)``,
同一天内重复请求得到同一份结果,所以「点开卡片看到谁,进去就是谁」,不会换人。

设计要点:
    1. **一天一换、人人不同**:seed 里带用户 id 与日期 —— 同一天稳定,不同用户不同;
    2. **名字要避重**:从名字池按 seed 取起点,被占用就往后挪一格(池子用尽才允许复用),
       用 `retired_at IS NULL` 的实例做查重(MySQL 不建条件唯一索引,只能在这里查);
    3. **城市刻意避开用户自己所在城市**:取用户城市的邻居,制造「同城周边」的巧合感,
       但不至于「我们居然在同一个城市」;
    4. **年龄在原型基准上 ±1**:16 个原型是模板,实例才是具体的人。

注意事项:
    本模块只做**纯计算 + 一次查重查询**,不写库、不调 IM;落库在 ``bot/views.py`` 的
    事务里完成,顺序是 User → Profile → BotInstance → BotBinding。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§4.4、§8.1)

文件信息:
    文件名称          bot/selection.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:预览与实例化的确定性抽样
"""

import hashlib
from datetime import date

from django.utils import timezone

from . import personas
from .models import BotInstance, BotPersona

AGE_SPREAD = 1


def today() -> date:
    """取当前日期(按 ``Asia/Shanghai``)。

    返回参数:
        本地日期。

    使用示例:
        ``day = today()``(见 ``bot/views.py`` 的 ``recommended``)

    备注信息:
        用 ``timezone.localdate`` 而不是 ``date.today``:服务器可能跑在 UTC,
        而「今天换不换人」应该按用户所在时区算。
    """
    return timezone.localdate()


def seed_for(user_id: int, day: date, slug: str) -> int:
    """算出该用户在某一天针对某个原型的稳定 seed。

    参数说明:
        user_id: 用户账号 id。
        day: 日期(预览与绑定必须传同一天)。
        slug: 原型代号。

    返回参数:
        64 位无符号整数(取 SHA-256 前 8 字节)。

    使用示例:
        ``seed = seed_for(user.id, day, "xiaoman")``

    备注信息:
        同一天同一用户同一原型必然得到同一个数,所以预览与绑定不会「换了个人」。
    """
    digest = hashlib.sha256(f"{user_id}:{day.isoformat()}:{slug}".encode("utf-8")).digest()
    return int.from_bytes(digest[:8], "big")


def _preference_of(user):
    """取用户的择偶偏好(没有就返回 None)。"""
    from users.models import Preference  # 局部导入,避免 app 加载顺序问题

    return Preference.objects.filter(profile__user=user).select_related("profile").first()


def eligible_personas(user) -> list[BotPersona]:
    """按性别与年龄筛出可用原型。

    参数说明:
        user: 真实用户。

    返回参数:
        可用原型列表(库里的 ``is_active`` 版本)。

    使用示例:
        ``personas = eligible_personas(request.user)``(见 ``ordered_personas``)

    备注信息:
        ``Preference.target_gender`` 为空 = 男女都进池;年龄用原型 ``age ± 1`` 与偏好的
        区间求交集。过滤后一个都不剩时**不过滤**,让用户至少能看到一张卡(而不是空页)。
    """
    active = list(BotPersona.objects.filter(is_active=True))
    preference = _preference_of(user)
    if preference is None:
        return active
    filtered = []
    for persona in active:
        if preference.target_gender and persona.gender != preference.target_gender:
            continue
        low, high = persona.age - AGE_SPREAD, persona.age + AGE_SPREAD
        if high < preference.age_min or low > preference.age_max:
            continue
        filtered.append(persona)
    return filtered or active


def ordered_personas(user, day: date, skip: tuple[str, ...] = ()) -> list[BotPersona]:
    """按 seed 排好序的候选原型列表。

    参数说明:
        user: 真实用户。
        day: 日期。
        skip: 要跳过的原型代号(「换一个」用过的那几个)。

    返回参数:
        原型列表,顺序对同一用户同一天稳定。

    使用示例:
        ``ordered_personas(user, today(), skip=("xiaoman",))[0]``

    备注信息:
        「换一个」只是换推荐,不建 binding;跳过的 slug 由客户端带上来(见接口文档)。
    """
    skipped = {slug for slug in skip if slug}
    candidates = [p for p in eligible_personas(user) if p.slug not in skipped]
    if not candidates:
        # 全被跳过了就把跳过清空重来,不让用户看到空列表
        candidates = eligible_personas(user)
    return sorted(candidates, key=lambda p: seed_for(user.id, day, p.slug))


def pick_persona(user, day: date, skip: tuple[str, ...] = ()):
    """挑出今天推荐的那个原型。

    参数说明:
        user: 真实用户。
        day: 日期。
        skip: 要跳过的原型代号。

    返回参数:
        ``BotPersona`` 实例;库里一个可用原型都没有时返回 ``None``。

    使用示例:
        ``persona = pick_persona(user, today())``(见 ``bot/views.py``)

    备注信息:
        一个都没有说明 ``bot_seed`` 还没跑,调用方应返回 40303。
    """
    ordered = ordered_personas(user, day, skip)
    return ordered[0] if ordered else None


def _profile_city(user) -> str:
    """取用户资料里的城市(没有就空串)。"""
    return str(getattr(getattr(user, "profile", None), "city", "") or "").strip()


def city_for(user, seed: int) -> str:
    """按 seed 抽一个城市(刻意避开用户自己所在城市)。

    参数说明:
        user: 真实用户。
        seed: 本次实例化的 seed。

    返回参数:
        城市名;城市表为空时返回空串。

    示例:
        ``city_for(user, seed)``(见 ``build_preview``)

    备注信息:
        优先级:用户城市的邻居 → 用户城市的同省城市 → 全国随机。
        用户城市不在表里时(或没有资料城市)直接全国随机 —— 猜省份只会猜错。
    """
    cities = personas.load_cities()
    if not cities:
        return ""
    own_city = _profile_city(user)
    if own_city in cities:
        neighbors = [name for name in cities[own_city]["neighbors"] if name != own_city]
        if neighbors:
            return neighbors[seed % len(neighbors)]
        province = cities[own_city]["province"]
        same_province = sorted(name for name, info in cities.items()
                               if info["province"] == province and name != own_city)
        if same_province:
            return same_province[seed % len(same_province)]
    pool = sorted(cities)
    return pool[seed % len(pool)]


def name_for(persona: BotPersona, seed: int) -> str:
    """按 seed 抽一个还没被占用的名字。

    参数说明:
        persona: 原型(决定性别名字池)。
        seed: 本次实例化的 seed。

    返回参数:
        全名(姓 + 名);名字池为空时返回原型代号。

    使用示例:
        ``name = name_for(persona, seed)``(见 ``build_preview``)

    备注信息:
        从 ``seed % len(names)`` 开始往后找第一个没被在用实例占用的名字;
        池子用尽才允许复用(此时返回起点那个)。
    """
    names = personas.load_names(persona.gender)
    if not names:
        return persona.slug
    start = seed % len(names)
    taken = set(BotInstance.objects.filter(retired_at__isnull=True)
                .values_list("display_name", flat=True))
    for offset in range(len(names)):
        candidate = names[(start + offset) % len(names)]
        if candidate not in taken:
            return candidate
    return names[start]


def occupation_for(persona: BotPersona, seed: int) -> str:
    """按 seed 从原型职业池里抽一个职业。

    参数说明:
        persona: 原型。
        seed: 本次实例化的 seed。

    返回参数:
        职业名;池子为空时返回空串。

    使用示例:
        ``occupation_for(persona, seed)``(见 ``build_preview``)

    备注信息:
        职业池由原型 JSON 的 ``occupations`` 提供(1–5 个)。
    """
    pool = [str(item) for item in (persona.occupations or []) if str(item).strip()]
    return pool[seed % len(pool)] if pool else ""


def age_for(persona: BotPersona, seed: int) -> int:
    """按 seed 在原型基准年龄上 ±``AGE_SPREAD`` 取一个年龄。

    参数说明:
        persona: 原型。
        seed: 本次实例化的 seed。

    返回参数:
        18–60 之间的整数年龄。

    使用示例:
        ``age_for(persona, seed)``(见 ``build_preview``)

    备注信息:
        下限卡在 18:原型基准年龄都很小,减一之后也不能出现 17。
    """
    span = AGE_SPREAD * 2 + 1
    return max(18, min(60, persona.age + (seed % span) - AGE_SPREAD))


def avatar_for(persona: BotPersona, seed: int) -> tuple[str, str]:
    """按 seed 从原型头像池里抽一张。

    参数说明:
        persona: 原型。
        seed: 本次实例化的 seed。

    返回参数:
        ``(文件名, 对外 URL)``;池子为空时返回 ``("", "")``。

    使用示例:
        ``filename, url = avatar_for(persona, seed)``(见 ``build_preview``)

    备注信息:
        URL 由 ``personas.avatar_url`` 拼出(``MEDIA_BASE_URL`` + ``/media/bot/avatars/``),
        文件由 ``bot_seed`` 复制到 ``MEDIA_ROOT``。
    """
    pool = [str(item) for item in (persona.avatar_pool or []) if str(item).strip()]
    if not pool:
        return "", ""
    filename = pool[seed % len(pool)]
    return filename, personas.avatar_url(filename)


def build_preview(user, persona: BotPersona, day: date) -> dict:
    """算出「这个用户今天看到的这个人」的完整资料。

    参数说明:
        user: 真实用户。
        persona: 已经选好的原型。
        day: 日期(决定 seed,预览与绑定必须同一天)。

    返回参数:
        含 ``persona_slug`` / ``name`` / ``gender`` / ``age`` / ``city`` /
        ``occupation`` / ``avatar_filename`` / ``avatar_url`` / ``tagline`` 的字典。

    使用示例:
        ``preview = build_preview(user, persona, today())``(见 ``bot/views.py``)

    备注信息:
        纯计算 + 一次名字查重;不写库。绑定流程把这份字典原样落进 ``BotInstance``,
        因此「预览看到的人」与「绑定出来的人」逐字段一致。
    """
    seed = seed_for(user.id, day, persona.slug)
    avatar_filename, avatar_url = avatar_for(persona, seed)
    return {
        "persona_slug": persona.slug,
        "name": name_for(persona, seed),
        "gender": persona.gender,
        "age": age_for(persona, seed),
        "city": city_for(user, seed),
        "occupation": occupation_for(persona, seed),
        "avatar_filename": avatar_filename,
        "avatar_url": avatar_url,
        "tagline": persona.tagline,
    }
