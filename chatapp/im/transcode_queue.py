"""语音转码的临时暂存区:异步转码前把原始音频落到私有存储根的 ``tmp/voice/`` 下。

抢不到转码槽的上传不再回 503,而是把原始文件先暂存、再入队交给 Celery worker
(第五轮审计 M-3)。本模块只做「暂存、读回、删除」三件事与失败原因的分装,转码本身
仍走 ``im.voice.normalize``。

设计要点:
    1. **临时路径写在行的 ``file`` 列上**:``pending`` 行没有正式文件,``file`` 存的是
       暂存区的**相对**路径(``tmp/voice/<uuid>.<ext>``);任务参数因此依旧只有行 id,
       任务体内从行上读路径(与 ``im/tasks.py`` 的既有纪律一致:不传文件内容、不传对象);
    2. **暂存落在私有存储根**:2026-12-10 审查 S5 起,暂存区从 ``MEDIA_ROOT/tmp/voice/``
       搬到 ``settings.MEDIA_PRIVATE_ROOT``(默认与 ``MEDIA_ROOT`` 平级),由下面
       :func:`private_storage` 返回的独立 ``FileSystemStorage`` 承载 —— 生产 nginx 对
       ``/media/`` 除 ``chat/`` ``voices/`` 外走通用静态映射,留在 ``MEDIA_ROOT`` 下就等于
       「知道路径就能读到未发表语音」。文件名仍带 uuid(唯一防枚举手段);
    3. **临时区不计入配额**:配额按库里的 ``bytes`` 求和,``pending`` 行 ``bytes=0``,
       正式落盘前才查配额(超限写 ``transcode_error=41301``);
    4. **谁写谁删**:成功与失败都由任务删掉临时文件;进程崩在中间留下的残骸由
       ``manage.py voice_transcode_cleanup`` 按 24 小时兜底清理。

注意事项:
    暂存的字节一律经存储 API 读写,不拼 ``MEDIA_ROOT`` 绝对路径 —— 以后换存储后端时
    这里不用跟着改。删文件失败只记 warning,不抛异常:临时文件残留是兜底命令的活,
    不能因此把「转码其实成功了」的请求变成失败。

关联文档:
    - 设计契约:docs/superpowers/archive/specs/2026-12-11-s5-s6-voice-pipeline-design.md §2
    - 接口契约:docs/api/im.md(6.4 / 6.5)、docs/api/users.md(2.11 / 2.12)
    - 运维命令:docs/standards/dev-commands.md §2(``voice_transcode_cleanup`` /
      ``voice_staging_migrate``)

文件信息:
    文件名称          im/transcode_queue.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-11-16        shiliu153          新建:语音异步转码的临时暂存区(第五轮审计 M-3)
    2026-12-11        shiliu153          暂存区迁到私有存储根 MEDIA_PRIVATE_ROOT(审查 S5)
"""

import logging
import uuid
from pathlib import Path

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.files.storage import FileSystemStorage

from config import error_codes

from . import voice
from .models import TranscodeStatus

logger = logging.getLogger(__name__)

# 暂存区在私有存储里的前缀(相对 ``MEDIA_PRIVATE_ROOT``)。行上的 ``file`` 列与它同口径,
# 清理命令、迁移命令与兜底扫描都按它定位。
TMP_PREFIX = "tmp/voice"
# 兜底清理的默认阈值(小时):比「一次转码 15 秒」大三个数量级,不会误删正在跑的临时文件。
STALE_HOURS = 24

# 失败原因里出现业务码时,给客户端配一句可以直接展示的文案。
_CODE_MESSAGES = {
    str(error_codes.STORAGE_QUOTA_EXCEEDED): "存储空间已满,请先清理旧内容",
    str(error_codes.CHAT_VOICE_UNAVAILABLE): "转码服务暂不可用,请稍后重试",
}


def private_storage() -> FileSystemStorage:
    """返回暂存区的私有存储(指向 ``settings.MEDIA_PRIVATE_ROOT`` 的独立实例)。

    返回参数:
        一个 ``FileSystemStorage``;``location`` 取当前生效的 ``MEDIA_PRIVATE_ROOT``。

    使用示例:
        ``storage = transcode_queue.private_storage()``(见本模块 ``stage`` / ``read`` /
        ``discard`` 与 ``voice_transcode_cleanup``)

    备注信息:
        每次调用现造一个实例而不是模块级常量:Django 测试用 ``override_settings`` 改
        ``MEDIA_PRIVATE_ROOT`` 后必须立刻生效,缓存实例会写进真实目录。``FileSystemStorage``
        只是薄封装(不持有句柄),构造开销可以忽略。
        它**不是** ``default_storage``:后者指向 ``MEDIA_ROOT``,而生产 nginx 会把
        ``/media/`` 整棵树按静态文件直出 —— 暂存放那里就又能被知道路径的人读到(审查 S5)。
    """
    return FileSystemStorage(location=str(settings.MEDIA_PRIVATE_ROOT))


def legacy_path(name: str) -> Path:
    """给出一个暂存文件在**旧位置**(``MEDIA_ROOT/tmp/voice``)的绝对路径。

    参数说明:
        name: 行上 ``file`` 列的相对路径;只有 ``tmp/voice/`` 下的路径才会有旧位置。

    返回参数:
        ``MEDIA_ROOT / name`` 的 ``Path``;``name`` 不是暂存路径时抛 ``ValueError``。

    使用示例:
        ``legacy_path("tmp/voice/a.webm")``(见本模块 ``read`` 与 ``voice_staging_migrate``)

    备注信息:
        只给 S5 迁移期用:旧版本把暂存文件写在 ``MEDIA_ROOT`` 下,``voice_staging_migrate``
        把它们搬走、``read`` 在私有存储里找不到时用它兜一次。抛 ``ValueError`` 是为了挡住
        ``MEDIA_ROOT`` 之外的相对路径(``../``):这里的入参是库里的值,不是客户端输入。
    """
    if not is_staged(name):
        raise ValueError(f"不是暂存路径: {name!r}")
    return Path(settings.MEDIA_ROOT) / name


def staged_name(content_type: str) -> str:
    """拼一个新临时文件的存储相对路径(``tmp/voice/<uuid>.<ext>``)。

    参数说明:
        content_type: 上传声明的 MIME(可带 ``;codecs=...`` 参数)。

    返回参数:
        形如 ``tmp/voice/3f2a....webm`` 的相对路径;MIME 不在白名单内时抛
        ``voice.VoiceError``(与同步路径同一套文案)。

    使用示例:
        ``name = transcode_queue.staged_name(upload.content_type)``(见 ``im/views.py`` 的
        ``upload_voice``)

    备注信息:
        扩展名由 ``voice.ALLOWED_CONTENT_TYPES`` 决定,不取上传文件名 —— 客户端给的名字
        不可信,worker 还要靠扩展名反推 MIME。
    """
    suffix = voice.ALLOWED_CONTENT_TYPES.get(voice.base_content_type(content_type))
    if suffix is None:
        raise voice.VoiceError("只支持 M4A/AAC/WebM/OGG 音频")
    return f"{TMP_PREFIX}/{uuid.uuid4().hex}{suffix}"


def stage(raw: bytes, name: str) -> str:
    """把原始字节写进临时区。

    参数说明:
        raw: 上传文件的原始字节。
        name: ``staged_name()`` 给出的存储相对路径。

    返回参数:
        实际写入的存储相对路径;存储层返回的路径与入参不一致时以返回值(库里的 ``file``
        列)为准,避免两者漂移。

    使用示例:
        ``name = transcode_queue.stage(upload.read(), name)``(见 ``im/views.py`` 的
        ``upload_voice``)

    备注信息:
        写进私有存储根(``MEDIA_PRIVATE_ROOT``),不落 ``MEDIA_ROOT``(审查 S5)。
        写失败(磁盘满等)直接抛 ``OSError``,由调用方回 500 —— 这种失败重试也没用,
        不能让客户端拿到一个「等着转码」但文件根本不存在的 202。
    """
    return private_storage().save(name, ContentFile(raw))


def read(name: str) -> bytes:
    """读回暂存的原始字节。

    参数说明:
        name: 行上 ``file`` 列的存储相对路径。

    返回参数:
        文件字节。

    使用示例:
        ``raw = transcode_queue.read(row.file.name)``(见 ``im/tasks.py`` 的
        ``transcode_chat_voice``)

    备注信息:
        文件不存在时抛存储层的 ``FileNotFoundError``(``OSError`` 子类),由任务转成
        ``failed`` —— 这通常意味着兜底清理已经收走过期行,重试没有意义。

        **迁移期兼容分支(有意保留)**:私有存储里没有时会去旧位置
        (``MEDIA_ROOT/tmp/voice``,S5 之前的写法)捞一次,顺手补写进私有存储并删掉旧文件,
        这样升级瞬间还在队列里的旧任务不会因为「文件换了树」而失败。等生产跑过
        ``python manage.py voice_staging_migrate`` 且确认无遗留后,这一段可以整块删掉
        (删掉后旧位置的遗留会以「临时文件已丢失」失败,所以要先迁移再删)。
    """
    storage = private_storage()
    if not storage.exists(name):
        raw = _read_from_legacy(name)
        if raw is not None:
            _rehome_legacy(name, raw)
            return raw
    with storage.open(name, "rb") as handle:
        return handle.read()


def _read_from_legacy(name: str) -> bytes | None:
    """从旧位置读一次暂存文件(迁移期兼容)。

    参数说明:
        name: 行上 ``file`` 列的相对路径。

    返回参数:
        文件字节;``name`` 不是暂存路径、或旧位置没有这个文件时返回 ``None``。

    使用示例:
        ``raw = _read_from_legacy(name)``(见本模块 ``read``)

    备注信息:
        只读不删:搬运动作留给 ``_rehome_legacy``,调用方接住字节后才算「捞成功」。
    """
    try:
        return legacy_path(name).read_bytes()
    except (OSError, ValueError):
        return None


def _rehome_legacy(name: str, raw: bytes) -> None:
    """把旧位置捞到的暂存文件补写进私有存储,再删掉旧文件(幂等)。

    参数说明:
        name: 行上 ``file`` 列的相对路径。
        raw: ``_read_from_legacy`` 读到的字节。

    返回参数:
        无返回值。

    使用示例:
        ``_rehome_legacy(name, raw)``(见本模块 ``read``)

    备注信息:
        补写失败只记 warning、不抛异常 —— 本次读取已经拿到字节,转码不必因此失败,
        旧文件留在原地下次还会被捞。删除旧文件同样容忍 ``OSError``(可能已被别人删)。
    """
    try:
        private_storage().save(name, ContentFile(raw))
        legacy_path(name).unlink()
        logger.info("voice_tmp_legacy_rehomed", extra={"voice_name": name})
    except (OSError, ValueError):
        logger.warning("voice_tmp_legacy_rehome_failed", extra={"voice_name": name})


def discard(name: str) -> None:
    """删除一个临时文件(幂等)。

    参数说明:
        name: 存储相对路径;空串直接返回。

    返回参数:
        无返回值。

    使用示例:
        ``transcode_queue.discard(staged)``(见 ``im/tasks.py`` 的两个转码任务)

    备注信息:
        删私有存储里的文件;迁移期若旧位置还有同名遗留(``voice_staging_migrate`` 没跑过)
        也一并删掉。删失败只记 ``voice_tmp_delete_failed`` warning,不抛异常:残留由兜底
        命令处理。
    """
    if not name:
        return
    try:
        private_storage().delete(name)
        try:
            legacy = legacy_path(name)
        except ValueError:
            legacy = None
        if legacy is not None and legacy.is_file():
            legacy.unlink()
    except Exception:  # noqa: BLE001  临时文件删不掉不该让转码结果变成失败
        logger.warning("voice_tmp_delete_failed", extra={"voice_name": name})


def is_staged(name: str) -> bool:
    """判断一个 ``file`` 路径是不是临时区的(而不是正式媒体路径)。

    参数说明:
        name: 存储相对路径。

    返回参数:
        在 ``tmp/voice/`` 下返回 ``True``;空串或其他路径返回 ``False``。

    使用示例:
        ``if transcode_queue.is_staged(old_name): ...``(见 ``users/views.py`` 的
        ``my_voice``)

    备注信息:
        覆盖式上传要用它区分「旧的是正式文件(要删)」与「旧的是没跑完的临时文件
        (交给任务自己删)」。
    """
    return bool(name) and name.startswith(f"{TMP_PREFIX}/")


def error_payload(error: str) -> dict:
    """把 ``transcode_error`` 拆成轮询接口的 ``{code, message}``。

    参数说明:
        error: 行上的 ``transcode_error``:纯数字是业务码,其余是短文案。

    返回参数:
        ``{"code": 业务码字符串或 None, "message": 可直接展示的中文或 None}``;
        ``error`` 为空时两者都是 ``None``。

    使用示例:
        ``payload.update(transcode_queue.error_payload(row.transcode_error))``
        (见本模块 ``status_payload``)

    备注信息:
        业务码只允许纯数字(与 ``config/error_codes.py`` 同口径);没有已知业务码时
        ``code`` 为 ``None``,文案原样透出 —— 客户端按 ``status=failed`` 展示重试入口即可。
    """
    if not error:
        return {"code": None, "message": None}
    if error.isdigit():
        return {"code": error, "message": _CODE_MESSAGES.get(error, "语音转码失败,请重新录制")}
    return {"code": None, "message": error}


def status_payload(row, url: str | None) -> dict:
    """拼轮询接口的响应体(两个轮询接口同形状)。

    参数说明:
        row: ``im.ChatVoice`` 或 ``users.ProfileVoice`` 行 —— 两者字段同口径
            (``transcode_status`` / ``transcode_error`` / ``duration_ms`` / ``bytes``)。
        url: ``ready`` 时该行的对外地址;``pending`` / ``failed`` 传 ``None``。

    返回参数:
        ``{id, status, url, duration_ms, size, code, message}``;非 ``ready`` 时
        ``url`` / ``duration_ms`` / ``size`` 一律为 ``None``,失败原因落在
        ``code`` / ``message`` 上。

    使用示例:
        ``return Response(transcode_queue.status_payload(row, url))``
        (见 ``im/views.py`` 的 ``voice_status``)

    备注信息:
        三态的语义只在这里落地一次,聊天语音与资料语音因此不会各自解释一套。
        ``size`` 取库里的 ``bytes``(转码后字节数),不额外读磁盘。
    """
    ready = row.transcode_status == TranscodeStatus.READY
    payload = {
        "id": row.pk,
        "status": row.transcode_status,
        "url": url if ready else None,
        "duration_ms": row.duration_ms if ready else None,
        "size": row.bytes if ready else None,
    }
    payload.update(error_payload(row.transcode_error if not ready else ""))
    return payload

