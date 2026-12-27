---
状态: 生效中
复核: 每批读完一批后
---

# docs/learning/ — 后端 / imserver 通读教学材料

这里是**给新手（包括未来的自己）读代码用的教学材料**,不是工程规范也不是踩坑手册:
既有**后端通读**与 **imserver 通读**（先建概念 → 精确行号清单 → 可复制实验 → 自查题），
也有一份**全栈导读**（从一次滑卡配对到消息已读，把 Flutter / Vue / Django / C++ imserver 串起来）。

> **2026-12-15 已按当前代码全面复核后端 15 册**；**2026-12-19 新增 imserver 通读 14 册（I00–I13）**。
> 2026-11 之后新增的 bot / 好友申请 / 昵称唯一 / feedback / telemetry / stats / appconfig
> 等模块没有单独成册,方法相同、按需自学(范围说明见总纲 §0)。

> **完整清单见 [`docs/README.md`](../README.md)**(由 `scripts/docs_index.py` 扫描生成,
> 禁止手改)。下面这张表是**精选入口**(怎么用),P00–P14 / I00–I13 逐册清单以生成物为准。

> 找「现在该做什么」看 [`docs/backlog/`](../backlog/2026-11-03-todo.md);
> 找「踩过的坑」看 [`docs/pitfalls/`](../pitfalls/README.md);
> 找「规范怎么写」看 [`docs/standards/`](../standards/README.md)。三者都不在这里。

## 1. 入口

| 文档 | 是什么 | 怎么用 |
|---|---|---|
| [项目面试题库](interview/README.md) | 分专题问答与全栈模拟面试，附源码入口 | 按目标岗位选题，先口述，再展开参考答案自测 |
| [backend-reading-path.md](backend-reading-path.md) | **后端总纲**:批次路线图 + 进度表 + 五步学习法 | 先打开它,确认下一批编号 |
| [backend-guide/README.md](backend-guide/README.md) | **后端逐批指导书索引**:P00–P14 十五册 | 按总纲给的编号打开对应那一册 |
| [imserver-reading-path.md](imserver-reading-path.md) | **imserver 总纲**:I00–I13 批次路线图 + 进度表 + 五步学习法 | 读完后端 P09/P10 后打开它 |
| [imserver-guide/README.md](imserver-guide/README.md) | **imserver 逐批指导书索引**:I00–I13 十四册 | 按总纲给的编号打开对应那一册 |
| [full-stack-guide.md](full-stack-guide.md) | **全栈导读**:10 周路线,从点「喜欢」到消息已读 | 想先看全貌、或想串起 App / Web / Django / imserver 时读它 |

## 2. 两条使用约定

1. **顺序推进,不要跳批。** 后端 P00–P03 / imserver I00–I03 是地基(环境与反馈回路 → 启动/入口 → 配置 → 请求出门),
   跳过后面的批次会变成「看天书」。
2. **每批必须改一行代码。** 指导书 §4 的实验是「看懂」与「以为看懂」的分界;
   只读不跑,学完仍然写不出。

## 3. 状态

本目录**只增不改**:批次读完后在对应的总纲里勾 checkbox、在对应指导书 README 底部进度表更新一行,
**不要**新建「第二份进度表」。
