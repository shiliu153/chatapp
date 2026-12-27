"""bot 的用户侧路由表(挂在 ``/api/v1/bots/`` 下)。

**没有 ``POST /bots/{id}/messages``**:消息必须走 IM WS,否则同一段对话会有两套落库路径
(历史、未读、引用全会打架)。这条约束写在这里,防止后来者「顺手加一个」。

关联文档:
    - 接口契约:docs/api/bot.md

文件信息:
    文件名称          bot/urls.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-03        shiliu153          感情 bot P0:用户侧路由
    2026-12-06        shiliu153          感情 bot P1:记忆路由(路径不带 bot id)
    2026-12-06        shiliu153          /binding 同时挂 GET(只读)与 PATCH
    2026-12-06        shiliu153          感情 bot P3:质量反馈路由 /feedback
    2026-12-06        shiliu153          新增只读路由 /turns(bot 消息 → 轮次映射)
"""

from django.urls import path

from . import views
from .mcp import api as mcp

app_name = "bot"

urlpatterns = [
    path("mcp", mcp.state, name="mcp_state"),
    path("mcp/requests", mcp.request_access, name="mcp_request"),
    path("mcp/requests/<int:request_id>/decision", mcp.decision, name="mcp_decision"),
    path("mcp/grants/<int:grant_id>", mcp.revoke, name="mcp_revoke"),
    path("recommended", views.recommended, name="recommended"),
    path("bind", views.bind, name="bind"),
    path("binding", views.binding, name="binding"),
    path("status", views.status, name="status"),
    # 记忆:路径里不带 bot id(一个用户同时只有一个 active bot,见设计稿 §8.1)
    path("memories", views.memories, name="memories"),
    path("memories/<str:memory_id>", views.memory_detail, name="memory_detail"),
    # 质量反馈:幂等键是 (turn, user),同一轮重复提交是覆盖
    path("feedback", views.feedback, name="feedback"),
    # 轮次映射:bot 消息 id → 轮次 id(只读,供点赞点踩;不返回消息内容)
    path("turns", views.turns, name="turns"),
]
