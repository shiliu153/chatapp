---
状态: 生效中
复核: 每批读完一批后
---

# 后端通读 · 自学指导书（索引）

> 配套总纲：[../backend-reading-path.md](../backend-reading-path.md)（批次总览 + 进度表）
> 想先看全貌： [../full-stack-guide.md](../full-stack-guide.md)（10 周全栈导读，把 App / Web / Django / imserver 串起来）
> 本目录是**逐批指导书**：每一册对应一次学习（1.5–3 小时），可以独立打开、独立完成。
> **2026-12-15 已按当前 `main` 全面复核**：文件清单、行号、命令与结论都已更新（腾讯云 IM 已删、改为自建 imserver）。

---

## 一、这套文档怎么用

1. 打开总纲确认下一批是哪个编号，然后打开本目录对应的那一册。
2. 每册固定六节，**按顺序走**：

   | 节 | 作用 | 能不能跳 |
   |---|---|---|
   | §1 本批目标 | 学完你能回答什么问题 | 不能跳，先知道要去哪 |
   | §2 读前必建概念 | 读代码前需要有的框架认知（不讲会看不懂） | **绝对不能跳** |
   | §3 精读清单 | 文件 + 精确行号 + 每段在干什么 | 主干 |
   | §4 动手实验 | 可复制命令 + 预期输出 + 观察点 | **不能跳**，跳了就变"以为看懂了" |
   | §5 自查题 | 含参考答案，先自己答再看 | 验收用 |
   | §6 卡住时查哪里 | 出问题去哪一册踩坑文档 | 备用 |

3. 每批结束，写一份笔记（模板见总纲第 5 节），勾掉总纲里的 checkbox，并在本文件底部进度表更新一行。

## 二、三条铁律（重述，因为它是成败关键）

1. **只查当前这一个概念**：读到 `select_related` 不认识，就只查它，查完立刻回到原文件。顺着 Django 官方文档跳走是通读失败的头号原因。
2. **每批必须改一行代码**：§4 的实验是"看懂"与"以为看懂"的分界。
3. **不懂就记账**：当场没懂的写进笔记「存疑清单」，攒到 P14 集中清空，不要在一处卡死。

## 三、命令约定

- 所有 `python manage.py ...` 命令的 **cwd 都是 `chatapp/`**（`manage.py` 所在层）。
- Python 解释器用 anaconda 环境 `Django`（实测 Python 3.10.19 + Django 5.2.9）；仓库另有 `chatapp/.venv`（Python 3.13.3 + Django 5.2.19，供 `scripts/verify.sh` 使用），两者别混用：
  ```powershell
  conda activate Django
  ```
- **控制台中文乱码**时，命令前加两行环境变量：
  ```powershell
  $env:PYTHONIOENCODING = 'utf-8'; $env:PYTHONUTF8 = '1'
  ```
- **后端测试永远串行**（两个测试进程会抢同一个测试库），脚本/CI 一律加 `--noinput`。理由与现场见 [P00](P00-环境与反馈回路.md) 与 [../../pitfalls/testing.md](../../pitfalls/testing.md)。
- 需要 worker 时：`python -m celery -A config worker -Q critical,default,notify,bulk -l info --pool=solo`（**`-Q` 四个队列缺一不可**，否则 IM 副作用不消费；要跑 bot 再加 `,bot`）。命令的权威 owner 是 [../../standards/dev-commands.md](../../standards/dev-commands.md)。

## 四、分册索引

| 批次 | 指导书 | 主题 | 状态 |
|---|---|---|---|
| P00 | [P00-环境与反馈回路.md](P00-环境与反馈回路.md) | 三个进程 + 改一行看结果 | 待读 |
| P01 | [P01-请求怎么进门.md](P01-请求怎么进门.md) | 入口、URLconf、WSGI/ASGI | 待读 |
| P02 | [P02-settings逐行.md](P02-settings逐行.md) | 配置驱动的一切 | 待读 |
| P03 | [P03-请求怎么出门.md](P03-请求怎么出门.md) | 中间件、异常契约、错误码 | 待读 |
| P04 | [P04-登录上-发验证码.md](P04-登录上-发验证码.md) | Redis 验证码/PIN、准入名单、限流、503 回滚 | 待读 |
| P05 | [P05-登录下-JWT与单设备.md](P05-登录下-JWT与单设备.md) | JWT、`sv`/`ct` claim、多端会话、refresh 轮换 | 待读 |
| P06 | [P06-资料上-模型与在线状态.md](P06-资料上-模型与在线状态.md) | ORM、迁移、presence 窗口 | 待读 |
| P07 | [P07-资料下-序列化与照片.md](P07-资料下-序列化与照片.md) | Serializer、上传、完善度 | 待读 |
| P08 | [P08-滑卡与配对.md](P08-滑卡与配对.md) | 候选查询、幂等、on_commit | 待读 |
| P09 | [P09-IM抽象层与签名.md](P09-IM抽象层与签名.md) | 自建 imserver 封装、IM token、内部 API HMAC、媒体签名 | 待读 |
| P10 | [P10-Celery异步副作用.md](P10-Celery异步副作用.md) | 五队列、任务重试、worker、关系收敛与对账 | 待读 |
| P11 | [P11-合规与封禁两级.md](P11-合规与封禁两级.md) | 权限类、全局 403 | 待读 |
| P12 | [P12-广场feed.md](P12-广场feed.md) | 分页、点赞、N+1 | 待读 |
| P13 | [P13-运维台ops.md](P13-运维台ops.md) | Django 模板视图、OTP、名单/PIN 管理 | 待读 |
| P14 | [P14-收尾横扫.md](P14-收尾横扫.md) | 文档门禁、全局对账 | 待读 |

> 状态列建议手改成：待读 / 进行中 / 已读（日期）。
