"""产品帮助知识库(搭子扩展 P1):切分、版本流、中文二元词组倒排索引与引用校验。

首期只做**词面检索**(spec §3.2):按当前发布版本在本地建一份中文二元词组倒排索引,
标题 / 别名 / 正文分别匹配后用 BM25 排序;不调模型、不调嵌入、不碰 Qdrant。

设计要点:
    1. **版本先于内容**:片段以 ``(article, version, seq)`` 唯一定位;检索只认
       ``article.status=published`` 且 ``chunk.version == article.published_version``
       的片段。撤回只需改状态,旧片段**立即**失去引用资格;缓存键含发布版本指纹,
       旧缓存不可达,再由异步任务删掉旧键(spec §3.1);
    2. **无依据不编**:检索前先判「是不是产品知识问题」并生成最小查询、去掉可识别个人信息;
       没有足够证据就返回 ``no_evidence`` 让编排器回固定提示,普通陪聊返回 ``chat`` 不强塞资料;
    3. **引用只有短编号**:送进模型的片段只带本轮 ``[1]`` / ``[2]`` 编号;模型返回
       ``source_ids`` 后由这里校验是否属于本轮有效片段,再拼「依据《标题》· 小节」;
       模型自己的任何网址都不采信(由编排器判 URL 后回固定提示);
    4. **只收审核过的帮助文档**:``load_source`` 只认显式 ``manifest.json`` 列出的本地
       Markdown / 纯文本,拒绝 URL、拒绝整仓扫描、拒绝运维手册与聊天记录 —— 没有目录遍历,
       就没有「顺手把什么导进来了」。

注意事项:
    这里**不存向量**也不生成嵌入:``bot/memory.py`` 的 1 维占位向量不能参与语义搜索
    (spec §3.2),公共知识集合的向量增强是后续可选单,别在本模块里偷偷加。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§3、§7.1、§8)
    - 运维手册:docs/ops/bot-knowledge.md

文件信息:
    文件名称          bot/knowledge.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P1:帮助知识库、词面检索与引用校验
"""

import hashlib
import json
import logging
import math
import re
import time
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from django.conf import settings
from django.core.cache import cache
from django.db import transaction
from django.utils import timezone

from .models import KnowledgeArticle, KnowledgeChunk

logger = logging.getLogger(__name__)

#: 检索结果的三态:普通陪聊 / 产品问题但无有效证据 / 有有效证据
KIND_CHAT = "chat"
KIND_NO_EVIDENCE = "no_evidence"
KIND_EVIDENCE = "evidence"

#: 默认过滤条件(spec §3.3:先限定语言、受众与有效版本,再排序)
DEFAULT_LANGUAGE = "zh"
DEFAULT_AUDIENCE = "user"

#: 切分口径(spec §3.1):约 300–500 汉字一段;问答对允许稍长但不超过硬上限
MIN_CHARS = 300
MAX_CHARS = 500
HARD_MAX_QA_CHARS = 800

#: BM25 参数与三个字段的权重(标题 / 别名 / 正文分别匹配,再加权求和)
BM25_K1 = 1.5
BM25_B = 0.75
FIELD_WEIGHTS = {"title": 3.0, "alias": 2.0, "body": 1.0}
FIELDS = tuple(FIELD_WEIGHTS)

#: 缓存键前缀(实际键 = 前缀 + 发布版本指纹,所以旧缓存天然不可达)
INDEX_CACHE_PREFIX = "bot:knowledge:index:"

#: 产品知识问题的信号词:命中才触发检索(普通陪聊不强塞资料)
PRODUCT_TERMS = (
    "记忆", "设置", "绑定", "解绑", "搭子", "账号", "注销", "隐私", "拉黑", "黑名单",
    "举报", "照片", "头像", "昵称", "签名", "资料", "广场", "动态", "评论", "点赞",
    "通知", "消息", "验证码", "登录", "手机号", "在线", "会员", "功能", "帮助",
    "重新绑定", "关闭", "清空", "删除", "撤回", "主动消息", "情绪", "好感", "反馈",
    "屏蔽", "推荐", "匹配", "实名", "位置", "地区", "摘要", "会话", "点踩", "会员",
    "金币", "充值", "发票", "邮箱", "主题", "礼物", "语音", "积分", "支付", "直播",
    "密码", "隐藏", "在线", "模式", "背景",
)

#: 最小查询要剥掉的寒暄 / 虚词(只影响检索,不改用户原话)
QUERY_FILLERS = (
    "请问", "你好", "您好", "那个", "这个", "我想问", "想问", "想知道", "帮我", "麻烦",
    "能不能", "可不可以", "可以", "一下", "告诉我", "说说", "解释", "什么意思", "怎么回事",
)
QUERY_STOP_CHARS = "了吗呢啊吧呀哦嗯啦的得地我你他她它是在有和与就都也还又很把被给让请"

#: 可识别个人信息(检索前必须去掉,别把手机号之类发进索引查询)
PII_PATTERNS = (
    re.compile(r"https?://\S+", re.I),
    re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
    re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)"),
    re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)"),
    re.compile(r"(?<!\d)\d{12,19}(?!\d)"),
    re.compile(r"@\S+"),
)

#: 模型口径里不允许出现的网址(来源标题由后端拼,不来自模型)
URL_RE = re.compile(r"(https?://|www\.|[a-z0-9-]+\.(?:com|cn|net|org|io)(?:/|\b))", re.I)

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-zA-Z0-9]+")
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")
_QUESTION_RE = re.compile(r"^\s*(问|Q|问题)\s*[:：]", re.I)
_ANSWER_RE = re.compile(r"^\s*(答|A|回答)\s*[:：]", re.I)
_EXCEPTION_RE = re.compile(r"(如果|若|但是|不过|例外|注意)")
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")

#: 固定提示(spec §3.3:无证据 / 条款冲突 / 缺引用或引用失效 → 固定话术,不让模型自由发挥)
FALLBACK_NO_EVIDENCE = (
    "这个我在帮助里没查到确切的说明。你可以把问题说得再具体一点,"
    "或者到「我的 → 设置」里看看。"
)
FALLBACK_CONFLICT = (
    "对这一点帮助里的说法不一致,我不想瞎说。你是在哪个页面看到的,"
    "或者能说得更具体一点吗？"
)
FALLBACK_NO_CITATION = (
    "这个我拿不准,不敢乱说。你可以在「我的 → 设置」里看看,或者换个说法再问我。"
)
FALLBACK_STALE = "帮助说明刚刚更新了,我这边还没跟上。你再问我一次好吗？"

#: 单次来源的最大文件大小(字节)与允许的扩展名:只收审核过的纯文本 / Markdown
MAX_SOURCE_FILE_BYTES = 200_000
ALLOWED_SOURCE_SUFFIXES = (".md", ".txt")


class KnowledgeSourceError(ValueError):
    """知识来源不合法(URL、缺 manifest、文件越界、格式不对等)。"""


class KnowledgeNotFound(LookupError):
    """要发布 / 撤回 / 回切的文章或版本不存在。"""


@dataclass
class EvidenceChunk:
    """一条进入本轮引用的帮助片段。

    Attributes:
        short_id: 本轮临时短编号(``"1"`` / ``"2"`` / ``"3"``),只在本轮有效。
        chunk_id: ``KnowledgeChunk`` 主键(发送前复查用)。
        article_id: 文章主键。
        slug: 文章代号。
        title: 文章标题。
        version: 片段所属版本。
        seq: 片段在文章内的序号。
        section_path: 小节路径(引用后缀)。
        content: 片段正文。
        content_digest: 片段内容摘要(发送前复查内容有没有被改过)。
        score: BM25 排序分。
        citation: 拼好的「依据《标题》· 小节」。
    """

    short_id: str
    chunk_id: int
    article_id: int
    slug: str
    title: str
    version: int
    seq: int
    section_path: str
    content: str
    content_digest: str = ""
    score: float = 0.0
    citation: str = ""


@dataclass
class Retrieval:
    """一次检索的结果(显式状态,不靠异常控制流程)。

    Attributes:
        kind: ``chat``(不是产品问题)/ ``no_evidence``(产品问题但无有效证据)/
            ``evidence``(有可引用片段)。
        reason: ``no_evidence`` 或 ``chat`` 时的原因(``empty`` / ``no_index`` /
            ``irrelevant`` / ``conflict`` / ``not_product``)。
        query: 去掉个人信息与寒暄后的最小查询。
        version_key: 本次依据的发布版本指纹(缓存键就用它)。
        chunks: 按分数排序的片段(最多 ``BOT_KNOWLEDGE_TOP_K`` 条)。
        elapsed_ms: 检索耗时(毫秒)。
    """

    kind: str = KIND_CHAT
    reason: str = ""
    query: str = ""
    version_key: str = ""
    chunks: list[EvidenceChunk] = field(default_factory=list)
    elapsed_ms: int = 0

    def prompt_payload(self) -> list[dict]:
        """转成 ``prompt.knowledge_block`` 需要的字典列表。

        返回参数:
            ``[{"short_id", "title", "section_path", "content"}, ...]``。

        使用示例:
            ``chunks = retrieval.prompt_payload()``(见 ``bot/orchestrator.py``)

        备注信息:
            只给短编号与正文:文章 id / 版本 / 分数都不进模型。
        """
        return [{"short_id": item.short_id, "title": item.title,
                 "section_path": item.section_path, "content": item.content}
                for item in self.chunks]


def digest_text(text: str) -> str:
    """算一段文本的 sha256 十六进制摘要(去重用)。

    参数说明:
        text: 任意文本。

    返回参数:
        64 位十六进制串;空串返回空串。

    使用示例:
        ``digest = digest_text("## 关闭与清空\\n...")``

    备注信息:
        不依赖 Python 内置 ``hash``(带进程随机盐,重启后同一内容两个键)。
    """
    value = str(text or "").strip()
    if not value:
        return ""
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def normalize_text(text: str) -> str:
    """把文本归一成「可比较」的形式:去空白、转小写、去标点。

    参数说明:
        text: 原始文本。

    返回参数:
        只保留汉字、字母、数字的字符串。

    使用示例:
        ``normalize_text("关闭记忆, 聊天记录还在吗?")`` 得到 ``"关闭记忆聊天记录还在吗"``

    备注信息:
        归一化同时服务分词与去重摘要;两处必须同一份口径。
    """
    return re.sub(r"[^\w\u4e00-\u9fff]+", "", str(text or "").lower())


def tokenize(text: str) -> list[str]:
    """中文按二元词组、英文数字按词切分(词面检索的 token 来源)。

    参数说明:
        text: 待切分文本(通常是已归一化的查询或片段字段)。

    返回参数:
        token 列表(保留重复,供词频统计用)。

    使用示例:
        ``tokenize("关闭记忆设置")`` 得到 ``["关闭", "闭记", "记忆", "忆设", "设置"]``

    备注信息:
        中文不依赖分词器:二元词组对同义改写弱一些,但零依赖、快、可解释;
        单字成词(一个汉字)时退回单字,避免空结果。
    """
    result: list[str] = []
    for run in _CJK_RE.findall(str(text or "")):
        if len(run) == 1:
            result.append(run)
        else:
            result.extend(run[index:index + 2] for index in range(len(run) - 1))
    for word in _WORD_RE.findall(str(text or "")):
        result.append(word.lower())
    return result


def strip_pii(text: str) -> str:
    """去掉可识别个人信息(手机号、邮箱、证件号、链接、@用户名)。

    参数说明:
        text: 用户这一轮的原话。

    返回参数:
        去掉个人信息后的文本。

    使用示例:
        ``clean = strip_pii("我的手机号 13812345678,记忆怎么关")``

    备注信息:
        只用于**生成检索查询**,不改用户原话与最终回复;手机号等本来就不该进索引查询。
    """
    value = str(text or "")
    for pattern in PII_PATTERNS:
        value = pattern.sub(" ", value)
    return value


def minimize_query(text: str, limit: int = 64) -> str:
    """把当前问题缩成最小检索查询(先去个人信息,再去寒暄与虚词)。

    参数说明:
        text: 用户这一轮的原话。
        limit: 查询最长字符数(超过截断,防止长文本拖慢检索)。

    返回参数:
        最小查询字符串;只剩寒暄或个人信息时返回空串。

    使用示例:
        ``query = minimize_query("你好,请问关闭记忆后聊天记录还在吗?")``

    备注信息:
        这一步**在检索前**做(spec §3.2):只把核心名词留给倒排索引,既降噪也降延迟。
    """
    value = strip_pii(text).strip()
    for phrase in QUERY_FILLERS:
        value = value.replace(phrase, " ")
    value = re.sub(r"[\s\W_]+", "", value)
    value = "".join(char for char in value if char not in QUERY_STOP_CHARS)
    return value[:max(0, int(limit))]


def is_product_question(text: str) -> bool:
    """判一句话是不是「产品知识问题」(命中产品词表才算)。

    参数说明:
        text: 用户这一轮的原话。

    返回参数:
        True 表示应该去帮助知识库里查一下。

    示例::
        ``is_product_question("关闭记忆后聊天记录还在吗")`` -> True
        ``is_product_question("今天好累")`` -> False

    备注信息:
        普通陪聊不触发检索、不强塞资料(spec §3.3);词表是**确定性**的,
        宁可多查一次(无证据会回固定提示),也不要漏掉真正的产品问题。
    """
    value = str(text or "")
    return any(term in value for term in PRODUCT_TERMS)


def contains_url(text: str) -> bool:
    """判断文本里有没有网址(模型输出的来源网址一律不算数)。

    参数说明:
        text: 气泡文本(或拼起来的气泡)。

    返回参数:
        True 表示出现了 http(s) / www. / 常见域名。

    使用示例:
        ``if knowledge.contains_url(raw): 回固定提示``

    备注信息:
        来源标题由后端从片段元数据拼,模型没有生成网址的余地(spec §3.3)。
    """
    return bool(URL_RE.search(str(text or "")))


# --- Markdown 切分(spec §3.1:约 300–500 汉字,保留标题与小节路径,问答对/例外尽量不拆) ---

def _split_blocks(lines: list[str]) -> list[str]:
    """把一个小节的行按空行切成段落块。

    参数说明:
        lines: 小节内的原始行。

    返回参数:
        块列表(每个块是一段连续非空行)。

    使用示例:
        ``blocks = _split_blocks(["问:...", "答:...", "", "下一段"])``

    备注信息:
        按空行切而不是按行切:问答对常写成相邻两行,按行切会把「答」拆到下一段。
    """
    blocks: list[str] = []
    current: list[str] = []
    for line in lines:
        if line.strip():
            current.append(line.rstrip())
        elif current:
            blocks.append("\n".join(current).strip())
            current = []
    if current:
        blocks.append("\n".join(current).strip())
    return [block for block in blocks if block]


def _is_qa_block(block: str) -> bool:
    """判断一个块是不是问答对(有「问:」且有「答:」)。

    参数说明:
        block: 段落块文本。

    返回参数:
        True 表示是问答对。

    使用示例:
        ``_is_qa_block("问:...\\n答:...")``

    备注信息:
        问答对是「问题 + 条件例外 + 答案」的完整单元,尽量整块保留。
    """
    lines = block.splitlines()
    return (any(_QUESTION_RE.match(line) for line in lines)
            and any(_ANSWER_RE.match(line) for line in lines))


def _split_long_text(text: str, max_chars: int) -> list[str]:
    """把超长文本按句子切成不超过 ``max_chars`` 的若干段。

    参数说明:
        text: 超长段落块。
        max_chars: 每段上限(字符数)。

    返回参数:
        切好的文本段列表(逐段不超过上限,除非单句本身超长)。

    使用示例:
        ``_split_long_text(block, MAX_CHARS)``

    备注信息:
        优先在句末标点切;单句超长时才硬切(硬切至少保证不丢内容)。
    """
    if len(text) <= max_chars:
        return [text]
    sentences = [part for part in re.split(r"(?<=[。！？!?；;\n])", text) if part.strip()]
    pieces: list[str] = []
    buffer = ""
    for sentence in sentences:
        if len(sentence) > max_chars:
            if buffer.strip():
                pieces.append(buffer.strip())
                buffer = ""
            for index in range(0, len(sentence), max_chars):
                pieces.append(sentence[index:index + max_chars].strip())
            continue
        if len(buffer) + len(sentence) <= max_chars:
            buffer += sentence
        else:
            if buffer.strip():
                pieces.append(buffer.strip())
            buffer = sentence
    if buffer.strip():
        pieces.append(buffer.strip())
    return [piece for piece in pieces if piece]


def _split_qa_block(block: str, max_chars: int) -> list[str]:
    """把超长问答对在「答:」处分离,再各自按长度切(不把问和答混切成半句)。

    参数说明:
        block: 问答对文本块。
        max_chars: 每段上限(字符数)。

    返回参数:
        切好的文本段列表。

    使用示例:
        ``_split_qa_block(block, MAX_CHARS)``

    备注信息:
        只在「答:」前断开:问题与答案各自仍是完整句子,比按字数硬切可读。
    """
    lines = block.splitlines()
    answer_at = next((index for index, line in enumerate(lines)
                      if _ANSWER_RE.match(line)), None)
    if answer_at is None or answer_at == 0:
        return _split_long_text(block, max_chars)
    question = "\n".join(lines[:answer_at]).strip()
    answer = "\n".join(lines[answer_at:]).strip()
    pieces = []
    if question:
        pieces.extend(_split_long_text(question, max_chars))
    if answer:
        pieces.extend(_split_long_text(answer, max_chars))
    return pieces


def _chunk_section(section_path: str, blocks: list[str]) -> list[dict]:
    """把一个小节的段落块合并成约 300–500 汉字的片段。

    参数说明:
        section_path: 小节路径(如「关闭与清空」)。
        blocks: ``_split_blocks`` 切出的段落块。

    返回参数:
        ``[{"section_path", "content"}, ...]``。

    使用示例:
        ``chunks = _chunk_section("关闭与清空", blocks)``

    备注信息:
        合并规则是确定性的:按块顺序往当前片段里加,加进去不超过上限就加;
        条件例外块(如果 / 但是 / 注意)尽量跟着前文走;问答对整块保留,
        超过硬上限(800 字)时才在「答:」处断开。
    """
    units: list[tuple[str, bool]] = []
    for block in blocks:
        qa = _is_qa_block(block)
        if len(block) <= MAX_CHARS or (qa and len(block) <= HARD_MAX_QA_CHARS):
            units.append((block, bool(_EXCEPTION_RE.search(block))))
            continue
        pieces = _split_qa_block(block, MAX_CHARS) if qa else _split_long_text(block, MAX_CHARS)
        units.extend((piece, False) for piece in pieces)

    chunks: list[dict] = []
    buffer = ""
    for text, is_exception in units:
        if not buffer:
            buffer = text
            continue
        candidate = f"{buffer}\n{text}"
        if len(candidate) <= MAX_CHARS and (len(buffer) < MIN_CHARS or is_exception):
            buffer = candidate
        else:
            chunks.append({"section_path": section_path, "content": buffer.strip()})
            buffer = text
    if buffer.strip():
        chunks.append({"section_path": section_path, "content": buffer.strip()})
    return chunks


def chunk_markdown(markdown: str, *, title: str = "") -> list[dict]:
    """把一篇审核过的 Markdown / 纯文本切成可检索的片段。

    参数说明:
        markdown: 文章全文;``# 一级标题`` 视为文章标题不进入小节路径。
        title: manifest 里的文章标题(仅用于兜底:空正文时返回空列表)。

    返回参数:
        ``[{"section_path", "content", "content_digest"}, ...]``;没有正文时返回空列表。

    使用示例:
        ``chunks = chunk_markdown(Path("memory.md").read_text())``

    备注信息:
        保留「小节路径」而不是把标题拼进正文:正文只放这一节说的话,
        标题与小节路径走单独的索引字段(spec §3.2:标题、别名、正文分别匹配)。
    """
    text = str(markdown or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        return []
    sections: list[tuple[str, list[str]]] = []
    path: list[str] = []
    lines: list[str] = []
    for raw in text.splitlines():
        match = _HEADING_RE.match(raw)
        if match:
            if lines:
                sections.append((" · ".join(path), lines))
                lines = []
            level = len(match.group(1))
            heading = match.group(2).strip()
            if level == 1:
                path = []
            else:
                path = path[:max(0, level - 2)] + [heading]
            continue
        lines.append(raw)
    if lines:
        sections.append((" · ".join(path), lines))

    result: list[dict] = []
    for section_path, section_lines in sections:
        blocks = _split_blocks(section_lines)
        if not blocks:
            continue
        for chunk in _chunk_section(section_path, blocks):
            content = chunk["content"].strip()
            if not content:
                continue
            result.append({
                "section_path": chunk["section_path"],
                "content": content,
                "content_digest": digest_text(content),
            })
    # 同一篇文章里完全相同的片段只留第一条(内容摘要用于去重)
    seen: set[str] = set()
    unique: list[dict] = []
    for chunk in result:
        if chunk["content_digest"] in seen:
            continue
        seen.add(chunk["content_digest"])
        unique.append(chunk)
    if not unique and title:
        return []
    return unique


# --- 来源装载与版本流 ---

def _resolve_source(source) -> tuple[Path, Path]:
    """校验知识来源路径,返回 ``(根目录, manifest 路径)``。

    参数说明:
        source: 本地目录(内含 ``manifest.json``)或 ``manifest.json`` 路径。

    返回参数:
        ``(根目录, manifest.json 的绝对路径)``。

    使用示例:
        ``base, manifest = _resolve_source("chatapp/bot/data/knowledge/corpus")``

    备注信息:
        只接受本地显式清单:带 ``://`` 的一律拒绝(不抓 URL),没有 manifest 的目录
        一律拒绝(不整仓扫描);路径里出现 ``.git`` / ``docs/ops`` 也拒绝(不导运维手册)。
    """
    raw = str(source or "").strip()
    if not raw or "://" in raw:
        raise KnowledgeSourceError("知识来源只接受本地目录或 manifest.json,不接受 URL")
    raw_path = Path(raw).expanduser()
    if raw_path.is_absolute():
        candidates = [raw_path]
    else:
        # 同时容忍「在 chatapp/ 下用 bot/data/…」与「在仓库根用 chatapp/bot/data/…」
        candidates = [Path.cwd() / raw_path, Path(settings.BASE_DIR) / raw_path,
                      Path(settings.BASE_DIR).parent / raw_path]
    path = next((item.resolve() for item in candidates if item.exists()), None)
    if path is None:
        raise KnowledgeSourceError(f"知识来源不存在:{raw}")
    if path.is_file():
        if path.name != "manifest.json":
            raise KnowledgeSourceError("知识来源文件必须是 manifest.json")
        manifest = path
        base = path.parent
    else:
        base = path
        manifest = base / "manifest.json"
        if not manifest.is_file():
            raise KnowledgeSourceError("知识来源目录缺少 manifest.json(不做整仓扫描)")
    parts = {part.lower() for part in base.parts}
    if ".git" in parts or ("docs" in parts and "ops" in parts):
        raise KnowledgeSourceError("知识来源不允许是仓库根 / 运维手册目录")
    return base, manifest


def _read_article_body(base: Path, entry: dict) -> str:
    """按 manifest 条目读一篇审核过的正文文件。

    参数说明:
        base: 来源根目录。
        entry: manifest 里的单条文章声明(含 ``file``)。

    返回参数:
        文件正文文本。

    使用示例:
        ``body = _read_article_body(base, entry)``

    备注信息:
        只读 manifest 明确点名的文件:后缀限 ``.md`` / ``.txt``、大小有上限、
        解析后必须仍在根目录内(防 ``../`` 穿越)。
    """
    name = str(entry.get("file") or "").strip()
    if not name:
        raise KnowledgeSourceError("manifest 条目缺少 file")
    path = (base / name).resolve()
    try:
        path.relative_to(base)
    except ValueError as exc:
        raise KnowledgeSourceError(f"文章文件越出知识来源目录:{name}") from exc
    if path.suffix.lower() not in ALLOWED_SOURCE_SUFFIXES:
        raise KnowledgeSourceError(f"只接受 Markdown / 纯文本:{name}")
    if not path.is_file():
        raise KnowledgeSourceError(f"文章文件不存在:{name}")
    if path.stat().st_size > MAX_SOURCE_FILE_BYTES:
        raise KnowledgeSourceError(f"文章文件过大(上限 {MAX_SOURCE_FILE_BYTES} 字节):{name}")
    return path.read_text(encoding="utf-8")


def load_source(source) -> list[dict]:
    """读取知识来源的 manifest 与全部正文,返回文章规格列表。

    参数说明:
        source: 审核过的帮助文档目录(内含 ``manifest.json``)或其路径。

    返回参数:
        ``[{"slug", "title", "aliases", "language", "audience", "chunks"}, ...]``。

    使用示例:
        ``specs = load_source("chatapp/bot/data/knowledge/corpus")``

    备注信息:
        manifest 的 ``articles`` 是唯一的文件白名单(spec §3.1:禁止整仓扫描与抓 URL);
        这里只做读取与切分,不写库 —— 写库在 ``import_source`` 的事务里。
    """
    base, manifest = _resolve_source(source)
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise KnowledgeSourceError(f"manifest.json 解析失败:{exc}") from exc
    entries = payload.get("articles") if isinstance(payload, dict) else None
    if not isinstance(entries, list) or not entries:
        raise KnowledgeSourceError("manifest.json 缺少非空的 articles 列表")
    specs: list[dict] = []
    seen_slugs: set[str] = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise KnowledgeSourceError("manifest 条目必须是对象")
        slug = str(entry.get("slug") or "").strip()
        title = str(entry.get("title") or "").strip()
        if not _SLUG_RE.match(slug):
            raise KnowledgeSourceError(f"slug 不合法:{slug!r}")
        if not title:
            raise KnowledgeSourceError(f"文章 {slug} 缺少 title")
        if slug in seen_slugs:
            raise KnowledgeSourceError(f"slug 重复:{slug}")
        seen_slugs.add(slug)
        body = _read_article_body(base, entry)
        chunks = chunk_markdown(body, title=title)
        if not chunks:
            raise KnowledgeSourceError(f"文章 {slug} 没有可切分的正文")
        aliases = entry.get("aliases") or []
        if not isinstance(aliases, list):
            raise KnowledgeSourceError(f"文章 {slug} 的 aliases 必须是列表")
        specs.append({
            "slug": slug,
            "title": title,
            "aliases": [str(item).strip() for item in aliases if str(item).strip()],
            "language": str(entry.get("language") or DEFAULT_LANGUAGE),
            "audience": str(entry.get("audience") or DEFAULT_AUDIENCE),
            "chunks": chunks,
        })
    return specs


def _chunks_for_version(article: KnowledgeArticle, version: int) -> list[KnowledgeChunk]:
    """取某篇文章某个版本的片段(按 seq 排序)。

    参数说明:
        article: ``KnowledgeArticle`` 实例。
        version: 版本号。

    返回参数:
        片段查询结果列表。

    使用示例:
        ``rows = _chunks_for_version(article, article.published_version)``

    备注信息:
        查询按 ``(article, version)`` 走联合索引,老版本片段保留以便回切。
    """
    return list(KnowledgeChunk.objects.filter(article=article, version=int(version))
                .order_by("seq"))


def _chunks_digest(rows: list[KnowledgeChunk]) -> str:
    """把一组片段的摘要拼成版本摘要(用于识别重复导入)。

    参数说明:
        rows: 片段列表。

    返回参数:
        64 位十六进制摘要;空列表返回空串。

    使用示例:
        ``digest = _chunks_digest(_chunks_for_version(article, version))``

    备注信息:
        按 ``seq`` 顺序拼,同一批内容重复导入得到同一摘要 → 不新建版本。
    """
    joined = "\n".join(row.content_digest for row in sorted(rows, key=lambda item: item.seq))
    return digest_text(joined) if joined else ""


def import_source(source) -> dict[str, int]:
    """把审核过的帮助文档写成**候选版本**(不切换生效版本)。

    参数说明:
        source: 审核过的帮助文档目录(内含 ``manifest.json``)。

    返回参数:
        ``{slug: 候选版本号}``;内容与最新版本完全一致时沿用最新版本号(不新建)。

    使用示例:
        ``versions = import_source("chatapp/bot/data/knowledge/corpus")``

    备注信息:
        导入只写候选版本,``published_version`` 一动不动 —— 发布必须另走
        ``publish_versions``(先跑固定问答集再原子切换,spec §3.1)。
    """
    specs = load_source(source)
    versions: dict[str, int] = {}
    with transaction.atomic():
        for spec in specs:
            article, _created = KnowledgeArticle.objects.select_for_update().get_or_create(
                slug=spec["slug"],
                defaults={"title": spec["title"], "aliases": spec["aliases"],
                          "language": spec["language"], "audience": spec["audience"]},
            )
            article.title = spec["title"]
            article.aliases = spec["aliases"]
            article.language = spec["language"]
            article.audience = spec["audience"]
            latest = int(article.latest_version or 0)
            new_digest = digest_text("\n".join(item["content_digest"] for item in spec["chunks"]))
            if latest:
                existing = _chunks_for_version(article, latest)
                if existing and _chunks_digest(existing) == new_digest:
                    article.save()
                    versions[spec["slug"]] = latest
                    continue
            version = latest + 1
            KnowledgeChunk.objects.filter(article=article, version=version).delete()
            KnowledgeChunk.objects.bulk_create([
                KnowledgeChunk(article=article, version=version, seq=index,
                               section_path=item["section_path"], content=item["content"],
                               content_digest=item["content_digest"])
                for index, item in enumerate(spec["chunks"], start=1)
            ])
            article.latest_version = version
            article.save()
            versions[spec["slug"]] = version
    return versions


def current_version_key() -> str:
    """当前发布版本集合的指纹(缓存键的版本部分)。

    返回参数:
        64 位十六进制指纹;没有任何已发布文章时返回空串。

    使用示例:
        ``key = current_version_key()``(见 ``bot/tasks.py`` 的发送前复查)

    备注信息:
        只取 ``(slug, published_version, language, audience)`` 这四列:
        任何一次发布 / 撤回 / 回切都会改变指纹,旧缓存键自然不可达。
    """
    rows = list(KnowledgeArticle.objects
                .filter(status=KnowledgeArticle.Status.PUBLISHED, published_version__gt=0)
                .order_by("slug")
                .values_list("slug", "published_version", "language", "audience"))
    if not rows:
        return ""
    payload = "|".join(f"{slug}:{version}:{language}:{audience}"
                       for slug, version, language, audience in rows)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def publication_chunks(version_map: dict[str, int] | None = None) -> list[dict]:
    """按版本表取片段(默认取当前发布版本)。

    参数说明:
        version_map: ``{slug: version}``;为空时取全部已发布文章当前生效版本。

    返回参数:
        ``[{"chunk_id", "article_id", "slug", "title", "aliases", "language",
        "audience", "version", "seq", "section_path", "content", "content_digest"}, ...]``。

    使用示例:
        ``chunks = publication_chunks()``(见 ``get_index``)

    备注信息:
        默认路径只认 ``status=published`` 且 ``version == published_version``;
        显式版本表只给发布前评测用(看候选版本),不会进生产检索路径。
    """
    if version_map is None:
        articles = list(KnowledgeArticle.objects
                        .filter(status=KnowledgeArticle.Status.PUBLISHED,
                                published_version__gt=0))
        version_map = {article.slug: article.published_version for article in articles}
    slugs = list(version_map)
    if not slugs:
        return []
    articles = list(KnowledgeArticle.objects.filter(slug__in=slugs))
    result: list[dict] = []
    for article in articles:
        version = int(version_map.get(article.slug) or 0)
        if version <= 0:
            continue
        rows = _chunks_for_version(article, version)
        for row in rows:
            result.append({
                "chunk_id": row.pk,
                "article_id": article.pk,
                "slug": article.slug,
                "title": article.title,
                "aliases": list(article.aliases or []),
                "language": article.language,
                "audience": article.audience,
                "version": row.version,
                "seq": row.seq,
                "section_path": row.section_path,
                "content": row.content,
                "content_digest": row.content_digest,
            })
    return result


def build_index(chunks: list[dict], fingerprint: str) -> dict:
    """为一组片段建中文二元词组倒排索引(三个字段各自一套 postings)。

    参数说明:
        chunks: ``publication_chunks`` 形状的字典列表。
        fingerprint: 版本指纹(随索引一起存起来,便于核对)。

    返回参数:
        可 JSON 序列化的索引字典(``chunks`` / ``postings`` / ``doc_lens`` /
        ``avg_lens`` / ``df_any`` / ``n`` / ``fingerprint``)。

    使用示例:
        ``index = build_index(chunks, key)``(见 ``get_index``)

    备注信息:
        标题 / 别名 / 正文分开建 postings(spec §3.2),打分时按
        ``FIELD_WEIGHTS`` 加权;``df_any`` 用来算查询覆盖率(无证据判定)。
    """
    postings: dict[str, dict[str, list]] = {name: defaultdict(list) for name in FIELDS}
    doc_lens: dict[str, list[int]] = {name: [] for name in FIELDS}
    df_any: Counter = Counter()
    totals: dict[str, int] = {name: 0 for name in FIELDS}

    def _field_text(chunk: dict, name: str) -> str:
        if name == "title":
            return str(chunk.get("title") or "")
        if name == "alias":
            return " ".join(str(item) for item in (chunk.get("aliases") or []))
        return f"{chunk.get('section_path') or ''} {chunk.get('content') or ''}"

    for index, chunk in enumerate(chunks):
        seen_tokens: set[str] = set()
        for name in FIELDS:
            tokens = tokenize(_field_text(chunk, name))
            doc_lens[name].append(len(tokens))
            totals[name] += len(tokens)
            counts = Counter(tokens)
            for token, freq in counts.items():
                postings[name][token].append([index, freq])
                seen_tokens.add(token)
        for token in seen_tokens:
            df_any[token] += 1

    count = len(chunks)
    return {
        "fingerprint": fingerprint,
        "n": count,
        "chunks": chunks,
        "postings": {name: {token: rows for token, rows in mapping.items()}
                     for name, mapping in postings.items()},
        "doc_lens": doc_lens,
        "avg_lens": {name: (totals[name] / count if count else 0.0) for name in FIELDS},
        "df_any": dict(df_any),
    }


def get_index(version_map: dict[str, int] | None = None) -> dict | None:
    """取当前发布版本(或显式版本表)的倒排索引,带版本化缓存。

    参数说明:
        version_map: ``{slug: version}``;为空时取当前发布版本并走缓存。

    返回参数:
        索引字典;没有可用片段时返回 ``None``。

    使用示例:
        ``index = get_index()``(见 ``retrieve``)

    备注信息:
        缓存键 = 前缀 + 版本指纹(``current_version_key``):发布 / 撤回 / 回切后
        指纹就变了,旧缓存**不可能**恢复已撤回的内容;``BOT_KNOWLEDGE_INDEX_TTL``
        只是兜底过期。显式版本表(发布前评测)不进缓存。
    """
    if version_map is None:
        fingerprint = current_version_key()
        if not fingerprint:
            return None
        key = f"{INDEX_CACHE_PREFIX}{fingerprint}"
        cached = cache.get(key)
        if isinstance(cached, dict) and cached.get("fingerprint") == fingerprint:
            return cached
        chunks = publication_chunks(None)
        if not chunks:
            return None
        index = build_index(chunks, fingerprint)
        ttl = int(getattr(settings, "BOT_KNOWLEDGE_INDEX_TTL", 600))
        try:
            cache.set(key, index, timeout=ttl)
        except Exception:  # noqa: BLE001  缓存抖动不能把检索打挂
            logger.warning("知识索引写缓存失败,fingerprint=%s", fingerprint)
        return index
    chunks = publication_chunks(version_map)
    if not chunks:
        return None
    payload = "|".join(f"{slug}:{version}" for slug, version in sorted(version_map.items()))
    return build_index(chunks, hashlib.sha256(payload.encode("utf-8")).hexdigest())


def _idf(n: int, df: int) -> float:
    """BM25 的 IDF(平滑版,df=0 时给足权重让「没出现的词」拖低覆盖度)。

    参数说明:
        n: 片段总数。
        df: 含该词的片段数。

    返回参数:
        IDF 值(float)。

    使用示例:
        ``weight = _idf(index["n"], df)``

    备注信息:
        ``df=0`` 时公式得到 ``log(1 + (n + 0.5) / 0.5)`` —— 查询里没命中的词
        会显著拉低覆盖率,无依据问题就是这么判出来的。
    """
    return math.log(1.0 + (n - df + 0.5) / (df + 0.5))


def search(index: dict, query: str, *, audience: str | None = None,
           language: str | None = None, top_k: int | None = None,
           deadline: float | None = None) -> list[dict]:
    """在索引里做 BM25 检索,返回过滤后的前 K 条候选。

    参数说明:
        index: ``build_index`` 产出的索引字典。
        query: 最小查询(``minimize_query`` 的结果)。
        audience: 受众过滤(空表示不过滤)。
        language: 语言过滤(空表示不过滤)。
        top_k: 取前几条;为空取 ``BOT_KNOWLEDGE_TOP_K``。
        deadline: ``time.monotonic()`` 口径的截止时刻(超过就停,保证检索有耗时上限)。

    返回参数:
        ``[{"chunk": 片段字典, "score": 分数, "coverage": 查询覆盖率}, ...]``,按分数降序。

    使用示例:
        ``hits = search(index, query)``(见 ``retrieve``)

    备注信息:
        先按语言 / 受众过滤候选,再用 BM25 排序(spec §3.3);标题 / 别名 / 正文
        分别打分后按 ``FIELD_WEIGHTS`` 相加,最后用查询覆盖率做「有没有依据」判定。
    """
    query_tokens = tokenize(query)
    if not query_tokens or not index or not index.get("n"):
        return []
    limit = int(top_k or getattr(settings, "BOT_KNOWLEDGE_TOP_K", 3))
    n = int(index["n"])
    unique_tokens = list(dict.fromkeys(query_tokens))
    df_any = index.get("df_any") or {}
    total_weight = sum(_idf(n, int(df_any.get(token, 0))) for token in unique_tokens) or 1.0
    scores: dict[int, float] = defaultdict(float)
    matched: dict[int, set[str]] = defaultdict(set)
    chunks = index["chunks"]

    for field_name in FIELDS:
        weight = FIELD_WEIGHTS[field_name] * 1.0
        postings = index["postings"].get(field_name) or {}
        doc_lens = index["doc_lens"].get(field_name) or []
        avg_len = float(index["avg_lens"].get(field_name) or 0) or 1.0
        for token in query_tokens:
            rows = postings.get(token) or []
            if not rows:
                continue
            df = len(rows)
            idf = math.log(1.0 + (n - df + 0.5) / (df + 0.5))
            for chunk_index, freq in rows:
                if deadline is not None and time.monotonic() > deadline:
                    break
                chunk = chunks[chunk_index]
                if language and chunk.get("language") != language:
                    continue
                if audience and chunk.get("audience") != audience:
                    continue
                dl = doc_lens[chunk_index] if chunk_index < len(doc_lens) else 0
                norm = freq * (BM25_K1 + 1.0) / (
                    freq + BM25_K1 * (1.0 - BM25_B + BM25_B * dl / avg_len))
                scores[chunk_index] += weight * idf * norm
                matched[chunk_index].add(token)
        if deadline is not None and time.monotonic() > deadline:
            break

    ranked = sorted(scores.items(), key=lambda pair: (-pair[1], pair[0]))[:max(1, limit)]
    hits: list[dict] = []
    for chunk_index, score in ranked:
        chunk = chunks[chunk_index]
        if language and chunk.get("language") != language:
            continue
        if audience and chunk.get("audience") != audience:
            continue
        tokens_hit = matched.get(chunk_index) or set()
        matched_weight = sum(_idf(n, int(df_any.get(token, 0))) for token in tokens_hit)
        hits.append({
            "chunk": chunk,
            "score": round(float(score), 6),
            "coverage": round(min(1.0, matched_weight / total_weight), 6),
        })
    return hits


def _citation_for(title: str, section_path: str) -> str:
    """拼一条引用后缀:``依据《标题》· 小节``。

    参数说明:
        title: 文章标题。
        section_path: 小节路径(可空)。

    返回参数:
        引用文本。

    使用示例:
        ``_citation_for("记忆设置", "关闭与清空")`` -> ``依据《记忆设置》· 关闭与清空``

    备注信息:
        来源标题只来自数据库里的审核内容,不来自模型输出(spec §3.3)。
    """
    title = str(title or "").strip()
    section = str(section_path or "").strip()
    if section:
        return f"依据《{title}》· {section}"
    return f"依据《{title}》"


def retrieve(text: str, *, audience: str | None = DEFAULT_AUDIENCE,
             language: str | None = None,
             version_map: dict[str, int] | None = None) -> Retrieval:
    """查一次帮助知识库:产品问题门 → 最小查询 → 过滤排序 → 证据阈值。

    参数说明:
        text: 用户这一轮的原话。
        audience: 受众过滤(默认 ``user``)。
        language: 语言过滤;为空时中文问题用 ``zh``、其他不限制。
        version_map: 显式版本表(发布前评测候选版本用);为空走当前发布版本。

    返回参数:
        ``Retrieval``:``chat`` / ``no_evidence`` / ``evidence`` 三态之一。

    使用示例:
        ``result = retrieve("关闭记忆后聊天记录还在吗")``
        (见 ``bot/orchestrator.py`` 的 ``generate``)

    备注信息:
        - 只在产品知识问题上触发检索:普通陪聊直接 ``chat``,一次 DB 都不查;
        - 检索全程本地(BM25 + 倒排索引),不调模型、不调嵌入;
        - 耗时上限 ``BOT_KNOWLEDGE_RETRIEVAL_MS``(默认 800ms),超时按无证据处理;
        - 证据不足 / 条款冲突返回 ``no_evidence``,由编排器回固定提示。
    """
    started = time.monotonic()
    if not is_product_question(text):
        return Retrieval(kind=KIND_CHAT, reason="not_product")
    query = minimize_query(text)
    if not query:
        return Retrieval(kind=KIND_NO_EVIDENCE, reason="empty",
                         elapsed_ms=int((time.monotonic() - started) * 1000))
    if len(query) < 3:
        # 问题不完整(只剩一两个字的主题词):不猜,回固定追问(spec §3.3)
        return Retrieval(kind=KIND_NO_EVIDENCE, reason="incomplete", query=query,
                         elapsed_ms=int((time.monotonic() - started) * 1000))
    if language is None and _CJK_RE.search(str(text or "")):
        language = DEFAULT_LANGUAGE
    deadline = started + float(getattr(settings, "BOT_KNOWLEDGE_RETRIEVAL_MS", 800)) / 1000.0
    index = get_index(version_map)
    if not index:
        return Retrieval(kind=KIND_NO_EVIDENCE, reason="no_index", query=query,
                         elapsed_ms=int((time.monotonic() - started) * 1000))
    if deadline is not None and time.monotonic() > deadline:
        return Retrieval(kind=KIND_NO_EVIDENCE, reason="timeout", query=query,
                         version_key=index.get("fingerprint", ""),
                         elapsed_ms=int((time.monotonic() - started) * 1000))
    hits = search(index, query, audience=audience, language=language, deadline=deadline)
    version_key = str(index.get("fingerprint") or "")
    if time.monotonic() > deadline:
        return Retrieval(kind=KIND_NO_EVIDENCE, reason="timeout", query=query,
                         version_key=version_key,
                         elapsed_ms=int((time.monotonic() - started) * 1000))
    min_score = float(getattr(settings, "BOT_KNOWLEDGE_MIN_SCORE", 10.0))
    min_coverage = float(getattr(settings, "BOT_KNOWLEDGE_MIN_COVERAGE", 0.20))
    strong = [hit for hit in hits
              if float(hit["score"]) >= min_score and float(hit["coverage"]) >= min_coverage]
    elapsed = int((time.monotonic() - started) * 1000)
    if not strong:
        return Retrieval(kind=KIND_NO_EVIDENCE, reason="irrelevant", query=query,
                         version_key=version_key, elapsed_ms=elapsed)
    # 条款冲突:最高分来自两篇不同文章且几乎打平 —— 不硬选,回固定追问
    if len(strong) >= 2:
        first, second = strong[0], strong[1]
        if (first["chunk"]["slug"] != second["chunk"]["slug"]
                and abs(float(first["score"]) - float(second["score"]))
                <= 0.05 * max(float(first["score"]), 1e-6)):
            return Retrieval(kind=KIND_NO_EVIDENCE, reason="conflict", query=query,
                             version_key=version_key, elapsed_ms=elapsed)
    cap = int(getattr(settings, "BOT_KNOWLEDGE_TOP_K", 3))
    # 最高分过线才认为「有证据」;其余候选按相对分数保留(Recall@3 需要 3 段,但太弱的不要)
    floor = max(1.0, float(strong[0]["score"]) * 0.2)
    selected = [hit for hit in hits if float(hit["score"]) >= floor][:max(1, cap)]
    chunks: list[EvidenceChunk] = []
    for number, hit in enumerate(selected, start=1):
        chunk = hit["chunk"]
        chunks.append(EvidenceChunk(
            short_id=str(number),
            chunk_id=int(chunk["chunk_id"]),
            article_id=int(chunk["article_id"]),
            slug=str(chunk["slug"]),
            title=str(chunk["title"]),
            version=int(chunk["version"]),
            seq=int(chunk["seq"]),
            section_path=str(chunk.get("section_path") or ""),
            content=str(chunk["content"]),
            content_digest=str(chunk.get("content_digest") or ""),
            score=float(hit["score"]),
            citation=_citation_for(chunk["title"], chunk.get("section_path") or ""),
        ))
    return Retrieval(kind=KIND_EVIDENCE, query=query, version_key=version_key,
                     chunks=chunks, elapsed_ms=elapsed)


def valid_sources(retrieval: Retrieval, source_ids) -> list[EvidenceChunk]:
    """校验模型返回的 ``source_ids`` 是否都属于本轮有效片段。

    参数说明:
        retrieval: 本轮检索结果(``kind=evidence``)。
        source_ids: 模型返回的编号列表(可能是字符串 / 整数 / 脏数据)。

    返回参数:
        ``EvidenceChunk`` 列表(按输入顺序、去重);没有合法编号时为空列表。

    使用示例:
        ``valid = valid_sources(retrieval, payload.get("source_ids"))``

    备注信息:
        编号只是本轮临时编号:只认 ``retrieval.chunks`` 里的 ``short_id``,
        越界 / 伪造 / 重复都过滤掉;调用方看到空列表就回固定提示。
    """
    if retrieval is None or retrieval.kind != KIND_EVIDENCE:
        return []
    by_id = {item.short_id: item for item in retrieval.chunks}
    result: list[EvidenceChunk] = []
    seen: set[str] = set()
    if isinstance(source_ids, (str, int)):
        source_ids = [source_ids]
    if not isinstance(source_ids, (list, tuple)):
        return []
    for raw in source_ids:
        key = str(raw).strip()
        if key not in by_id or key in seen:
            continue
        seen.add(key)
        result.append(by_id[key])
    return result


def evidence_still_valid(retrieval: Retrieval) -> bool:
    """复查本轮的片段是否仍是各自的当前发布版本(发送前用)。

    参数说明:
        retrieval: 本轮检索结果。

    返回参数:
        True 表示每个引用片段仍属于 ``status=published`` 且版本等于
        ``published_version`` 的文章;有任何一条失效返回 False。

    使用示例:
        ``if not evidence_still_valid(retrieval): 回固定提示``

    备注信息:
        撤回 / 换版本后旧片段立即失去引用资格(spec §3.1):这里按主键回去看当前状态,
        不依赖本轮开始时那份缓存。
    """
    if retrieval is None or retrieval.kind != KIND_EVIDENCE:
        return False
    chunk_ids = [item.chunk_id for item in retrieval.chunks]
    if not chunk_ids:
        return False
    rows = {row.pk: row for row in KnowledgeChunk.objects.filter(pk__in=chunk_ids)}
    articles = {row.pk: row for row in KnowledgeArticle.objects.filter(
        pk__in={item.article_id for item in retrieval.chunks})}
    for item in retrieval.chunks:
        row = rows.get(item.chunk_id)
        article = articles.get(item.article_id)
        if row is None or article is None:
            return False
        if article.status != KnowledgeArticle.Status.PUBLISHED:
            return False
        if int(article.published_version or 0) != int(row.version):
            return False
        if item.version != int(row.version) or item.content_digest != row.content_digest:
            return False
    return True


def attach_citations(bubbles: list[str], chunks: list[EvidenceChunk]) -> list[str]:
    """把校验过的引用拼成「依据《…》· …」气泡,附在回复末尾。

    参数说明:
        bubbles: 模型给出的气泡(已清洗)。
        chunks: ``valid_sources`` 校验过的片段。

    返回参数:
        新的气泡列表(原列表不被修改)。

    使用示例:
        ``bubbles = attach_citations(bubbles, valid)``

    备注信息:
        同一篇文章同一小节只写一次;模型给了 3 条气泡时把引用拼到末条,
        否则单独补一条 —— 始终不超过原有 1–3 条的口径。
    """
    result = [str(item) for item in (bubbles or []) if str(item).strip()]
    lines: list[str] = []
    for item in chunks or []:
        if item.citation and item.citation not in lines:
            lines.append(item.citation)
    if not lines:
        return result
    citation = "；".join(lines)
    if not result:
        return [citation]
    if len(result) >= 3:
        result[-1] = f"{result[-1]}\n{citation}"
        return result
    return [*result, citation]


def fallback_reply(reason: str = "") -> str:
    """取无依据 / 冲突 / 缺引用的固定提示气泡。

    参数说明:
        reason: ``no_evidence`` 的原因(``conflict`` 走冲突话术,其余走未查到)。

    返回参数:
        一条固定提示文本。

    使用示例:
        ``bubbles = [fallback_reply("conflict")]``

    备注信息:
        固定提示不引用任何文章、不含网址、不猜用户设置(spec §3.3)。
    """
    if reason == "conflict":
        return FALLBACK_CONFLICT
    if reason in ("no_citation", "url"):
        return FALLBACK_NO_CITATION
    if reason == "stale":
        return FALLBACK_STALE
    return FALLBACK_NO_EVIDENCE


def publish_versions(version_map: dict[str, int]) -> list[str]:
    """把一组候选版本原子切换为生效版本(发布 / 回切共用)。

    参数说明:
        version_map: ``{slug: version}``;每个版本必须已有片段。

    返回参数:
        已切换的文章 slug 列表。

    使用示例:
        ``publish_versions({"memory-settings": 2})``(见 ``bot_knowledge`` 命令)

    备注信息:
        整个切换包在一个事务里:要么全部生效,要么都不生效;切完把旧版本指纹对应的
        缓存键交给异步任务删除(即使删失败,旧键也因指纹变化不可达)。
    """
    if not version_map:
        return []
    old_key = current_version_key()
    now = timezone.now()
    with transaction.atomic():
        articles = {article.slug: article for article in
                    KnowledgeArticle.objects.select_for_update().filter(
                        slug__in=list(version_map))}
        missing = [slug for slug in version_map if slug not in articles]
        if missing:
            raise KnowledgeNotFound(f"文章不存在:{','.join(sorted(missing))}")
        for slug, version in version_map.items():
            article = articles[slug]
            rows = _chunks_for_version(article, int(version))
            if not rows:
                raise KnowledgeNotFound(f"文章 {slug} 没有版本 {version} 的片段")
            article.published_version = int(version)
            article.status = KnowledgeArticle.Status.PUBLISHED
            article.published_at = now
            article.withdrawn_at = None
            article.content_digest = _chunks_digest(rows)
            article.save(update_fields=[
                "published_version", "status", "published_at", "withdrawn_at",
                "content_digest", "updated_at"])
    schedule_index_purge(old_key)
    return list(version_map)


def withdraw_article(slug: str) -> None:
    """撤回一篇文章:立即失去引用资格,并异步清旧索引。

    参数说明:
        slug: 文章代号。

    返回参数:
        无返回值;文章不存在时抛 ``KnowledgeNotFound``。

    使用示例:
        ``withdraw_article("memory-settings")``

    备注信息:
        只改 ``status=withdrawn``(不删片段):检索入口先看状态,所以撤回**立刻**生效;
        旧版本片段保留,需要时还能回切。
    """
    old_key = current_version_key()
    with transaction.atomic():
        article = KnowledgeArticle.objects.select_for_update().filter(slug=slug).first()
        if article is None:
            raise KnowledgeNotFound(f"文章不存在:{slug}")
        if article.status != KnowledgeArticle.Status.WITHDRAWN:
            article.status = KnowledgeArticle.Status.WITHDRAWN
            article.withdrawn_at = timezone.now()
            article.save(update_fields=["status", "withdrawn_at", "updated_at"])
    schedule_index_purge(old_key)


def schedule_index_purge(version_key: str) -> None:
    """把「删掉某个旧版本索引缓存键」排进 Celery(失败只告警)。

    参数说明:
        version_key: 旧发布版本指纹(空串表示没有可删的)。

    返回参数:
        无返回值。

    使用示例:
        ``schedule_index_purge(old_key)``(见 ``publish_versions`` / ``withdraw_article``)

    备注信息:
        即使任务失败也不影响正确性:缓存键含版本,旧键本来就不可达;
        这里只是别让旧索引白占 Redis。
    """
    if not version_key:
        return
    try:
        from . import tasks

        tasks.purge_knowledge_index.delay(version_key)
    except Exception:  # noqa: BLE001  broker 抖动不影响发布 / 撤回
        logger.warning("知识索引清理任务入队失败,fingerprint=%s", version_key, exc_info=True)


def list_articles() -> list[dict]:
    """列出全部知识文章的状态与版本(给管理命令打印)。

    返回参数:
        ``[{"slug", "title", "status", "published_version", "latest_version"}, ...]``。

    使用示例:
        ``for row in list_articles(): print(row)``

    备注信息:
        只读摘要,不含正文。
    """
    return list(KnowledgeArticle.objects.order_by("slug").values(
        "slug", "title", "status", "published_version", "latest_version"))
