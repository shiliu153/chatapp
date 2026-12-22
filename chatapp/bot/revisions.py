"""记忆版本(memory_revision)与「删 / 清 / 关 / 解绑」的串行化原语。

设计要点:
    1. **版本单调递增**:改记忆开关、删一条、清空、解绑都 +1;轮次入队时把当时的值
       抄进 ``BotTurn.memory_revision``。读取上下文、模型出站、写回、发送前各比一次,
       版本变了就丢弃旧上下文与候选输出(spec §4);
    2. **串行写入**:记忆写入(抽取落库)在 ``lock_binding`` 的行锁里做,而所有版本变更走
       一句 ``UPDATE ... memory_revision = memory_revision + 1`` —— 它会被行锁挡住,
       于是「先写后清」与「先清后写」只有一种顺序,不会出现清空完了又落回旧记忆;
    3. **待删除标记**:清空待办行 ``BotMemoryPurge(state=pending)`` 本身就是标记 ——
       它还在 pending 时读路径返回空、写路径暂停,不必再建一张表(spec §7.1「最少新增状态」)。

关联文档:
    - 设计与决策:docs/superpowers/specs/2026-12-22-bot-agent-design.md(§4、§7.1)

文件信息:
    文件名称          bot/revisions.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-22        shiliu153          搭子扩展 P0:记忆版本与写入串行化
"""

import logging
from contextlib import contextmanager

from django.db import transaction
from django.db.models import F

logger = logging.getLogger(__name__)


def current(binding_id: int) -> int:
    """读绑定当前的 ``memory_revision``(绑定行不存在时返回 0)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        当前版本号(整数);绑定行已被删时返回 0。

    使用示例:
        ``rev = revisions.current(binding.pk)``

    备注信息:
        只取一列,不加载整行:版本复查在模型出站前等热路径上会调用。
    """
    from .models import BotBinding

    value = (BotBinding.objects.filter(pk=int(binding_id))
             .values_list("memory_revision", flat=True).first())
    return int(value or 0) if value is not None else 0


def bump(binding_id: int) -> int:
    """把绑定的 ``memory_revision`` 原子加一,返回新值。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        递增后的版本号;绑定行不存在时返回 0。

    使用示例:
        ``revisions.bump(binding.pk)``(见 ``bot/views.py`` 的开关 PATCH 与解绑)

    备注信息:
        用 ``UPDATE ... F() + 1`` 而不是「读出来加一再写回」:并发的两次变更各 +1,
        不会互相覆盖;这条 UPDATE 还会排在正在写记忆的抽取事务后面,天然串行。
    """
    from .models import BotBinding

    BotBinding.objects.filter(pk=int(binding_id)).update(memory_revision=F("memory_revision") + 1)
    return current(binding_id)


def bump_locked(binding) -> int:
    """在已持有行锁的事务里把 ``binding`` 的版本加一并保存。

    参数说明:
        binding: 用 ``lock_binding`` 取到、当前事务持有的 ``BotBinding`` 实例。

    返回参数:
        递增后的版本号。

    使用示例:
        ``revisions.bump_locked(locked)``(见 ``bot/memory.py`` 的 ``delete_memory``)

    备注信息:
        只用于已经拿到 ``select_for_update`` 行锁的路径;在锁外请用 ``bump``。
    """
    binding.memory_revision = int(getattr(binding, "memory_revision", 0) or 0) + 1
    binding.save(update_fields=["memory_revision", "updated_at"])
    return int(binding.memory_revision)


@contextmanager
def lock_binding(binding_id: int):
    """按绑定主键拿 MySQL 行锁(``SELECT ... FOR UPDATE``),用于串行化记忆写入。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        上下文管理器,产出锁住的 ``BotBinding``;绑定行不存在时产出 ``None``。

    使用示例:
        ``with revisions.lock_binding(binding.pk) as locked: ...``

    备注信息:
        锁只在事务内有效:离开 ``with`` 即提交/回滚并释放。Qdrant 调用放在锁内,
        是为了让「版本复查 + 写入 + 确认」这三步对同一绑定的其它变更原子可见。
    """
    from .models import BotBinding

    with transaction.atomic():
        locked = (BotBinding.objects.select_for_update()
                  .filter(pk=int(binding_id)).first())
        yield locked


def pending_clear(binding_id: int) -> bool:
    """判断该绑定是否还有未完成的清空待办(pending 状态)。

    参数说明:
        binding_id: ``BotBinding`` 主键。

    返回参数:
        True 表示清空还没做完(待删除标记仍有效)。

    使用示例:
        ``if revisions.pending_clear(binding.pk): return MemoryContext(None, [], False)``

    备注信息:
        读路径据此排除待删数据、写路径据此暂停新写入,直到待办置 ``done``。
        这比再加一张墓碑表更省:清空待办表本来就按 ``(binding_id, reason)`` 唯一。
    """
    from .models import BotMemoryPurge

    return BotMemoryPurge.objects.filter(
        binding_id=int(binding_id), state=BotMemoryPurge.State.PENDING).exists()
