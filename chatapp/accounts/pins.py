"""准入凭证:每账号独立 6 位 PIN 的生成、判定与轮换。

为什么单独成模块(而不是继续塞进 ``services``):
    ``services`` 回答的是「这个号码现在能用什么方式登录」(验证码 / PIN / 都不行),
    本模块提供它需要的那几块机械动作 —— 生成与哈希、凭证形态判定、以及运营侧的
    生成 / 重置(含审计流水与「重置即全端失效」)。分开的好处是**「明文只在生成那一刻
    存在」这条纪律只有一个落点**:全仓 ``make_password`` 只在这里被调用。

设计要点:
    1. **明文不落库、不落日志、不进仓库**:生成函数返回明文给调用方(后台页那一次渲染 /
       命令的一次性清单),本模块只存哈希;日志里最多出现脱敏号码;
    2. **唯一入口纪律**:PIN 的**校验**只在 ``accounts.services.check_code`` 里发起,
       视图不另写一份;本模块的 :func:`verify_pin` 只是它调用的执行体;
    3. **失败计数与锁定复用现成的一套**(``sms_codes.pin_record_failure`` /
       ``SMS_MAX_ATTEMPTS`` / ``SMS_LOCK_TTL``),不新造第二套限流;
    4. **重置即全端失效**:推进该账号所有端的 ``DeviceSession`` 版本并入队 IM 撤销,
       走的是「退出所有设备」那条既有路径(``device_session.logout_all`` +
       ``im.tasks.kick_all_devices``),不新写第三套。

关联文档:
    - 拍板契约:docs/superpowers/archive/specs/2026-12-11-s1-admission-credential-options.md §0
    - 接口契约:docs/api/auth.md
    - 运维入口:docs/ops/runbook.md「准入名单的日常运维」

文件信息:
    文件名称          accounts/pins.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-13        shiliu153          新建(报告 S1:准入凭证改每账号独立 PIN)
"""

import logging
import secrets

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils import timezone

from . import device_session, sms_codes
from .exceptions import SmsCodeWrong, SmsLocked
from .models import PhoneAllowlist, PhoneAllowlistAction, PhoneAllowlistEvent
from .validators import mask_phone

logger = logging.getLogger(__name__)

#: PIN 位数。与 ``SmsVerifySerializer.code`` 的 6 位长度校验、``SMS_DEV_CODE`` 同长,
#: 客户端不需要区分「验证码」与「PIN」的输入形态(报告 S1 §0.2 刻意不改接口形状)。
PIN_LENGTH = 6

#: 凭证形态:该号码已迁移到 PIN,校验走 ``check_password``。
MODE_PIN = "pin"
#: 凭证形态:该号码还没迁移,仍走固定码(迁移窗口内)。
MODE_FIXED = "fixed"
#: 凭证形态:窗口已关且该号码没有 PIN —— 谁都进不来,发码 / 校验都拒。
MODE_CLOSED = "closed"


def generate_pin() -> str:
    """生成一个 6 位数字 PIN(含前导零)。

    参数说明:
        无。

    返回参数:
        6 位数字字符串,如 ``"004217"``。

    使用示例:
        ``pin = generate_pin()``

    备注信息:
        用 ``secrets``(CSPRNG)而不是 ``random``:这是准入凭证,不许可预测。
        取值范围 000000-999999,均匀分布;``f"{...:06d}"`` 保证前导零不被吃掉
        —— PIN 长度恒为 6 位是接口契约的一部分。
    """
    return f"{secrets.randbelow(10 ** PIN_LENGTH):0{PIN_LENGTH}d}"


def hash_pin(pin: str) -> str:
    """把 PIN 明文哈希成可直接落库的字符串。

    参数说明:
        pin: 6 位 PIN 明文。

    返回参数:
        ``make_password`` 的结果(PBKDF2-SHA256,带算法前缀与盐),可直接存
        ``PhoneAllowlist.pin_hash``。

    使用示例:
        ``entry.pin_hash = hash_pin(pin)``

    备注信息:
        全仓只有这里调用 ``make_password``:明文从 :func:`generate_pin` 出来之后
        只有两个去处 —— 调用方那一次回显,和本函数的入参。不要把它写进日志、
        写进备注字段或塞进 Celery 任务参数。
    """
    return make_password(pin)


def fixed_code_window_open() -> bool:
    """判断固定码迁移窗口是否还开着。

    参数说明:
        无。

    返回参数:
        真表示「固定码 ``123456`` 还能用」;假表示固定码路径已**自动失效**。

    使用示例:
        ``if fixed_code_window_open(): ...``

    备注信息:
        三个条件是「与」的关系:
        1. ``SMS_DEV_MODE`` 为真(否则本来就没有固定码这条路);
        2. 名单表非空 —— 表空说明还没开始迁移(本地 / CI 的默认态),仍按窗口开处理,
           否则本地与全量用例会因为「名单里没有待迁移的号」而全体登不进来;
        3. 名单里**还有启用中且 ``pin_hash`` 为空的号码**。
        第 3 条是契约 §0.5.2 的「窗口强制关闭」:所有号码都有 PIN 之后,固定码对任何
        号码都不再有效,**不需要人记得去关** ``SMS_DEV_MODE``。停用的号码不算 ——
        它本来就登不进来,不该靠它把窗口撑开。
        判定每次都直接查库(不做缓存):登录是低频路径,名单规模只有几十到几百行;
        而「缓存住了但实际已经全迁移」会让固定码多活一个 TTL —— 这里不值得为省一次
        查询冒这个风险。
    """
    if not getattr(settings, "SMS_DEV_MODE", False):
        return False
    if not PhoneAllowlist.objects.exists():
        return True
    return (PhoneAllowlist.objects
            .filter(is_active=True, pin_hash="")
            .exists())


def resolve(phone: str):
    """判定该号码当前的凭证形态,并顺带取出名单行。

    参数说明:
        phone: 手机号。

    返回参数:
        ``(mode, entry)``:``mode`` 取 :data:`MODE_PIN` / :data:`MODE_FIXED` /
        :data:`MODE_CLOSED`;``entry`` 是 ``PhoneAllowlist`` 行,号码不在库里时为 ``None``
        (``.env`` 兜底种子就是这种情形)。

    使用示例:
        ``mode, entry = resolve("13900009000")``

    备注信息:
        「有 ``pin_hash``」优先于窗口:同一个号码绝不会两条路都能走,否则「重置后旧
        凭证立刻失效」就漏了一半。窗口判定见 :func:`fixed_code_window_open`。
        发码入口与校验入口都必须用它取形态,别在两处各写一份 if —— 两份判断迟早
        在某个分支上不一致,而那正好是准入判断。
    """
    entry = PhoneAllowlist.objects.filter(phone=phone).first()
    if entry is not None and entry.pin_hash:
        return MODE_PIN, entry
    if fixed_code_window_open():
        return MODE_FIXED, entry
    return MODE_CLOSED, entry


def verify_pin(phone: str, code: str, pin_hash: str) -> None:
    """校验 PIN;**锁定期内连正确的 PIN 也拒**。

    参数说明:
        phone: 手机号,同时是失败计数与锁定键的维度。
        code: 客户端提交的 6 位 PIN。
        pin_hash: 该号码名下已存的哈希(``PhoneAllowlist.pin_hash``)。

    返回参数:
        无返回值;校验通过即正常返回。

    使用示例:
        ``verify_pin("13900009000", "004217", entry.pin_hash)``

    备注信息:
        顺序是刻意的:先看锁定键(锁定期内即使 PIN 正确也拒,契约 §0.3),再比对哈希,
        最后按结果计数 —— 这样「连错 5 次锁定」与「锁定期间的正确 PIN」两个验收点都
        由同一段代码保证。
        错误计数走 :func:`sms_codes.pin_record_failure`,与验证码共用 ``sms:lock:<phone>``
        锁定键和 ``SMS_MAX_ATTEMPTS`` / ``SMS_LOCK_TTL`` 阈值;校验通过则清零。
        PIN 错误抛 ``SmsCodeWrong``(400 + 40002,与迁移窗口内的固定码错误同码:对
        客户端而言「凭证不对」是同一件事;文案固定为 ``PIN 不正确,请重新输入``),
        锁定抛 ``SmsLocked``(429 + 42902)。
    """
    wait = sms_codes.pin_lock_wait(phone)
    if wait:
        raise SmsLocked(wait=wait)
    if check_password(code, pin_hash):
        result = sms_codes.pin_clear_failures(phone)
        if result is sms_codes.CodeResult.LOCKED:
            # 校验期间刚好被别人试到锁定:这一次仍然按锁定处理,不悄悄放行
            raise SmsLocked(wait=settings.SMS_LOCK_TTL)
        return
    result = sms_codes.pin_record_failure(phone)
    if result in (sms_codes.CodeResult.JUST_LOCKED, sms_codes.CodeResult.LOCKED):
        logger.warning("[准入] PIN 连续错误触发锁定 phone=%s", mask_phone(phone))
        raise SmsLocked(wait=settings.SMS_LOCK_TTL)
    raise SmsCodeWrong()


def _revoke_sessions(phone: str) -> None:
    """让该号码名下账号在**所有端**立刻掉线(重置 PIN 时调用)。

    参数说明:
        phone: 手机号;库里没有对应账号时静默跳过(还没注册过,无会话可撤)。

    返回参数:
        无返回值;IM 撤销只入队,不等待执行结果。

    使用示例:
        ``_revoke_sessions("13900009000")``

    备注信息:
        复用的是「退出所有设备」那条既有路径:``device_session.logout_all`` 把 app / web
        两端的会话版本各 +1 并打下线标记(旧令牌下一次请求即 401),再由
        ``im.tasks.kick_all_devices`` 按端带各自版本踢 IM 会话 —— 不新写一套。
        ``im.tasks`` 在这里**延迟导入**:本模块被 ``accounts.services`` 导入,而
        ``im.tasks`` 会拉起 IM / bot / users 的模型链,准入判断不该被这条链拖住。
        入队包在 ``transaction.on_commit(..., robust=True)`` 里:调用方在事务中改 PIN,
        broker 抖动不能把已提交的改动拖成 500。
    """
    from im import tasks as im_tasks      # 延迟导入,理由见备注

    user = get_user_model().objects.filter(phone=phone).first()
    if user is None:
        return
    device_session.logout_all(user)
    transaction.on_commit(
        lambda: im_tasks.kick_all_devices.delay(user.id), robust=True)


def _store_pin(entry, operator, action: str, revoke: bool) -> str:
    """生成新 PIN、落库、写流水(重置时顺带撤销全端会话)。

    参数说明:
        entry: 目标名单行(``PhoneAllowlist`` 实例,已存在)。
        operator: 执行这次操作的运营账号;命令批量生成时为 ``None``。
        action: 流水动作,取 ``PhoneAllowlistAction.PIN_ISSUE`` / ``PIN_RESET``。
        revoke: 是否撤销该账号所有端的会话(重置为真,首次生成为假)。

    返回参数:
        本次生成的 PIN 明文 —— **只回显给调用方一次**,不要存起来。

    使用示例:
        ``pin = _store_pin(entry, request.user, PhoneAllowlistAction.PIN_RESET, True)``

    备注信息:
        改库与写流水在同一个事务里:要么「新凭证生效并且留下是谁发的」,要么两样都没有。
        「生成」不动会话:号码可能还从没登录过,把在线设备踢一遍没有意义;
        「重置」一定动会话 —— 有人可能拿着旧 PIN,这也是本单的核心验收点。
        名单快照(``accounts.allowlist``)只缓存启用 / 停用集合,PIN 变更不影响它,
        所以这里不需要 ``invalidate()``。
    """
    pin = generate_pin()
    with transaction.atomic():
        entry.pin_hash = hash_pin(pin)
        entry.pin_updated_at = timezone.now()
        entry.pin_set_by = operator
        entry.save(update_fields=["pin_hash", "pin_updated_at", "pin_set_by", "updated_at"])
        PhoneAllowlistEvent.objects.create(
            phone=entry.phone, action=action, operator=operator,
            note="重置 PIN(旧 PIN 立刻失效,该账号所有端已下线)" if revoke else "生成 PIN")
        if revoke:
            _revoke_sessions(entry.phone)
    logger.info("[准入] %s phone=%s operator=%s",
                "重置 PIN" if revoke else "生成 PIN",
                mask_phone(entry.phone), getattr(operator, "pk", None) or "-")
    return pin


def issue_pin(entry, operator=None) -> str:
    """给「还没有 PIN」的号码生成第一份凭证。

    参数说明:
        entry: 目标名单行;``pin_hash`` 必须为空串(否则用 :func:`reset_pin`)。
        operator: 执行操作的运营账号;``allowlist_pins_issue`` 命令传 ``None``。

    返回参数:
        本次生成的 PIN 明文(只回显一次)。

    使用示例:
        ``pin = issue_pin(entry, request.user)``

    备注信息:
        已有 PIN 时抛 ``ValueError`` 而不是静默覆盖:覆盖等于「重置」,那会顺带把该账号
        所有端踢下线,必须是运营明确点了「重置」才发生。
    """
    if entry.pin_hash:
        raise ValueError("该号码已有 PIN,请用重置")
    return _store_pin(entry, operator, PhoneAllowlistAction.PIN_ISSUE, revoke=False)


def reset_pin(entry, operator=None) -> str:
    """重置 PIN:旧 PIN 立刻失效,该账号**所有端**的会话一并失效。

    参数说明:
        entry: 目标名单行(有没有旧 PIN 都可以重置)。
        operator: 执行操作的运营账号;命令批量重置时为 ``None``。

    返回参数:
        新 PIN 明文(只回显一次)。

    使用示例:
        ``pin = reset_pin(entry, request.user)``

    备注信息:
        这是「凭证可能泄露」的响应动作,所以三件事一次做完:换哈希、写流水、撤会话
        (见 :func:`_revoke_sessions`)。旧 PIN 立刻失效不需要等任何过期时间 ——
        校验读的就是刚写进去的新哈希。
    """
    return _store_pin(entry, operator, PhoneAllowlistAction.PIN_RESET, revoke=True)
