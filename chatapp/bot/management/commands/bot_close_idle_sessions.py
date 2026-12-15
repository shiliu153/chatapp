"""``bot_close_idle_sessions``:关掉空闲会话并排摘要(设计稿 §6.5)。

会话边界有两种触发方式:用户在聊天时由 ``bot/tasks.py::_open_session`` 当场切换,
以及这个命令/beat 定时扫一遍 —— 后者负责「用户聊完就走了」的情况:没人再发消息,
会话永远等不到下一次切换,``BotSession.summary`` 也就永远不会被写。

关联文档:
    - 设计与决策:docs/superpowers/archive/specs/2026-12-03-emotion-bot-design.md(§6.5、§8.4)

文件信息:
    文件名称          bot/management/commands/bot_close_idle_sessions.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P1:空闲会话收口
"""

from django.core.management.base import BaseCommand

from bot import tasks


class Command(BaseCommand):
    """扫一遍未关闭的会话,关掉空闲的并排摘要。"""

    help = "关闭空闲(超过 BOT_SESSION_GAP_MIN)或已满 40 轮的会话,并排摘要任务"

    def handle(self, *args, **options):
        """执行一次扫描并打印关掉了几段。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(未使用)。

        返回参数:
            无返回值;结果打印为本次关掉的会话数。

        使用示例:
            ``python manage.py bot_close_idle_sessions``(挂 cron 或 beat)

        备注信息:
            与 beat 里的 ``bot.tasks.close_idle_sessions`` 是**同一个函数**:谁先跑都行,
            重复跑也只是「没有可关的」—— 关会话是幂等的(``ended_at`` 一旦有值就不再动)。
        """
        closed = tasks.close_idle_sessions()
        self.stdout.write(self.style.SUCCESS(f"关闭空闲会话 {closed} 段(已排摘要)"))
