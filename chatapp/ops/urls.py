"""审核台的路由表(挂在 ``/ops/`` 下,不在 ``/api/v1`` 内)。

设计要点:
    以 ``/`` 结尾的是整页,不带结尾斜杠的是 HTMX 局部刷新端点
    (``handle`` / ``ban`` / ``review`` / ``delete`` / ``add`` / ``toggle`` /
    ``pin`` / ``pin/reset``),两者返回的模板粒度不同。

注意事项:
    ``allowlist/`` 与 ``allowlist/<int:entry_id>/toggle`` 不会互相吞路由:
    前者带斜杠且是字面量,``add`` 也是字面量,``<int:>`` 只吃数字。
    ``allowlist/<int:entry_id>/pin`` 与 ``.../pin/reset`` 同理:前缀是 ``<int:>``,
    后面的 ``pin`` / ``pin/reset`` 是字面量,两条互不遮挡。
"""

from django.contrib.auth import views as auth_views
from django.urls import path

from bot import ops_views as bot_views
from bot import eval_ops_views as bot_eval_views
from bot import mcp_ops as bot_mcp_views
from bot import route_ops_views as bot_route_views
from bot import trace_ops_views as bot_trace_views
from bot import tool_ops as bot_tool_views

from . import views
from .forms import OpsLoginForm
from .otp import otp_verify

app_name = "ops"

urlpatterns = [
    path("", views.home, name="home"),
    path("login/", auth_views.LoginView.as_view(
        template_name="ops/login.html",
        authentication_form=OpsLoginForm,
        redirect_authenticated_user=True,
    ), name="login"),
    path("logout/", auth_views.LogoutView.as_view(next_page="ops:login"), name="logout"),
    path("otp/", otp_verify, name="otp"),
    path("reports/", views.reports_list, name="reports"),
    path("reports/<int:report_id>/", views.report_detail, name="report_detail"),
    path("reports/<int:report_id>/handle", views.report_handle, name="report_handle"),
    path("reports/<int:report_id>/ban", views.report_ban, name="report_ban"),
    path("photos/", views.photos, name="photos"),
    path("photos/review", views.photo_review, name="photo_review"),
    path("chat-images/", views.chat_images, name="chat_images"),
    path("chat-images/<int:image_id>/delete", views.chat_image_delete,
         name="chat_image_delete"),
    path("chat-voices/", views.chat_voices, name="chat_voices"),
    path("chat-voices/<int:voice_id>/delete", views.chat_voice_delete,
         name="chat_voice_delete"),
    path("users/", views.users_search, name="users"),
    path("users/<int:user_id>/", views.user_detail, name="user_detail"),
    path("users/<int:user_id>/ban", views.user_ban, name="user_ban"),
    path("metrics/", views.metrics, name="metrics"),
    path("logs/", views.logs, name="logs"),
    path("monitoring/", views.monitoring_dashboard, name="monitoring"),
    path("run-logs/", views.run_logs, name="run_logs"),
    path("feedback/", views.feedback_list, name="feedback"),
    path("feedback/<int:feedback_id>/handle", views.feedback_handle,
         name="feedback_handle"),
    path("posts/", views.posts, name="posts"),
    path("posts/<int:post_id>/delete", views.post_delete, name="post_delete"),
    path("post-reports/", views.post_reports, name="post_reports"),
    path("post-reports/<int:report_id>/handle", views.post_report_handle,
         name="post_report_handle"),
    path("post-reports/<int:report_id>/delete-post", views.post_report_delete_post,
         name="post_report_delete_post"),
    path("allowlist/", views.allowlist_page, name="allowlist"),
    path("allowlist/add", views.allowlist_add, name="allowlist_add"),
    path("allowlist/<int:entry_id>/toggle", views.allowlist_toggle,
         name="allowlist_toggle"),
    path("allowlist/<int:entry_id>/pin", views.allowlist_pin_issue,
         name="allowlist_pin_issue"),
    path("allowlist/<int:entry_id>/pin/reset", views.allowlist_pin_reset,
         name="allowlist_pin_reset"),
    # 感情 bot 的模型配置(视图在 bot/ops_views.py:ops 可以 import bot,反过来不行)
    path("bots/mcp/", bot_mcp_views.bot_mcp, name="bot_mcp"),
    path("bots/mcp/new", bot_mcp_views.server_form, name="bot_mcp_new"),
    path("bots/mcp/<int:server_id>/edit", bot_mcp_views.server_form, name="bot_mcp_edit"),
    path("bots/mcp/save", bot_mcp_views.server_save, name="bot_mcp_save"),
    path("bots/mcp/<int:server_id>/probe", bot_mcp_views.server_probe, name="bot_mcp_probe"),
    path("bots/mcp/<int:server_id>/approve", bot_mcp_views.server_approve, name="bot_mcp_approve"),
    path("bots/mcp/<int:server_id>/disable", bot_mcp_views.server_disable, name="bot_mcp_disable"),
    path("bots/mcp/<int:server_id>/delete", bot_mcp_views.server_delete, name="bot_mcp_delete"),
    path("bots/mcp/<int:server_id>/import", bot_mcp_views.server_import, name="bot_mcp_import"),
    path("bots/tools/", bot_tool_views.bot_tools, name="bot_tools"),
    path("bots/tools/new", bot_tool_views.bot_tool_form, name="bot_tool_new"),
    path("bots/tools/<int:tool_id>/edit", bot_tool_views.bot_tool_form, name="bot_tool_edit"),
    path("bots/tools/save", bot_tool_views.bot_tool_save, name="bot_tools_save"),
    path("bots/tools/<int:tool_id>/status", bot_tool_views.bot_tool_status, name="bot_tool_status"),
    path("bots/tools/<int:tool_id>/delete", bot_tool_views.bot_tool_delete, name="bot_tool_delete"),
    path("bots/models/", bot_views.bot_models, name="bot_models"),
    path("bots/models/save", bot_views.bot_model_save, name="bot_model_save"),
    path("bots/models/<int:config_id>/toggle", bot_views.bot_model_toggle,
         name="bot_model_toggle"),
    path("bots/models/<int:config_id>/default", bot_views.bot_model_default,
         name="bot_model_default"),
    path("bots/models/<int:config_id>/test", bot_views.bot_model_test,
         name="bot_model_test"),
    # P1-E 主备模型路由:查看需要 view_eval，修改需要 route_eval
    path("bots/routes/", bot_route_views.bot_routes, name="bot_routes"),
    path("bots/routes/save", bot_route_views.bot_routes_save, name="bot_routes_save"),
    path("bots/routes/disable-all", bot_route_views.bot_routes_disable_all,
         name="bot_routes_disable_all"),
    path("bots/routes/<str:purpose>/disable", bot_route_views.bot_route_disable,
         name="bot_route_disable"),
    # embedding 配置(向量检索的 4C8G 入口;权限与模型配置同一套 bot.manage_model)
    path("bots/embedding/", bot_views.bot_embedding, name="bot_embedding"),
    path("bots/embedding/save", bot_views.bot_embedding_save, name="bot_embedding_save"),
    path("bots/embedding/<int:config_id>/default", bot_views.bot_embedding_default,
         name="bot_embedding_default"),
    path("bots/embedding/<int:config_id>/test", bot_views.bot_embedding_test,
         name="bot_embedding_test"),
    # 记忆 / 危机 / 破甲三个页面:记忆原文只在这里可见,所以必须显式指定绑定
    path("bots/memories/", bot_views.bot_memories, name="bot_memories"),
    path("bots/memories/<int:binding_id>/<str:memory_id>/delete",
         bot_views.bot_memory_delete, name="bot_memory_delete"),
    path("bots/memories/<int:binding_id>/clear", bot_views.bot_memory_clear,
         name="bot_memory_clear"),
    path("bots/crisis/", bot_views.bot_crisis, name="bot_crisis"),
    path("bots/crisis/<int:event_id>/handle", bot_views.bot_crisis_handle,
         name="bot_crisis_handle"),
    path("bots/probes/", bot_views.bot_probes, name="bot_probes"),
    # 成本看板:只读 bot_usagedaily,不改任何 bot 行为
    path("bots/usage/", bot_views.bot_usage, name="bot_usage"),
    path("bots/evaluations/", bot_eval_views.eval_home, name="bot_evaluations"),
    path("bots/evaluations/create", bot_eval_views.eval_create, name="bot_eval_create"),
    path("bots/evaluations/compare", bot_eval_views.eval_compare, name="bot_eval_compare"),
    path("bots/evaluations/reviews/", bot_eval_views.eval_reviews, name="bot_eval_reviews"),
    path("bots/evaluations/reviews/item", bot_eval_views.eval_review_item,
         name="bot_eval_review_item"),
    path("bots/evaluations/<int:run_id>/", bot_eval_views.eval_detail,
         name="bot_eval_detail"),
    path("bots/evaluations/<int:run_id>/cancel", bot_eval_views.eval_cancel,
         name="bot_eval_cancel"),
    path("bots/evaluations/<int:run_id>/export", bot_eval_views.eval_export,
         name="bot_eval_export"),
    path("bots/traces/", bot_trace_views.trace_home, name="bot_traces"),
    path("bots/traces/<str:trace_id>/", bot_trace_views.trace_detail,
         name="bot_trace_detail"),
    path("bots/anomalies/", bot_trace_views.anomalies, name="bot_anomalies"),
    path("bots/anomalies/turn/<int:turn_id>/action",
         bot_trace_views.anomaly_turn_action, name="bot_anomaly_turn_action"),
]
