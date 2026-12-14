---
状态: 生效中
复核: 每次新增分册时
---

# 踩坑手册(索引)

> 沉淀自 M0–M4 的实测坑。**写代码 / 排障前,先读对应主题的这一份**,每条含现象/根因/处理。
> 服务器部署与运维的坑不在这里 → 见项目根 [README.md](../../README.md)「部署」一节。

| 主题 | 文件 | 什么时候读 |
|---|---|---|
| IM 全栈(自建 imserver / 凭证 / 消息类型 / 踢人 / 聊天 UI) | [im.md](im.md) | 动 IM、聊天、消息页、单设备登录相关 |
| 前端 Flutter / Riverpod | [frontend.md](frontend.md) | 改 App UI、状态管理、卡片流、广场前端、构建环境 |
| 后端 Django / 接口 / 数据 | [backend.md](backend.md) | 改接口、模型、任务、限流、合规、feed、presence |
| 模拟器与 Android 构建 | [android-emulator.md](android-emulator.md) | 跑模拟器手测、打 APK、模拟器排障 |
| 测试 | [testing.md](testing.md) | 写 / 跑前后端测试 |
| Web 端(Vue 网页端、构建与部署) | [web.md](web.md) | 改网页端、跑 e2e、部署静态站与反代 |
| flow(CI workflow / 工程脚本) | [flow.md](flow.md) | 改 `.github/workflows/**`、`scripts/**`;尤其是写 `run:` 里的 shell 前导(`set -e` / `set -uo pipefail` / 退出码口径) |

另:设计与计划在 `docs/superpowers/{specs,plans}/`;UI 规范在 `specs/2026-11-23-ui-redesign-ember-design.md`(v1.0,**强制**;旧「心跳」规范已归档,只作历史证据);接口文档在 [`../api/README.md`](../api/README.md)。
