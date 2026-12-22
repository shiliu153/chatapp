"""模型密钥的加解密(Fernet)与掩码展示。

密钥的**明文只存在于两处**:``BOT_SECRET_KEY``(环境变量)与调用方手里的那一瞬间。
库里只存 ``BotModelConfig.chat_api_key_cipher`` 的密文,后台与日志永远不出现明文 ——
连掩码都不用明文前缀,而是用「明文摘要的短指纹」,让运营能分辨「换没换过 key」,
但一个字符也拿不到。

设计要点:
    1. **密钥材料从环境变量派生**:``BOT_SECRET_KEY`` 是任意长度的随机串,经 SHA-256
       取出 32 字节再 base64url 编码,正好是 Fernet 要求的形态 —— 不需要用户去生成
       一个合法的 Fernet key;
    2. **缺密钥就拒绝写入**,不静默存明文:``BOT_SECRET_KEY`` 为空时 ``encrypt_secret``
       抛 ``BotSecretKeyMissing``,调用方(``bot_set_model`` / 运维页)据此报错;
    3. **解不开不猜**:换了 ``BOT_SECRET_KEY`` 之后旧密文解不开是正常现象,
       ``mask_secret`` 会明说「密文不可解密」而不是显示一串乱码。

注意事项:
    ``BOT_SECRET_KEY`` 一旦更换,库里所有密文作废,必须重新跑 ``bot_set_model``。
    轮换密钥是独立动作,不在本模块里做。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§8.7 模型配置)

文件信息:
    文件名称          bot/crypto.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:模型密钥加解密
"""

import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings

logger = logging.getLogger(__name__)


class BotSecretError(Exception):
    """密钥相关错误的基类。"""


class BotSecretKeyMissing(BotSecretError):
    """``BOT_SECRET_KEY`` 未配置,无法加解密。"""


class BotSecretUndecryptable(BotSecretError):
    """密文无法解开(换了密钥或密文被改)。"""


def has_secret_key() -> bool:
    """判断 ``BOT_SECRET_KEY`` 是否已配置。

    返回参数:
        True 表示可以加解密;False 表示只能用库里的既有密文做展示。

    使用示例:
        ``if not has_secret_key(): raise CommandError(...)``(见 ``bot_set_model``)

    备注信息:
        只判「非空」,不判强度 —— 强度靠部署纪律(32+ 随机字符)与文档约束。
    """
    return bool(str(getattr(settings, "BOT_SECRET_KEY", "") or "").strip())


def _fernet() -> Fernet:
    """按 ``BOT_SECRET_KEY`` 派生 Fernet 实例。

    返回参数:
        可用于加解密的 Fernet 实例。

    使用示例:
        ``_fernet().encrypt(b"sk-...")``(本模块内部使用)

    备注信息:
        密钥缺失时抛 ``BotSecretKeyMissing``;派生方式是 SHA-256 后 base64url,
        因此任意长度的随机串都能用,不需要用户自己造一个合法 Fernet key。
    """
    secret = str(getattr(settings, "BOT_SECRET_KEY", "") or "").strip()
    if not secret:
        raise BotSecretKeyMissing("BOT_SECRET_KEY 未配置,无法加解密模型密钥")
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_secret(plain: str) -> str:
    """把明文密钥加密成可入库的字符串。

    参数说明:
        plain: 明文密钥(如 ``sk-...``)。

    返回参数:
        Fernet 密文(ASCII 字符串),可直接存 ``TextField``。

    使用示例:
        ``cipher = encrypt_secret("sk-xxxx")``(见 ``bot_set_model``)

    备注信息:
        空明文返回空串(表示「没配 key」),不产生一个解出空串的密文。
        缺 ``BOT_SECRET_KEY`` 时抛 ``BotSecretKeyMissing``。
    """
    if not str(plain or "").strip():
        return ""
    return _fernet().encrypt(str(plain).strip().encode("utf-8")).decode("ascii")


def decrypt_secret(cipher: str) -> str:
    """把库里的密文解成明文密钥。

    参数说明:
        cipher: ``BotModelConfig`` 里的密文字段值。

    返回参数:
        明文密钥;密文为空时返回空串。

    使用示例:
        ``token = decrypt_secret(config.chat_api_key_cipher)``(见 ``bot/agent/models.py``)

    备注信息:
        缺 ``BOT_SECRET_KEY`` 抛 ``BotSecretKeyMissing``;密文损坏或换过密钥抛
        ``BotSecretUndecryptable``。调用方**不要**把异常信息写进对外响应。
    """
    if not str(cipher or "").strip():
        return ""
    try:
        return _fernet().decrypt(cipher.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise BotSecretUndecryptable("密文无法解密(可能换过 BOT_SECRET_KEY)") from exc


def mask_secret(cipher: str) -> str:
    """给运营看的「配没配 key」摘要,不泄漏任何明文字符。

    参数说明:
        cipher: 密文字段值。

    返回参数:
        ``未配置`` / ``已配置 · 指纹 ab12cd34`` / ``密文不可解密(检查 BOT_SECRET_KEY)``。

    使用示例:
        ``mask_secret(config.chat_api_key_cipher)``(见 ``bot/ops_views.py``)

    备注信息:
        指纹是明文 SHA-256 的前 8 位:换过 key 会变,便于运营对照供应商后台;
        但不可逆,也不能用来还原密钥。缺 ``BOT_SECRET_KEY`` 时退化成 ``已配置(密文)``。
    """
    if not str(cipher or "").strip():
        return "未配置"
    if not has_secret_key():
        return "已配置(密文)"
    try:
        plain = decrypt_secret(cipher)
    except BotSecretError:
        return "密文不可解密(检查 BOT_SECRET_KEY)"
    fingerprint = hashlib.sha256(plain.encode("utf-8")).hexdigest()[:8]
    return f"已配置 · 指纹 {fingerprint}"
