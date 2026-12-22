"""LangGraph 节点:安全前置、上下文、检索、生成与收尾。

每个模块只承担一类职责(见各文件 docstring);节点函数签名是 ``node(state, **deps) -> dict``,
返回要合并进 ``TurnState`` 的增量字典。
"""
