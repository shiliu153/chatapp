"""Character Card V2 → 本仓人设形状的转换层(纯函数,不碰数据库、不落盘)。

导入器 ``bot_import_persona`` 只做「比版本、写库、打印」,把「别人的角色卡怎么变成我们的字段」
放在这里 —— 映射规则值得单独喂字符串做单测,而库与命令那部分慢且要事务。

设计要点:
    1. **``system_prompt`` / ``post_history_instructions`` 一律丢弃**:这两段在 CCv2 里优先级
       最高,原样带进来会覆盖我们的护栏与反 AI 味规则,所以导入即丢并报警告;
    2. **CCv2 没有的字段不猜**:``gender`` / ``age`` / ``avatar_pool`` / ``speech_style`` /
       ``emotion_ladder`` / ``boundaries`` / ``anti_ai_rules`` 必须由 ``--sidecar`` 或命令行给,
       缺了交给 ``personas.validate_persona`` 报错,而不是编一个默认值糊过去;
    3. **本仓形状的 JSON 原样透传**:``bot/data/personas/*.json`` 那 16 份原型也是合法输入,
       只补 slug 与协议字段、不做二次映射,否则「原型即基准」这条会失守;
    4. **PNG 只读元数据**:图片本身不复制到 ``MEDIA_ROOT``、不存库,``avatar_pool`` 仍指
       ``assets/avatars/`` 下的文件。

注意事项:
    CCv2 的开场白与示例对话常超过本仓 linter 的长度上限(开场白 60 字、scenario 120 字),
    这里只截断 ``scenario``(设计稿允许),``first_mes`` 超长一律交给 linter 判红 ——
    悄悄截断用户可见的第一句话比报错更难查。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§4.4 人设数据形状)
    - 实施计划:docs/superpowers/archive/plans/2026-12-03-emotion-bot.md(§7 P3 人设导入器)

文件信息:
    文件名称          bot/ccv2.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:CCv2 导入的映射与守卫
"""

import base64
import hashlib
import json
import re
import zlib
from dataclasses import dataclass, field
from pathlib import Path

from . import personas as persona_data

# 落库字段(与 BotPersona 同名);slug 单独处理,因为它可以被命令行覆盖
PAYLOAD_FIELDS = (
    "gender", "age", "occupations", "avatar_pool", "tagline", "personality", "speech_style",
    "scenario", "first_mes", "mes_example", "emotion_ladder", "boundaries", "anti_ai_rules",
    "source", "license", "author",
)
# 版权字段:CLI > sidecar > 输入文件 > 默认值
RIGHTS_FIELDS = ("source", "license", "author")
# CCv2 里会被我们消费掉的键;其余的都在 --dry-run 里列成「丢弃」
CCV2_CONSUMED = (
    "name", "description", "personality", "scenario", "first_mes", "alternate_greetings",
    "mes_example",
)
# 这两段必须丢:它们会盖掉护栏(见模块 docstring 第 1 条)
CCV2_DANGEROUS = ("system_prompt", "post_history_instructions")
# 只允许这四种协议;NC 类落库但强制不在用(设计稿 §4.4 最后一条)
ALLOWED_LICENSES = ("self", "mit", "cc0", "cc-by")
DEFAULT_RIGHTS = {"source": "self", "license": "self", "author": ""}

SCENARIO_MAX = 120
TAGLINE_MAX = 40
PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
SLUG_FALLBACK_PREFIX = "ccv2_"
PERSONALITY_SEPARATORS = re.compile(r"[,、，;；/|]")
# 示例对话的行首标记:CCv2 用 {{user}} / {{char}},中文角色卡常见「用户:」「角色:」
USER_MARKERS = ("{{user}}", "用户")
CHAR_MARKERS = ("{{char}}", "角色")
START_BLOCK = re.compile(r"<\s*start\s*>", re.IGNORECASE)


class PersonaImportError(Exception):
    """导入前的可读错误:命令行把它转成 ``CommandError``(退出码非零,一行都不写库)。"""


@dataclass
class ImportResult:
    """一次映射的结果:落库用的字典 + 给人看的告警。

    Attributes:
        payload: 本仓形状的字典(含 ``slug``),已过 ``validate_persona``。
        fmt: ``ccv2`` 或 ``native``,决定输出里怎么解释「丢弃了哪些键」。
        discarded: CCv2 里没有被消费的键名,``--dry-run`` 会列出来。
        warnings: 丢弃护栏字段、截断、协议限制等告警。
        notes: 中性提示(例如「缺 tagline,已用 description 首句兜住」)。
        can_activate: 协议允许启用;NC 类为假,``--activate`` 会被忽略。
    """

    payload: dict
    fmt: str
    discarded: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    can_activate: bool = True


def read_card(path: Path) -> dict:
    """读入一份角色卡(``.json`` 裸 JSON 或带 ``chara`` 块的 ``.png``)。

    参数说明:
        path: 角色卡文件路径。

    返回参数:
        解析后的字典:CCv2 是 ``{"spec": ..., "data": {...}}``,本仓形状则直接是字段字典。

    使用示例:
        ``card = read_card(Path("xiaoman.json"))``

    备注信息:
        后缀不认识、JSON 坏掉、PNG 里没有 ``chara`` 块,一律抛 ``PersonaImportError``。
    """
    suffix = path.suffix.lower()
    if suffix == ".png":
        return _read_png_card(path)
    if suffix != ".json":
        raise PersonaImportError(f"只认 .json 与 .png:{path.name}")
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PersonaImportError(f"{path.name} 不是合法 JSON:{exc}") from exc


def is_native(raw: dict) -> bool:
    """判断一份输入是本仓形状还是 CCv2。

    参数说明:
        raw: ``read_card`` 的结果。

    返回参数:
        真表示已经是我们 schema(有 ``slug``、没有 CCv2 的 ``data`` 包裹)。

    使用示例:
        ``is_native(json.loads(Path("bot/data/personas/xiaoman.json").read_text()))``

    备注信息:
        判据只有两条:CCv2 一定把角色内容包在 ``data`` 里,我们的形状一定有 ``slug``。
    """
    return "slug" in raw and not isinstance(raw.get("data"), dict)


def build_persona(raw: dict, slug: str = "", sidecar: dict | None = None,
                  source: str = "", license_: str = "", author: str = "") -> ImportResult:
    """把一份角色卡转成本仓人设字典并跑 linter。

    参数说明:
        raw: ``read_card`` 的结果。
        slug: ``--slug`` 的值;为空时用输入里的 slug 或从 CCv2 ``name`` 派生。
        sidecar: ``--sidecar`` 读出的补丁字典,键名与本仓 schema 同形,覆盖映射结果。
        source: ``--source`` 的值;为空则用输入或默认 ``self``。
        license_: ``--license`` 的值;为空则用输入或默认 ``self``。
        author: ``--author`` 的值;为空则用输入或默认空串。

    返回参数:
        ``ImportResult``;linter 有任何问题都抛 ``PersonaImportError``(不返回半成品)。

    使用示例:
        ``result = build_persona(card, slug="xiaoman", sidecar={"gender": "female"})``

    备注信息:
        本函数不查库、不写库,``--lint-only`` 与 ``--dry-run`` 走的都是它。
    """
    sidecar = dict(sidecar or {})
    result = ImportResult(payload={}, fmt="native" if is_native(raw) else "ccv2")

    if result.fmt == "native":
        payload = {name: raw[name] for name in PAYLOAD_FIELDS if name in raw}
        payload["slug"] = raw.get("slug", "")
    else:
        payload = _from_ccv2(raw, result)

    for name in (*PAYLOAD_FIELDS, "slug"):
        if name in sidecar:
            payload[name] = sidecar[name]

    payload["slug"] = str(slug or payload.get("slug") or "").strip()
    if not payload["slug"]:
        payload["slug"] = slug_from_name(str(_ccv2_card(raw).get("name") or ""))

    overrides = {"source": source, "license": license_, "author": author}
    for name in RIGHTS_FIELDS:
        value = str(overrides[name] or payload.get(name) or DEFAULT_RIGHTS[name]).strip()
        payload[name] = value

    allowed, message = license_policy(payload["license"])
    if not allowed:
        result.can_activate = False
        result.warnings.append(message)
    if result.fmt == "ccv2" and not (source or license_ or sidecar.get("license")):
        result.notes.append("未给 --license / --source,按 self 落库(假定这是自己的卡)")

    payload = {name: payload[name] for name in ("slug", *PAYLOAD_FIELDS) if name in payload}
    problems = persona_data.validate_persona(payload)
    if problems:
        raise PersonaImportError("人设 linter 未通过(一行都没写库):\n"
                                 + "\n".join(f"  - {item}" for item in problems))
    result.payload = payload
    return result


def license_policy(value: str) -> tuple[bool, str]:
    """判定协议是否允许启用。

    参数说明:
        value: 协议名,如 ``self`` / ``MIT`` / ``CC-BY`` / ``CC-BY-NC-SA``。

    返回参数:
        ``(是否允许启用, 告警文案)``;允许时告警为空串。

    使用示例:
        ``license_policy("CC-BY-NC")`` 返回 ``(False, "...NC...")``

    备注信息:
        只允许 ``self`` / ``MIT`` / ``CC0`` / ``CC-BY``;NC 类落库但强制 ``is_active=False``
        (设计稿 §4.4 最后一条);其余协议直接拒 —— 版权不明的人设不该进库。
    """
    key = str(value or "").strip().lower()
    if key in ALLOWED_LICENSES:
        return True, ""
    if "nc" in re.split(r"[-_\s]+", key):
        return False, f"协议 {value} 属于 NC(非商用)类:只作内部参考,落库但强制 is_active=False"
    raise PersonaImportError(
        f"协议 {value!r} 不在允许清单 {ALLOWED_LICENSES} 里(允许 NC 类,但会强制不启用)")


def slug_from_name(name: str) -> str:
    """从角色名派生一个合法 slug(中文名转不出拼音时退回 ``ccv2_<hash8>``)。

    参数说明:
        name: CCv2 的 ``data.name``。

    返回参数:
        小写字母开头的 ``[a-z0-9_]`` 串,长度 2–32;取不出来时返回空串。

    使用示例:
        ``slug_from_name("Xiaoman")`` → ``"xiaoman"``;``slug_from_name("小满")`` → ``"ccv2_3f2a9c1d"``

    备注信息:
        中文没法直接当 slug,这里不引拼音库(多一个依赖只为一件小事),改用名字的 sha256
        前 8 位;同一个名字永远得到同一个 slug,``--slug`` 可以覆盖它。
    """
    ascii_part = re.sub(r"[^a-z0-9]+", "_", str(name or "").strip().lower()).strip("_")
    if re.match(r"^[a-z][a-z0-9_]{1,31}$", ascii_part):
        return ascii_part
    if not str(name or "").strip():
        return ""
    digest = hashlib.sha256(str(name).strip().encode("utf-8")).hexdigest()[:8]
    return f"{SLUG_FALLBACK_PREFIX}{digest}"


def parse_mes_example(text: str) -> list[list[str]]:
    """把 CCv2 的 ``mes_example`` 文本切成「用户/角色」对。

    参数说明:
        text: CCv2 的 ``mes_example`` 原文,多组用 ``<START>`` 分隔。

    返回参数:
        ``[[用户台词, 角色台词], ...]``;切不出任何一组时返回空列表。

    使用示例:
        ``parse_mes_example("<START>\\n{{user}}: 在吗\\n{{char}}: 在")``

    备注信息:
        行首标记支持 ``{{user}}`` / ``{{char}}`` 与中文 ``用户:`` / ``角色:``;不以标记开头的行
        接到上一段(多行台词)。只有「用户紧接角色」的相邻两段才算一组,顺序不对就跳过。
    """
    if not isinstance(text, str) or not text.strip():
        return []
    pairs: list[list[str]] = []
    for block in START_BLOCK.split(text):
        segments: list[list[str]] = []
        for line in block.splitlines():
            stripped = line.strip()
            if not stripped:
                continue
            kind, rest = _classify_line(stripped)
            if kind:
                segments.append([kind, rest])
            elif segments:
                segments[-1][1] = f"{segments[-1][1]}\n{stripped}"
        index = 0
        while index < len(segments) - 1:
            if segments[index][0] == "user" and segments[index + 1][0] == "char":
                user_text = segments[index][1].strip()
                char_text = segments[index + 1][1].strip()
                if user_text and char_text:
                    pairs.append([user_text, char_text])
                index += 2
            else:
                index += 1
    return pairs


def split_personality(value: object) -> list[str]:
    """把 CCv2 的 ``personality``(逗号 / 顿号分隔的文本或数组)拆成标签列表。

    参数说明:
        value: 原文,可能是字符串、数组或空值。

    返回参数:
        去空去重的标签列表。

    使用示例:
        ``split_personality("温和, 有边界感、不急着给建议")``

    备注信息:
        同一个标签大小写不同不算重复(人设标签是中文,不区分大小写没有意义)。
    """
    raw_items = value if isinstance(value, list) else [value]
    tags: list[str] = []
    for item in raw_items:
        if item is None:
            continue
        for piece in PERSONALITY_SEPARATORS.split(str(item)):
            tag = piece.strip()
            if tag and tag not in tags:
                tags.append(tag)
    return tags


def truncate(text: str, limit: int) -> tuple[str, bool]:
    """按字符数截断文本。

    参数说明:
        text: 原文。
        limit: 上限字符数。

    返回参数:
        ``(截断后的文本, 是否真的截断过)``。

    使用示例:
        ``truncate("很长的描述", SCENARIO_MAX)``

    备注信息:
        按字符而不是字节计,中文按 1 个字算 —— linter 也是这么量的。
    """
    text = str(text or "")
    if len(text) <= limit:
        return text, False
    return text[:limit], True


def diff_payload(row, payload: dict) -> list[tuple[str, object, object]]:
    """列出「库里最新版本」与「将要写入」的字段差异。

    参数说明:
        row: ``BotPersona`` 实例,可为 ``None``(该 slug 还没有任何版本)。
        payload: 将要写入的字段字典。

    返回参数:
        ``[(字段名, 旧值, 新值), ...]``;``row`` 为 ``None`` 时旧值统一是 ``None``。

    使用示例:
        ``diff_payload(BotPersona.objects.filter(slug="xiaoman").first(), payload)``

    备注信息:
        只比较 ``payload`` 里出现的字段;``slug`` 也参与比较,便于发现「换了 slug 的同一张卡」。
    """
    changes = []
    for name, value in payload.items():
        old = getattr(row, name, None) if row is not None else None
        if old != value:
            changes.append((name, old, value))
    return changes


def _classify_line(line: str) -> tuple[str, str]:
    """判定一行台词是用户说的、角色说的,还是续行。

    参数说明:
        line: 已 strip 的一行。

    返回参数:
        ``("user" | "char" | "", 去掉标记后的台词)``;``""`` 表示续行。

    使用示例:
        ``_classify_line("{{char}}: 在呢")``

    备注信息:
        标记后面允许跟 ``:`` / ``:`` 或空格,也允许没有分隔符(如 ``{{user}} 你好``)。
    """
    lowered = line.lower()
    for kind, markers in (("user", USER_MARKERS), ("char", CHAR_MARKERS)):
        for marker in markers:
            if lowered.startswith(marker.lower()):
                rest = line[len(marker):].lstrip()
                return kind, rest.lstrip(":： 　")
    return "", line


def _from_ccv2(raw: dict, result: ImportResult) -> dict:
    """把 CCv2 的 ``data`` 映射成本仓字段(不含 slug 与协议)。

    参数说明:
        raw: 整份 CCv2(``{"spec": ..., "data": {...}}`` 或直接是 ``data`` 本身)。
        result: 用来记录丢弃的键、告警与提示。

    返回参数:
        本仓形状的部分字段字典;CCv2 没有对应物的字段不出现(交给 linter 点名)。

    使用示例:
        ``_from_ccv2(card, ImportResult(payload={}, fmt="ccv2"))``

    备注信息:
        ``mes_example`` 切不出两组时抛 ``PersonaImportError``:示例对话是人设里最贵的部分,
        静默导进来一份没有示例的原型,运行时语气会直接跑偏。
    """
    card = _ccv2_card(raw)
    discarded = sorted(name for name in card if name not in CCV2_CONSUMED)
    result.discarded = discarded
    for name in CCV2_DANGEROUS:
        if name in discarded:
            result.warnings.append(f"已丢弃 {name}(它优先级最高,会覆盖我们的护栏)")

    description = str(card.get("description") or "").strip()
    scenario_raw = str(card.get("scenario") or "").strip() or description
    scenario, cut = truncate(scenario_raw, SCENARIO_MAX)
    if cut:
        result.notes.append(f"scenario 超长,已截断到 {SCENARIO_MAX} 字")

    payload: dict = {"scenario": scenario}
    tagline = str(card.get("tagline") or "").strip() or _first_sentence(description)
    if not tagline:
        tagline = str(card.get("name") or "").strip()
        if tagline:
            result.notes.append("输入没有 tagline,已用角色名兜住")
    tagline, tagline_cut = truncate(tagline, TAGLINE_MAX)
    if tagline_cut:
        result.notes.append(f"tagline 超长,已截断到 {TAGLINE_MAX} 字")
    payload["tagline"] = tagline

    personality = split_personality(card.get("personality"))
    if personality:
        payload["personality"] = personality

    alternates = card.get("alternate_greetings")
    alternates = alternates if isinstance(alternates, list) else []
    first_mes = _dedupe_texts([card.get("first_mes"), *alternates])
    if first_mes:
        payload["first_mes"] = first_mes

    examples = parse_mes_example(str(card.get("mes_example") or ""))
    if len(examples) < 2:
        raise PersonaImportError(
            "mes_example 切不出至少 2 组「用户/角色」对话:"
            "行首要用 {{user}}: / {{char}}: 标记,多组用 <START> 分隔")
    payload["mes_example"] = examples
    return payload


def _ccv2_card(raw: dict) -> dict:
    """取出 CCv2 里真正装角色内容的 ``data`` 字典。

    参数说明:
        raw: ``read_card`` 的结果。

    返回参数:
        角色字段字典;输入本身就是扁平时返回自身。

    使用示例:
        ``_ccv2_card({"spec": "chara_card_v2", "data": {"name": "小满"}})``

    备注信息:
        有些导出工具把 ``data`` 的内容直接摊在顶层,所以这里两种形状都接受。
    """
    inner = raw.get("data")
    return inner if isinstance(inner, dict) else raw


def _first_sentence(text: str) -> str:
    """取文本的第一句(句号 / 问号 / 感叹号 / 换行都算断句)。

    参数说明:
        text: 原文。

    返回参数:
        第一句;原文为空时返回空串。

    使用示例:
        ``_first_sentence("她爱听人说话。也爱记细节。")``

    备注信息:
        CCv2 的 ``description`` 常是一大段,截第一句当 ``tagline`` 比整段截断更像人写的。
    """
    pieces = re.split(r"[。！？!?\n]", str(text or "").strip(), maxsplit=1)
    return pieces[0].strip() if pieces else ""


def _dedupe_texts(values: list) -> list[str]:
    """把一组文本去空、去重并保持顺序。

    参数说明:
        values: 任意值列表(非字符串一律转成字符串后判断)。

    返回参数:
        去空去重后的字符串列表。

    使用示例:
        ``_dedupe_texts(["嗨", "", "嗨", "在吗"])``

    备注信息:
        ``alternate_greetings`` 里常有与首条重复的内容,重复的开场白会让用户抽到同一句。
    """
    result: list[str] = []
    for value in values:
        text = str(value or "").strip()
        if text and text not in result:
            result.append(text)
    return result


def _read_png_card(path: Path) -> dict:
    """读 PNG 里 ``chara`` 文本块并解析成字典。

    参数说明:
        path: PNG 文件路径。

    返回参数:
        解析后的角色卡字典。

    使用示例:
        ``_read_png_card(Path("card.png"))``

    备注信息:
        CCv2 的 PNG 约定是 tEXt 块 ``chara`` 存 base64 的 JSON;少数工具直接存明文 JSON,
        两种都认。图片本体只读不存。
    """
    chunks = _png_text_chunks(path)
    payload = chunks.get("chara") or chunks.get("ccv2") or ""
    if not payload.strip():
        raise PersonaImportError(f"{path.name} 里没有 chara 文本块(不是 CCv2 PNG)")
    text = payload.strip()
    try:
        text = base64.b64decode(text, validate=True).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        pass  # 明文 JSON 的写法,按原样解析
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        raise PersonaImportError(f"{path.name} 的 chara 块不是合法 JSON:{exc}") from exc


def _png_text_chunks(path: Path) -> dict[str, str]:
    """读出 PNG 里全部 tEXt / iTXt 文本块。

    参数说明:
        path: PNG 文件路径。

    返回参数:
        ``{关键字: 文本}``;同关键字出现多次时取第一份。

    使用示例:
        ``_png_text_chunks(Path("card.png"))["chara"]``

    备注信息:
        自己按 PNG 规范走块链,不引 Pillow:导入只需要元数据,而 Pillow 解码会吃掉内存
        也更容易被畸形图片拖住。``iTXt`` 的压缩标志为 1 时用 zlib 解压。
    """
    raw = path.read_bytes()
    if not raw.startswith(PNG_SIGNATURE):
        raise PersonaImportError(f"{path.name} 不是 PNG(签名不对)")
    chunks: dict[str, str] = {}
    offset = len(PNG_SIGNATURE)
    while offset + 8 <= len(raw):
        length = int.from_bytes(raw[offset:offset + 4], "big")
        chunk_type = raw[offset + 4:offset + 8]
        body = raw[offset + 8:offset + 8 + length]
        offset += 12 + length
        try:
            if chunk_type == b"tEXt":
                keyword, _, text = body.partition(b"\x00")
                chunks.setdefault(keyword.decode("latin-1"), text.decode("utf-8", "replace"))
            elif chunk_type == b"iTXt":
                chunks.setdefault(*_parse_itxt(body))
        except (UnicodeDecodeError, zlib.error, ValueError):
            continue  # 单个块坏掉不该让整份卡不可读
        if chunk_type == b"IEND":
            break
    return chunks


def _parse_itxt(body: bytes) -> tuple[str, str]:
    """解析一个 iTXt 块的关键字与文本。

    参数说明:
        body: 去掉长度与类型之后的块内容。

    返回参数:
        ``(关键字, 文本)``。

    使用示例:
        ``_parse_itxt(b"chara\\x00\\x00\\x00\\x00\\x00{...}")``

    备注信息:
        结构是 ``关键字\\0 压缩标志 压缩方法 语言标签\\0 译名\\0 文本``;压缩标志为 1 时
        文本是 zlib 流。
    """
    keyword, _, rest = body.partition(b"\x00")
    compressed = rest[:1] == b"\x01"
    rest = rest[2:]
    _language, _, rest = rest.partition(b"\x00")
    _translated, _, text = rest.partition(b"\x00")
    if compressed:
        text = zlib.decompress(text)
    return keyword.decode("latin-1"), text.decode("utf-8", "replace")
