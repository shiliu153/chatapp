---
状态: 生效中
复核: 每批读完一批后
---

# imserver 通读 · 自学指导书（索引）

> 配套总纲：[../imserver-reading-path.md](../imserver-reading-path.md)（批次总览 + 进度表）
> 想先看全貌：[../full-stack-guide.md](../full-stack-guide.md)（10 周全栈导读，把 App / Web / Django / imserver 串起来）
> 调用方视角：[../backend-guide/P09-IM抽象层与签名.md](../backend-guide/P09-IM抽象层与签名.md)、[P10](../backend-guide/P10-Celery异步副作用.md)
> 本目录是**逐批指导书**：每一册对应一次学习（1.5–3 小时），可以独立打开、独立完成。
> **2026-12-19 按当前 `main`（`918decbb`）编写**：文件清单、行号、命令与结论都已对齐代码。

---

## 一、这套文档怎么用

1. 打开总纲确认下一批是哪个编号，然后打开本目录对应的那一册。
2. 每册固定七节，**按顺序走**：

   | 节 | 作用 | 能不能跳 |
   |---|---|---|
   | §1 本批目标 | 学完你能回答什么问题 | 不能跳，先知道要去哪 |
   | §2 读前必建概念 | 读代码前需要有的框架认知（不讲会看不懂） | **绝对不能跳** |
   | §3 精读清单 | 文件 + 精确行号 + 每段在干什么 | 主干 |
   | §4 动手实验 | 可复制命令 + 预期输出 + 观察点 | **不能跳**，跳了就变"以为看懂了" |
   | §5 自查题 | 含参考答案，先自己答再看 | 验收用 |
   | §6 卡住时查哪里 | 出问题去哪一册文档 | 备用 |
   | §7 验收 | 本批完成的 4–6 条判据 | 逐条打勾 |

3. 每批结束，写一份笔记（模板见总纲第 5 节），勾掉总纲里的 checkbox，并在本文件底部进度表更新一行。

## 二、三条铁律（重述，因为它是成败关键）

1. **只查当前这一个概念**：读到 `boost::asio::strand` 不认识，就只查它，查完立刻回到原文件。顺着 Boost 文档跳走是通读失败的头号原因。
2. **每批必须改一行代码（或改一个断言）**：§4 的实验是"看懂"与"以为看懂"的分界。
3. **不懂就记账**：当场没懂的写进笔记「存疑清单」，攒到 I13 集中清空，不要在一处卡死。

## 三、命令约定

- **cwd 一律是仓库根目录**（`imserver/` 的上一层）。
- 本机**不需要** C++ 工具链：编译、单测、集成、e2e 全在 Docker 里。镜像 `imserver-dev`（`imserver/Dockerfile.dev`）已在本机存在；没有就 `docker build -f imserver/Dockerfile.dev -t imserver-dev imserver`。
- 命令里的 `$PWD` 在 **Git Bash / WSL** 下可用；PowerShell 请把挂载写成 `D:/pycharmproject/chat_app/imserver:/src`。
- **每条 `docker compose` 都带 `-p imserver-test-learn`**（自己起一个项目名）：不带就会被 `scripts/stacks/env.sh` 导出的 `COMPOSE_PROJECT_NAME` 漏进别的栈，共用 MySQL 容器、互相清库（2026-12-14 #813 实测）。名字可以换成自己的，别用 `imserver-test-default`（会和 CI 撞）。
- 集成 / e2e 用**真 MySQL 8 + Redis 7**（`imserver/docker-compose.test.yml`，镜像 digest 与生产同一份）。
- 需要查日志时：容器里前台跑 `./imserver` 的 stdout 就是日志（JSON 行）；`docker compose ... logs` 只在后台起时才有。
- **如果 `docker compose ... run` 卡在「构建镜像」几分钟不动**（本机 BuildKit 偶发挂起，2026-12-19 实测）：
  先 `docker tag imserver-dev imserver-test-learn-test:latest`（把已有镜像打上 compose 期望的名字，`run` 就不会再 build），
  或者重启 Docker Desktop 后再跑。`docker run --rm ... imserver-dev ...` 不受影响。
- 权威命令 owner 是 [../../standards/dev-commands.md](../../standards/dev-commands.md) 与 `scripts/gates.toml`；本目录只做学习向的复述。

## 四、分册索引

| 批次 | 指导书 | 主题 | 状态 |
|---|---|---|---|
| I00 | [I00-环境与反馈回路.md](I00-环境与反馈回路.md) | Docker 三件套 + 改一行看结果 | 待读 |
| I01 | [I01-启动与配置.md](I01-启动与配置.md) | main、Config、迁移执行器 | 待读 |
| I02 | [I02-存储底座.md](I02-存储底座.md) | 连接池、Stmt、Redis、表结构 | 待读 |
| I03 | [I03-HTTP入口与守卫.md](I03-HTTP入口与守卫.md) | 路由、可信代理、HMAC、Bearer、限流 | 待读 |
| I04 | [I04-令牌与多端会话.md](I04-令牌与多端会话.md) | HS256 JWT、sv/ct、同类互顶 | 待读 |
| I05 | [I05-协议帧与三端契约.md](I05-协议帧与三端契约.md) | frames.h、fixture、唯一序列化入口 | 待读 |
| I06 | [I06-WebSocket连接的一生.md](I06-WebSocket连接的一生.md) | 握手、定时器、发送队列、关闭码 | 待读 |
| I07 | [I07-发消息主链路.md](I07-发消息主链路.md) | seq、幂等、锁会话、重试 | 待读 |
| I08 | [I08-历史会话列表与搜索.md](I08-历史会话列表与搜索.md) | 大 JOIN、keyset 分页、FULLTEXT | 待读 |
| I09 | [I09-已读未读与多端同步.md](I09-已读未读与多端同步.md) | read_seq / peer_read_seq / self_read | 待读 |
| I10 | [I10-撤回删除置顶与输入中.md](I10-撤回删除置顶与输入中.md) | 隐藏表、软删、置顶、typing | 待读 |
| I11 | [I11-关系合规与内部接口.md](I11-关系合规与内部接口.md) | im_pair、黑名单、/internal/*、kick | 待读 |
| I12 | [I12-推送与横切工具.md](I12-推送与横切工具.md) | 离线推送、令牌桶、敏感词、媒体签名 | 待读 |
| I13 | [I13-测试门禁与收尾横扫.md](I13-测试门禁与收尾横扫.md) | 三条门禁、测试写法、全局对账 | 待读 |

> 状态列建议手改成：待读 / 进行中 / 已读（日期）。

## 五、进度表

| 批次 | 状态 | 完成日期 | 笔记 |
|---|---|---|---|
| I00 | 环境已就绪（2026-12-19 实测） | — | |
| I01 | 未开始 | | |
| I02 | 未开始 | | |
| I03 | 未开始 | | |
| I04 | 未开始 | | |
| I05 | 未开始 | | |
| I06 | 未开始 | | |
| I07 | 未开始 | | |
| I08 | 未开始 | | |
| I09 | 未开始 | | |
| I10 | 未开始 | | |
| I11 | 未开始 | | |
| I12 | 未开始 | | |
| I13 | 未开始 | | |
