"""AI 搭子的 LangGraph + LangChain 实现(状态图、提示、模型工厂、工具与检索器)。

对外入口在 ``graph.py`` 的 ``run_turn``;本包不引入 Django 视图层依赖,
只被 Celery 任务(``bot/tasks.py``)与测试使用。
"""
