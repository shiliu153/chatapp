"""人设与数据文件的读取、校验(linter)与头像地址拼装。

人设是**数据不是代码**:``bot/data/personas/*.json`` 每份一个原型,``bot_seed`` 只把它们
种进 ``BotPersona`` 表,不建任何用户。名字池、城市表与头像清单同样只是数据文件,
换名字 / 换城市 / 换头像都只改数据,不动 Python。

设计要点:
    1. **linter 是硬门槛**:``validate_persona`` 返回问题清单,``bot_seed`` 遇到非空清单
       直接退出非零 —— 坏数据一旦种进库,后面每一轮对话都在用坏人设;
    2. **idempotent**:同内容重复种不产生新版本;内容变了才升版本并把旧版本置为不在用,
       保证「同一 slug 只有一个 ``is_active``」(MySQL 不建条件唯一索引,只能靠这里);
    3. **头像来源可换**:``avatars.json`` 里每份记 ``source`` / ``license``,当前是 SFHQ 官方样板
       拼图里切出的**合成人脸**(非真人照,MIT、无肖像权);换图只改清单与 ``assets/avatars/``
       下的文件,代码不用动。

注意事项:
    城市表的邻居必须是表内城市:抽城市时先取用户所在城市的邻居,邻居不在表里就抽不到。
    ``lint_all`` 把这条与名字池条数、头像文件存在性一起做全量自检。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§4.4 人设与多角色)
    - 实施计划:docs/superpowers/archive/plans/2026-12-03-emotion-bot.md(T2)

文件信息:
    文件名称          bot/personas.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:人设数据与 linter
"""

import json
import re
from pathlib import Path

from django.conf import settings

BOT_DIR = Path(__file__).resolve().parent
DATA_DIR = BOT_DIR / "data"
PERSONA_DIR = DATA_DIR / "personas"
AVATAR_DIR = BOT_DIR / "assets" / "avatars"

# 原型必须给全的字段;缺一个就种不进库
REQUIRED_FIELDS = (
    "slug", "gender", "age", "occupations", "avatar_pool", "tagline", "personality",
    "speech_style", "scenario", "first_mes", "mes_example", "emotion_ladder",
    "boundaries", "anti_ai_rules",
)
GENDERS = ("female", "male")
# 人设文本里出现这些词等于自曝身份,直接判坏数据
META_TERMS = ("作为ai", "作为一个ai", "语言模型", "大模型", "prompt", "系统提示", "我是机器人")
SLUG_PATTERN = re.compile(r"^[a-z][a-z0-9_]{1,31}$")
NAMES_PER_GENDER = 300
# 头像落在 MEDIA_ROOT 下的子目录(与 Django 的 MEDIA_URL 拼成对外地址)
AVATAR_MEDIA_SUBDIR = "bot/avatars"


def _read_json(path: Path) -> dict:
    """读一个 JSON 文件。

    参数说明:
        path: 文件路径。

    返回参数:
        解析后的字典。

    使用示例:
        ``_read_json(PERSONA_DIR / "xiaoman.json")``

    备注信息:
        解析失败时抛 ``json.JSONDecodeError``,由调用方决定怎么报错。
    """
    return json.loads(path.read_text(encoding="utf-8"))


def load_personas() -> list[dict]:
    """读出全部原型 JSON(按文件名排序,顺序稳定)。

    返回参数:
        原型字典列表;每份附带 ``_file``(文件名),便于报错时定位。

    使用示例:
        ``personas = load_personas()``(见 ``bot_seed``)

    备注信息:
        只读文件,不校验;校验走 ``validate_persona``。
    """
    result = []
    for path in sorted(PERSONA_DIR.glob("*.json")):
        data = _read_json(path)
        data["_file"] = path.name
        result.append(data)
    return result


def load_cities() -> dict[str, dict]:
    """读城市表,按城市名建索引。

    返回参数:
        ``{城市名: {"province": ..., "neighbors": [...]}}``。

    使用示例:
        ``cities = load_cities(); cities["杭州"]["neighbors"]``(见 T4 的实例化)

    备注信息:
        表结构变化(字段改名)会让这里抛 ``KeyError``,所以 ``lint_all`` 会先跑一遍。
    """
    data = _read_json(DATA_DIR / "cities.json")
    return {item["name"]: {"province": item["province"], "neighbors": list(item["neighbors"])}
            for item in data["cities"]}


def load_names(gender: str) -> list[str]:
    """读某一性别的名字池。

    参数说明:
        gender: ``female`` 或 ``male``。

    返回参数:
        名字列表(去空行);池子缺文件时抛 ``FileNotFoundError``。

    使用示例:
        ``names = load_names("female")``(见 T4 的实例化)

    备注信息:
        名字是**全名**(姓 + 名),实例化时直接当 ``display_name`` 用。
    """
    filename = "names_female.txt" if gender == "female" else "names_male.txt"
    text = (DATA_DIR / filename).read_text(encoding="utf-8")
    return [line.strip() for line in text.splitlines() if line.strip()]


def load_avatars() -> dict[str, dict]:
    """读头像清单,按原型 slug 建索引。

    返回参数:
        ``{slug: {"files": [...], "source": ..., "license": ...}}``。

    使用示例:
        ``avatars = load_avatars(); avatars["xiaoman"]["files"]``

    备注信息:
        清单只记文件名;实际文件在 ``assets/avatars/`` 下,由 ``bot_seed`` 复制到
        ``MEDIA_ROOT``。
    """
    data = _read_json(DATA_DIR / "avatars.json")
    return {item["slug"]: {"files": list(item["files"]), "source": item.get("source", ""),
                           "license": item.get("license", "")}
            for item in data["entries"]}


def avatar_url(filename: str) -> str:
    """把头像文件名拼成对外可访问的地址。

    参数说明:
        filename: 头像文件名(如 ``xiaoman-1.webp``)。

    返回参数:
        绝对 URL;``MEDIA_BASE_URL`` 为空时返回 ``MEDIA_URL`` 开头的相对地址。

    使用示例:
        ``avatar_url("xiaoman-1.webp")``(见 T4 的 ``BotInstance.avatar_url``)

    备注信息:
        头像文件由 ``bot_seed`` 复制到 ``MEDIA_ROOT/bot/avatars/``,所以这里只拼路径,
        不检查文件是否存在 —— 存在性由 ``lint_all`` 在种数据时保证。
    """
    base = str(getattr(settings, "MEDIA_BASE_URL", "") or "").rstrip("/")
    media = str(settings.MEDIA_URL).rstrip("/")
    return f"{base}{media}/{AVATAR_MEDIA_SUBDIR}/{filename}"


def _has_meta_terms(text: str) -> bool:
    """判断一段文本是否出现自曝身份的元信息词。"""
    lowered = text.lower()
    return any(term in lowered for term in META_TERMS)


def validate_persona(data: dict) -> list[str]:
    """校验一份原型,返回问题清单(空表示合格)。

    参数说明:
        data: 原型字典(通常来自 ``load_personas``)。

    返回参数:
        中文问题描述列表;空列表表示通过。

    使用示例:
        ``problems = validate_persona(data)``(见 ``bot_seed``)

    备注信息:
        只做**可机械判定**的检查:必填、类型、长度、禁用词、示例对话组数、头像文件存在。
        「性格像不像」这类判断不在这里,靠运营抽审。
    """
    problems: list[str] = []
    name = data.get("_file") or data.get("slug") or "<未知>"

    def bad(message: str) -> None:
        problems.append(f"{name}: {message}")

    for field in REQUIRED_FIELDS:
        if field not in data or data[field] in ("", [], {}, None):
            bad(f"缺少必填字段 {field}")
    if problems:
        # 必填都缺的情况下继续判类型没有意义,直接返回,报错更可读
        return problems

    slug = str(data["slug"])
    if not SLUG_PATTERN.match(slug):
        bad(f"slug 必须是小写字母开头的 [a-z0-9_] 串:{slug}")
    if data.get("_file") and Path(str(data["_file"])).stem != slug:
        bad(f"slug({slug})与文件名({data['_file']})不一致")
    if data["gender"] not in GENDERS:
        bad(f"gender 只能是 {GENDERS}:{data['gender']}")
    if not isinstance(data["age"], int) or not 18 <= data["age"] <= 60:
        bad(f"age 必须是 18–60 的整数:{data['age']}")

    for field in ("occupations", "avatar_pool", "personality", "first_mes", "boundaries",
                  "anti_ai_rules"):
        value = data[field]
        if not isinstance(value, list) or not all(isinstance(item, str) and item.strip()
                                                  for item in value):
            bad(f"{field} 必须是非空字符串数组")
    if isinstance(data["occupations"], list) and not 1 <= len(data["occupations"]) <= 5:
        bad("occupations 需要 1–5 个")
    if isinstance(data["avatar_pool"], list) and len(data["avatar_pool"]) < 1:
        bad("avatar_pool 至少 1 张头像")
    if isinstance(data["personality"], list) and len(data["personality"]) < 2:
        bad("personality 至少 2 个标签")
    if isinstance(data["boundaries"], list) and len(data["boundaries"]) < 1:
        bad("boundaries 至少 1 条")

    style = data["speech_style"]
    if not isinstance(style, dict):
        bad("speech_style 必须是对象")
    else:
        if style.get("length") not in ("short", "medium", "long"):
            bad("speech_style.length 只能是 short / medium / long")
        if not isinstance(style.get("particles"), list):
            bad("speech_style.particles 必须是数组")
        if not isinstance(style.get("forbidden"), list) or not style.get("forbidden"):
            bad("speech_style.forbidden 必须是非空数组(反 AI 味的禁用词)")

    ladder = data["emotion_ladder"]
    if not isinstance(ladder, dict) or not ladder:
        bad("emotion_ladder 必须是非空对象")
    else:
        for key, value in ladder.items():
            if not re.match(r"^\d+-\d+$", str(key)) or not str(value).strip():
                bad(f"emotion_ladder 的键必须是 0-3 这样的区间:{key}")

    examples = data["mes_example"]
    if not isinstance(examples, list) or len(examples) < 2:
        bad("mes_example 至少 2 组示例对话")
    else:
        for index, pair in enumerate(examples, start=1):
            if not isinstance(pair, list) or len(pair) != 2 or not all(
                    isinstance(item, str) and item.strip() for item in pair):
                bad(f"mes_example 第 {index} 组必须是 [用户, 角色] 两个非空字符串")

    # 长度:tagline 与开场白过长会让卡片与首条气泡变形
    if len(str(data["tagline"])) > 40:
        bad("tagline 不超过 40 字")
    for index, text in enumerate(data.get("first_mes") or [], start=1):
        if len(str(text)) > 60:
            bad(f"first_mes 第 {index} 条不超过 60 字")
    if len(str(data.get("scenario", ""))) > 120:
        bad("scenario 不超过 120 字")

    # 自曝身份的词:人设文本里一旦出现,模型会顺着说出来
    texts = [str(data.get("tagline", "")), str(data.get("scenario", ""))]
    texts += [str(item) for item in data.get("first_mes") or []]
    for pair in data.get("mes_example") or []:
        if isinstance(pair, list):
            texts += [str(item) for item in pair]
    for text in texts:
        if _has_meta_terms(text):
            bad(f"文本里出现自曝身份的词:{text[:20]}")

    # 头像文件必须真的在 assets 下,否则绑定那一刻会拼出 404 的地址
    for filename in data.get("avatar_pool") or []:
        if not (AVATAR_DIR / str(filename)).is_file():
            bad(f"头像文件不存在:assets/avatars/{filename}")

    return problems


def lint_all() -> list[str]:
    """全量自检:原型、名字池、城市表与头像清单。

    返回参数:
        问题描述列表;空列表表示数据文件整体合格。

    使用示例:
        ``problems = lint_all()``(见 ``bot_seed`` 与单测)

    备注信息:
        除了逐份 ``validate_persona``,还检查三件跨文件的事:原型性别比例是 8:8、
        名字池各 300 个且互不重复、城市表的邻居都在表内且不含自己。
    """
    problems: list[str] = []
    personas = load_personas()
    if len(personas) != 16:
        problems.append(f"原型数量应为 16,实际 {len(personas)}")

    seen_slugs: set[str] = set()
    gender_count = {"female": 0, "male": 0}
    for data in personas:
        problems.extend(validate_persona(data))
        slug = str(data.get("slug", ""))
        if slug in seen_slugs:
            problems.append(f"slug 重复:{slug}")
        seen_slugs.add(slug)
        if data.get("gender") in gender_count:
            gender_count[str(data["gender"])] += 1
    if len(personas) == 16 and gender_count != {"female": 8, "male": 8}:
        problems.append(f"男女比例应为 8:8,实际 {gender_count}")

    for gender in GENDERS:
        names = load_names(gender)
        if len(names) != NAMES_PER_GENDER:
            problems.append(f"{gender} 名字池应为 {NAMES_PER_GENDER} 个,实际 {len(names)}")
        if len(set(names)) != len(names):
            problems.append(f"{gender} 名字池有重复")
        for name in names:
            if not 2 <= len(name) <= 4:
                problems.append(f"{gender} 名字长度异常:{name}")

    cities = load_cities()
    if not 50 <= len(cities) <= 80:
        problems.append(f"城市表应有 50–80 个城市,实际 {len(cities)}")
    for name, info in cities.items():
        if not info["neighbors"]:
            problems.append(f"城市没有邻居:{name}")
        for neighbor in info["neighbors"]:
            if neighbor == name:
                problems.append(f"城市的邻居里出现自己:{name}")
            elif neighbor not in cities:
                problems.append(f"邻居不在城市表里:{name} → {neighbor}")

    avatars = load_avatars()
    for data in personas:
        slug = str(data.get("slug", ""))
        entry = avatars.get(slug)
        if entry is None:
            problems.append(f"avatars.json 缺少原型:{slug}")
            continue
        if len(entry["files"]) != 2:
            problems.append(f"{slug} 的头像应为 2 张,实际 {len(entry['files'])}")
        if not entry["source"] or not entry["license"]:
            problems.append(f"{slug} 的头像缺少 source / license")
        for filename in entry["files"]:
            if not (AVATAR_DIR / filename).is_file():
                problems.append(f"头像文件不存在:{filename}")

    return problems
