"""用户侧 bot 接口共用的口径常量。

设计要点:
    **「哪些轮次用户可以评价」只有一份**:``POST /bots/feedback``(写入评价)与
    ``GET /bots/turns``(读出「哪些 bot 消息可评价」)必须同口径,否则会出现
    「列表里看得到、点下去 422」这种自相矛盾的客户端体验。放在这里而不是某个视图文件里,
    是为了让两处**只能** ``import`` 同一个元组 —— 谁想改白名单,改这里一处即两边同时生效。

关联文档:
    - 接口契约:docs/api/bot.md(§5 质量反馈、§6 轮次映射)

文件信息:
    文件名称          bot/constants.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:从 views.py 抽出可评价轮次白名单
"""

from .models import BotTurn

# 只有这两种状态算「用户已经收到回复 / 已经处理完」,可以对它评价,
# 也才会出现在轮次映射列表里:
#   - pending / generating 还没回,deferred 还在等恢复,用户手上什么都没有;
#   - failed / superseded 用户根本没收到这一轮的回复。
# 用**白名单**而不是黑名单:以后加状态时默认是「不能评价」,不会因为漏配黑名单
# 把没回过的轮次也放进来。
FEEDBACK_TURN_STATUSES = (BotTurn.Status.SENT, BotTurn.Status.SKIPPED)
