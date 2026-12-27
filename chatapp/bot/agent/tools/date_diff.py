"""date_diff 旧导入路径的兼容转发（Task 6 可删）。"""

from .handlers.date_diff import (HANDLER, _date_diff, _date_diff_intent, _date_diff_tool,
                                 _normalize_arguments, _utcnow, _resolve_date,
                                 _resolve_month_day, timezone_name, today)

executor = _date_diff
