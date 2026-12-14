"""准入凭证的生成、限流与校验(验证码 / 每账号 PIN 两种形态)。

凭证本身:验证码存 Redis(见 ``sms_codes``),PIN 存名单行的哈希
(见 ``pins``);真实短信发送由调用方入队 Celery 任务完成,响应路径不做任何
第三方网络调用。

封闭测试期(B-1 / K-1 / B-1c)多一道白名单闸门:**库内名单**
(``accounts.PhoneAllowlist``)内的号码才能收发验证码;``.env`` 的
``SMS_PHONE_WHITELIST`` 退化为「兜底种子」。名单与种子**都空**时按
``settings.SMS_ALLOWLIST_STRICT`` 决定放行还是拒绝:开发/测试放行(否则本地和
CI 全被拦),生产拒绝(漏配名单不能让闸门静默全开,R4 M-1)。判定逻辑只在本模块
实现一次,别处不要另写。

凭证形态(报告 S1,2026-12-12 起):该号码有 ``pin_hash`` ⇒ 校验的是**
每账号 6 位 PIN**;没有 ⇒ 仍走固定码 ``123456``,但只在**迁移窗口**内有效,窗口
自动关闭(判定见 ``pins.fixed_code_window_open``)。形态判定与校验入口都只在本模块
的 :func:`check_code` / :func:`challenge_mode` 两处,视图不另写一份。

关联文档:
    - 接口契约:docs/api/auth.md
    - 运维入口:docs/ops/runbook.md「准入名单的日常运维」

文件信息:
    文件名称          accounts/services.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-11-14        shiliu153          补齐文件头与函数注释
"""

import logging
import secrets

from django.conf import settings
from django.core.cache import cache

from . import allowlist, pins, sms_codes
from .exceptions import (
    AdmissionPinNotIssued,
    PhoneNotAllowed,
    SmsCodeExpired,
    SmsCodeWrong,
    SmsLocked,
    SmsSendTooFrequent,
)
from .validators import mask_phone

logger = logging.getLogger(__name__)


def _sent_key(phone):
    """拼出该手机号最近一次发送的限流键。

    参数说明:
        phone: 客户端提交的手机号。

    返回参数:
        形如 ``sms:send:13900009000`` 的缓存键。

    使用示例:
        ``_sent_key("13900009000")``

    备注信息:
        键按号码而不是按 IP:同一号码换设备发码也要受重发间隔约束。
    """
    return f"sms:send:{phone}"


def _strict() -> bool:
    """判断「库与种子都空」时是拒绝还是放行。

    ``settings.SMS_ALLOWLIST_STRICT`` 为空(默认)时按环境自动:生产(``DEBUG`` 为假、
    且不是测试运行)走严格模式,其余放行。显式写 ``"0"`` 一律放行(封闭测试的逃生口),
    其它非空值(``"1"``、``"true"`` 等)一律严格 —— 判断口留在「显式关闭」这一侧。

    参数说明:
        无。

    返回参数:
        真表示严格模式:名单为空时拒绝所有号码。

    使用示例:
        ``_strict()``

    备注信息:
        判定口留在「显式关闭」这一侧:只有显式写 ``"0"`` 才放行,其余非空值一律严格。
    """
    raw = str(getattr(settings, "SMS_ALLOWLIST_STRICT", "") or "").strip()
    if raw == "":
        return not settings.DEBUG and not getattr(settings, "TESTING", False)
    return raw != "0"


def ensure_phone_allowed(phone: str) -> None:
    """白名单闸门:号码不在准入名单内则直接拒绝。

    判定顺序(逐条生效,命中即返回):
        1. **库内停用** → 拒(显式停用优先于 ``.env`` 种子,否则停不掉老号码);
        2. **库内启用** → 放行;
        3. **``.env`` 种子里有** → 放行(库里还没导入时的兜底);
        4. **库或种子非空** → 拒(说明名单机制已生效,只放名单内的人);
        5. **库与种子都空 + 严格模式**(见 :func:`_strict`)→ 拒(fail-closed:
           生产漏配名单时宁可谁都进不来,也不能任意号码用固定码登录);
        6. **库与种子都空 + 非严格** → 放行(只用于开发/测试)。

    校验放在发码与校验两个入口(而不是只放在校验),好处是:非白名单号码
    既拿不到验证码、也不会在 Redis 里留下限流占位,更不会触发短信任务。

    参数说明:
        phone: 客户端提交的手机号。

    返回参数:
        无返回值;放行时正常返回,拒绝时抛 ``PhoneNotAllowed``。

    使用示例:
        ``ensure_phone_allowed("13900009000")``

    备注信息:
        该号码不在准入名单内时抛 ``PhoneNotAllowed``(含「库内已停用」与严格模式下的
        空名单)。
    """
    active, disabled = allowlist.snapshot()
    if phone in disabled:
        logger.warning("[白名单] 拒绝已停用号码 phone=%s", mask_phone(phone))
        raise PhoneNotAllowed()
    if phone in active:
        return
    if phone in settings.SMS_PHONE_WHITELIST:
        return
    if active or disabled or settings.SMS_PHONE_WHITELIST:
        logger.warning("[白名单] 拒绝非受邀号码 phone=%s", mask_phone(phone))
        raise PhoneNotAllowed()
    if _strict():
        # 生产漏配名单 = 准入机制没生效。这里必须吵:error 级进日志/告警,
        # 并拒绝准入 —— 否则「按默认值部署」就是全号码可用固定码登录。
        logger.error("[白名单] 严格模式下名单为空,拒绝所有号码(先跑 allowlist_seed_import)")
        raise PhoneNotAllowed()
    # 非严格 = 库与种子都空的开发/测试默认态:放行,避免本地和 CI 全被拦


def issue_code(phone: str) -> str:
    """生成并存储验证码。

    短信入队由调用方负责(见 ``views.sms_send``);本函数只负责限流、
    生成、落库三步。验证码用 ``secrets`` 生成(CSPRNG);只有开发模式才把
    验证码写进日志 —— 接入真实短信商后日志里不能再出现明文码(H-3)。

    参数说明:
        phone: 手机号,同时作为发送间隔限流的键。

    返回参数:
        本次生成的 6 位验证码;开发模式下固定为 ``settings.SMS_DEV_CODE``。

    使用示例:
        ``code = issue_code("13900009000")``

    备注信息:
        距上次发送不足 ``SMS_RESEND_INTERVAL`` 秒时抛 ``SmsSendTooFrequent``;
        本函数只负责限流、生成、落库三步,短信入队由调用方负责。
        **只在固定码形态下调用**:已生成 PIN 的号码走 :func:`challenge_mode` 的
        ``pin`` 分支,发码入口直接回 ``{"status": "ok"}``,不进本函数 ——
        因此也不占重发限流、不往 Redis 落码。
    """
    if not cache.add(_sent_key(phone), 1, settings.SMS_RESEND_INTERVAL):
        raise SmsSendTooFrequent(wait=settings.SMS_RESEND_INTERVAL)
    code = (settings.SMS_DEV_CODE if settings.SMS_DEV_MODE
            else f"{secrets.randbelow(1_000_000):06d}")
    sms_codes.store(phone, code)
    if settings.SMS_DEV_MODE:
        logger.info("[开发模式] 验证码 phone=%s code=%s", mask_phone(phone), code)
    return code


def rollback_send(phone: str) -> None:
    """短信任务入队失败时回滚。

    删掉限流占位与验证码,让用户能立刻重试(见 ``views.sms_send`` 的异常分支)。

    参数说明:
        phone: 手机号。

    返回参数:
        无返回值。

    使用示例:
        ``rollback_send("13900009000")``

    备注信息:
        删掉限流占位与验证码,让用户能立刻重试(见 ``views.sms_send`` 的异常分支);
        两项都不存在时也照常返回,幂等。
    """
    cache.delete(_sent_key(phone))
    sms_codes.delete(phone)


def challenge_mode(phone: str) -> str:
    """判定该号码这次用哪种凭证形态登录(发码入口与视图共用)。

    参数说明:
        phone: 手机号。

    返回参数:
        ``pins.MODE_PIN``(校验 PIN)/ ``pins.MODE_FIXED``(仍走固定码迁移窗口)/
        ``pins.MODE_CLOSED``(既没有 PIN、窗口又关了 —— 谁都进不来)。

    使用示例:
        ``mode = challenge_mode("13900009000")``

    备注信息:
        只是 :func:`pins.resolve` 的一层语义包装,视图据此决定「不发码直接回 ok」还是
        「照旧发码」—— 判定本身只有 ``pins.resolve`` 一处实现,别在视图里再写一遍
        ``pin_hash`` 的判断。
    """
    mode, _ = pins.resolve(phone)
    return mode


def check_code(phone: str, code: str) -> None:
    """校验准入凭证(每账号 PIN 或迁移窗口内的固定码),成功即通过。

    **这是凭证校验的唯一入口**:发码入口只决定「要不要发」,校验一律落在这里,
    视图不另写一份。

    参数说明:
        phone: 手机号。
        code: 用户提交的 6 位凭证 —— 该号码有 PIN 时是 PIN,否则是固定码。

    返回参数:
        无返回值;校验通过即正常返回。

    使用示例:
        ``check_code("13900009000", "004217")``

    备注信息:
        三个分支:
        1. 名单行有 ``pin_hash`` ⇒ :func:`pins.verify_pin`(``check_password`` 比对,
           失败计数与锁定复用 ``SMS_MAX_ATTEMPTS`` / ``SMS_LOCK_TTL``,锁定期内连正确
           的 PIN 也拒);
        2. 没有 PIN 但迁移窗口还开着 ⇒ 走下面验证码那段(含 60 秒重放窗口);
        3. 没有 PIN 且窗口已关 ⇒ 抛 ``AdmissionPinNotIssued``(400 + 40006),
           这种情况只可能发生在「停用后重新启用但没生成 PIN」这类名单操作之后。
        验证码分支里:验证码已过期或不存在抛 ``SmsCodeExpired``;凭证对不上抛
        ``SmsCodeWrong``(40002,文案是 PIN 口径,见 ``exceptions.SmsCodeWrong``);
        连错次数超限抛 ``SmsLocked``。
    """
    mode, entry = pins.resolve(phone)
    if mode == pins.MODE_PIN:
        pins.verify_pin(phone, code, entry.pin_hash)
        return
    if mode == pins.MODE_CLOSED:
        logger.warning("[准入] 该号码没有 PIN 且迁移窗口已关 phone=%s",
                       mask_phone(phone))
        raise AdmissionPinNotIssued()
    result = sms_codes.verify(phone, code)
    if result is sms_codes.CodeResult.EXPIRED:
        raise SmsCodeExpired()
    if result is sms_codes.CodeResult.WRONG:
        raise SmsCodeWrong()
    if result in (sms_codes.CodeResult.LOCKED, sms_codes.CodeResult.JUST_LOCKED):
        raise SmsLocked(wait=settings.SMS_LOCK_TTL)
