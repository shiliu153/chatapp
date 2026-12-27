"""本地工具处理器插件清单：只放可执行代码与可选校验钩子，工具定义在数据库。"""

from dataclasses import dataclass
from typing import Callable


@dataclass(frozen=True)
class LocalHandler:
    """一个本地工具处理器：执行函数 + 可选意图校验与参数归一。"""

    key: str
    executor: Callable[[dict], dict]
    intent: Callable[[str, dict], str] | None = None
    normalize: Callable[[dict, str], dict] | None = None


_HANDLERS: dict[str, LocalHandler] = {}


def install(handler: LocalHandler) -> LocalHandler:
    """登记一个处理器（代码插件装配；不是工具注册）。

    参数说明:
        handler: 要登记的本地处理器。
    """
    _HANDLERS[handler.key] = handler
    return handler


def get(key: str) -> LocalHandler | None:
    """按 handler_key 取处理器；未部署返回 None。

    参数说明:
        key: 处理器 key（``BotTool.handler_key``）。
    """
    return _HANDLERS.get(str(key or ""))


def all_handlers() -> list[LocalHandler]:
    """按 key 排序返回当前部署的全部处理器。"""
    return sorted(_HANDLERS.values(), key=lambda item: item.key)


from . import date_diff as _date_diff  # noqa: E402,F401  导入即调用 install()
from . import lunar_calendar, world_time, almanac_lookup, bill_split  # noqa: E402,F401
