---
状态: 生效中
复核: 每次发版前
---

# 发版与远端 Release

> **约束(2026-11-05 起,强制)**:**版本号一变,远端 Release 必须在下一次发版内同步更新** —— 不是「下次补」,
> 也不是「只发 APK 就够」。版本号、tag、Release 三者指向同一个提交,缺一项即视为发版未完成。
>
> **门禁**:`python scripts/sync_version.py --check` 会读 **`docs/releases.yml`**(发版记录的唯一
> 事实来源)—— 当前 `app/pubspec.yaml` 的版本在里面没有记录、或 `tag` / `Release` 两列不可用,
> 直接退出码 1(CI 的 `contract.yml` 拦截)。本文 §5 的表格是它的**渲染物**,禁止手改。

---

## 1. 什么算「版本更新」

改 `app/pubspec.yaml` 的 `version:`(含构建号 `+N`)即算。典型触发场景:

- 需要重新构建并分发 App 或 Web 的功能 / 修复 / 协议变更;
- 调整强制升级门槛(`MIN_APP_VERSION`)、下载地址(`APP_DOWNLOAD_URL`);
- 数据库迁移或配置变更导致「旧客户端必须升级才能继续用」。

纯服务端、不需要重新分发的改动**不升版本**,也就不需要 Release。

## 2. 版本号的三处同步(既有规则,不变)

事实来源只有 `app/pubspec.yaml`:

```bash
python scripts/sync_version.py --write    # 以 pubspec 为准写回 app_info.dart 与 web/package.json
python scripts/sync_version.py --check    # CI 用;不一致退出码 1
```

配套的服务器变量:`MIN_APP_VERSION` / `LATEST_APP_VERSION` / `APP_DOWNLOAD_URL`(见 `README.md` §6)。
`MIN_APP_VERSION` 同时卡网页端,只升 App 会让整站被「需要更新后才能继续使用」挡住。

## 3. 发版清单(按顺序执行)

| # | 动作 | 完成标志 |
|---|---|---|
| 1 | 走完发布流程:分支 → PR → CI 全绿 → squash 合并 | 记下**合并后**的 `origin/main` SHA |
| 2 | `python scripts/sync_version.py --write` | `--check` 退出码 0 |
| 3 | 构建 APK(`--dart-define=ERROR_REPORTING=true`)与 Web(`npm run build`) | 产物存在,`python scripts/check_release_apk.py <apk>` 退出码 0,版本号与关于页一致 |
| 4 | 部署:APK 上传到 `/www/wwwroot/chatapp-web/chatapp-<版本>.apk`,更新 `.env` 三个变量,重启 web;`dist` 覆盖 | 重启后 `/app/config` 返回新 `latest_version` |
| 5 | 打 tag 并推送:`git tag -a v<版本> -m "<一句话主题>" <步骤 1 的 SHA>` + `git push origin v<版本>` | `git ls-remote --tags origin` 能看到 |
| 6 | **建 / 更新 Release**(§4) | Release 页面可见,附件可下载 |
| 7 | 在 `docs/releases.yml` 加一条记录(版本 / 日期 / tag / Release / SHA / APK),再 `python scripts/releases.py --render` | `sync_version.py --check` 与 `releases.py --check` 都退出码 0 |
| 8 | 生产冒烟:`/api/v1/app/config` 版本正确、APK 下载 206、`/health` 与 `/readyz` 200 | 无 5xx |

> 步骤 5 的 tag **必须指向步骤 1 的合并 SHA**,不要指向本地未合并提交 —— 与「部署只认 `origin/main` 的 SHA」同一条纪律。
> **注意版本号本身也是一次改动**:`sync_version.py --write` 只改工作区、不提交;所以正确顺序是
> 「改版本号 → 提交 → 开 PR → 合并 → tag 指向**这次**合并后的 SHA」。`release_prep.py` 打印的
> tag 命令里用的是占位符,不是准备时的 HEAD(它还不含本次版本号)。
>
> **步骤 4 部署之前先跑部署闸门**(2026-11-12 起):
>
> ```bash
> python scripts/deploy_gate.py            # 校验目标 SHA ∈ origin/main 且这次改动必跑的轨全绿
> ```
>
> 2026-11-11 的 1.0.13 就是在默认分支 web 轨已经红着的情况下完成上线的 —— 纪律没有机械执行 = 没有纪律。
>
> **步骤 3 构建完先跑这条命令**(2026-11-24 起):
>
> ```bash
> python scripts/check_release_apk.py app/build/app/outputs/flutter-apk/app-release.apk
> ```
>
> 十秒内做完三项体检,**退出码 0 才算步骤 3 完成**:
>
> 1. 包里声明了 `android.permission.INTERNET` —— Flutter 模板只在 `debug/`、`profile/` 的清单里
>    声明它,release 构建不合并;缺了整包没网,现象是登录页「网络不给力」而服务端 0 请求
>    (1.0.1–1.0.14 全部踩过);
> 2. 内嵌 `API_BASE` 是生产基址 `https://chat.shiliu153.cn/api/v1`,且包里没有 `127.0.0.1` /
>    `10.0.2.2` / 任何裸 IP —— `API_BASE` 走编译期 `--dart-define`,裸跑 `flutter build apk`
>    会落回 `http://127.0.0.1:8000/api/v1`;
> 3. `versionName` 等于 `app/pubspec.yaml` 的版本名(忽略 `+build`)。
>
> 缺 `aapt2` 时它**不静默通过**(退出码 2):用 `--aapt2` 指过去,或设 `ANDROID_HOME`。
> 三项各自对应的事故与判据见 [`docs/pitfalls/android-emulator.md`](../pitfalls/android-emulator.md)。
>
> **为什么「真实 APK 体检」不进 `contract` 组**(2026-11-28 定):只有**离线自测**
> (`contract-release-apk-check-selftest`)进了机械门禁;真跑一次要 Android SDK 的 `aapt2`,
> 而 CI 的 `contract` 轨没装它,加进去只会把每个 PR 都判红(或逼着别人给它开豁免)。
> 所以真跑留在上面这一步 —— 它守的是「发出去的包」,天然只发生在发版时。
> 打包机上一次手跑的成本是十秒,值。
> **`deploy_gate.py` 被无关的定时 Dependabot check 挡下时(2026-12-23 1.0.26 实遇)**:
> Dependabot 的版本更新是 scheduled dynamic workflow,会在当时的 `main` HEAD 上挂 check;它一旦失败
> (如 `npm_and_yarn in /web for domutils - Update` 的 updater error),那条 `failure` 就留在该 SHA 上且
> **不能重跑**(`rerun` API 返回 403),`deploy_gate.py` 的「任何一条 check 都不能红」会因此拒绝这个 SHA ——
> 即使本次改动的必跑轨全绿。正确做法不是 `--offline` 绕过:确认必跑轨(contract / backend / web…)全绿后,
> 推一个**不碰依赖清单**的 docs-only 提交把 `main` 推进到新 SHA(新 SHA 不会带那条定时 check),
> 对新 SHA 重跑闸门再部署;tag 指向的版本号提交仍在该 SHA 的历史里。

### 3.1 步骤 2 之前先跑一条命令(2026-11-09 起)

```bash
python scripts/release_prep.py --version <版本> --topic "<一句话主题>" --dry-run   # 先看计划
python scripts/release_prep.py --version <版本> --topic "<一句话主题>"            # 真改
```

它把**上表步骤 2 / 5 / 6 / 7 的机械部分**收进一条命令:前置闸门(干净工作区 + 默认分支 `main` + `HEAD == origin/main`)
→ 写三处版本号(构建号自增)→ 跑 `sync_version` 门禁 → 按 `feat` / `fix` / 运维把上个 tag 以来的提交
分类成 `notes` 草稿(`.release-notes/v<版本>.md`,已 gitignore)→ **打印**打 tag / `create_release.py` /
`docs/releases.yml` 待填记录的命令。

**它绝不执行**打 tag、建 Release、部署、构建 —— 这四件仍由人做。自测见 `scripts/test_release_prep.py`(进 `contract` 轨)。

### 3.2 四个发版脚本的职责边界(2026-11-14 治理第 5 节)

四个脚本共用 `scripts/lib/{repo,version,docs,artifacts}.py`;这张表是它们**分工的唯一说明**
(以前是四个孤岛,`release_prep` 还隐式 import `sync_version`,见 `sources-of-truth.md` §4 C7)。
「对应步骤」指 §3 上表的 8 步。

| 脚本 | 负责哪几步 | 写哪些文件 | 联网 | 退出码语义 |
|---|---|---|---|---|
| `scripts/sync_version.py` | 步骤 2 的**校验**;步骤 7 的**校验**(当前版本在 `docs/releases.yml` 里有记录、`tag` 含 `v<版本>`、`Release` 非空) | `--write` 时写 `app/lib/core/app_info.dart`、`web/package.json`(**不写** `pubspec.yaml`) | 否 | 0 一致 / 已写回;1 不一致或发版记录缺失 |
| `scripts/release_prep.py` | 步骤 2 的**执行**(三处版本号,构建号自增);步骤 5/6/7 的**命令草稿**(打印,不执行);步骤 1 的前置闸门(干净工作区 + 默认分支 + `HEAD == origin/main`) | `app/pubspec.yaml`、`app/lib/core/app_info.dart`、`web/package.json`、`.release-notes/v<版本>.md` | 否(只跑本地 `git`) | 0 准备完成 / 1 前置闸门不过 / 2 写完版本号后门禁仍不过 |
| `scripts/create_release.py` | 步骤 6(**唯一**建 / 更新 Release 与传附件的入口;先查 tag 存在,再幂等 PATCH / POST,同名附件先删后传) | 远端 Release 与附件(**不改本地文件**) | **是**(GitHub REST) | 0 成功 / 1 失败(含 tag 不存在) |
| `scripts/deploy_gate.py` | 步骤 4 **之前**的部署闸门:目标 SHA ∈ `origin/<默认分支>`,且**这次改动必跑的轨**全绿(必跑集合由 `scripts/ci-scope.sh` 按改动面派生,`contract` 恒必跑;必跑轨被跳过 / 缺失 / 红都不通过,拿不到改动面按最严口径) | 无(只读) | **是**(查 compare 与 check-runs;`--offline` 只做 git 侧) | 0 通过 / 1 不通过 / 2 用法或环境错误 |

补充三条:

- **`releases.py` 不在「四个发版脚本」里**,但它是 §5 渲染物的唯一写入口:
  `--check` 退出码 0 一致 / 1 不一致 / 2 判不出来(YAML 语法错、字段拼错、标记缺失)。
- **共用层**:`lib/repo.py`(仓库名 / token 文件 / API 基址 / token 解析)、`lib/version.py`
  (三处版本号的读 / 写 / 比对)、`lib/docs.py`(发版记录解析 / 渲染 / 校验)、
  `lib/artifacts.py`(「生成物 == HEAD」的比对语义)。四个脚本 + `apply_ruleset` 的
  GitHub 常量都从这里来,**不再各抄一份**。
- **`create_release.py` 没有单测**(第 5 节拍板:验收里明确排除并写理由)—— 它是四个脚本里
  唯一有外部副作用的,可测面几乎全是 `urllib` 胶水,而真风险在副作用顺序;现状登记在
  `sources-of-truth.md` §7,不在这里悄悄消失。

## 4. Release 规范

| 项 | 规则 |
|---|---|
| tag | `v<版本名>`,如 `v1.0.4`;**附注 tag**(`-a`),消息写本期主题 |
| title | `v<版本> — <一句话主题>`,如 `v1.0.4 — 游标分页` |
| notes 结构 | 新增 / 变更 / 修复 / 运维注意(含 `MIN_APP_VERSION` 是否变动)/ 验证命令;不写营销文案 |
| 附件 | 签名 APK,重命名为 `chatapp-<版本>.apk`;`app-release.apk.sha1` 的内容抄进 notes |
| 不挂的 | Web `dist`(由服务器直出,不进 Release)、任何含密钥的文件 |
| 既有 Release | 说明写错用 `gh release edit`;补附件用 `gh release upload`(覆盖加 `--clobber`) |

```bash
# 推荐:gh CLI
gh release create v1.0.4 \
  --title "v1.0.4 — 游标分页" \
  --notes-file /tmp/notes-1.0.4.md \
  app/build/app/outputs/flutter-apk/app-release.apk#chatapp-1.0.4.apk

# 无 gh 时:REST 回退(需要具 repo 权限的 token)
curl -sS -X POST https://api.github.com/repos/shiliu153/chatapp/releases \
  -H "Authorization: Bearer $GITHUB_TOKEN" \
  -d @release.json          # {tag_name, name, body, draft:false}
# 附件另走 POST .../releases/{id}/assets?name=chatapp-1.0.4.apk(二进制上传,Content-Type: application/vnd.android.package-archive)

# 纯网页:Releases → Draft a new release → 选择已推送的 tag → 粘贴 notes → 上传 APK
```

## 5. 发版记录(渲染物;owner = `docs/releases.yml`)

> **本节的表格由 `scripts/releases.py` 渲染,禁止手改** —— 改 `docs/releases.yml` 后跑
> `python scripts/releases.py --render`;owner 与校验口径见
> [sources-of-truth §2.2](../standards/sources-of-truth.md)。
>
> 新增版本时**先在 `docs/releases.yml` 加一条,再发版**。`tag` 字段必须写成 `v<版本>`;
> `release` 字段必须非空 —— 尚未建好时写「待建」并注明原因,建好后改成链接。

<!-- BEGIN generated:release-records -->
| 版本 | 日期 | tag | Release | 上线 SHA | APK |
|---|---|---|---|---|---|
| 1.0.1 | 2026-10-28 | — | 无(规则生效前发版) | — | `chatapp-1.0.1.apk` |
| 1.0.2 | 2026-11-01 | — | 无(规则生效前发版) | — | `chatapp-1.0.2.apk` |
| 1.0.3 | 2026-11-04 | — | 无(规则生效前发版) | `56f3f5b` | `chatapp-1.0.3.apk` |
| 1.0.4 | 2026-11-04 | `v1.0.4` | 历史遗留:APK 构建产物已不可得,不补建(发版规则从 1.0.5 起真正执行) | `ae7099f` | `chatapp-1.0.4.apk` |
| 1.0.5 | 2026-11-05 | `v1.0.5` | [v1.0.5 — 暗黑模式](https://github.com/shiliu153/chatapp/releases/tag/v1.0.5)(附件 `chatapp-1.0.5.apk`) | `3390ab5` | `chatapp-1.0.5.apk` |
| 1.0.6 | 2026-11-06 | `v1.0.6` | [v1.0.6 — 共同点破冰](https://github.com/shiliu153/chatapp/releases/tag/v1.0.6)(附件 `chatapp-1.0.6.apk`) | `605ad81` | `chatapp-1.0.6.apk` |
| 1.0.7 | 2026-11-06 | `v1.0.7` | [v1.0.7 — 站内通知中心](https://github.com/shiliu153/chatapp/releases/tag/v1.0.7)(附件 `chatapp-1.0.7.apk`,60,295,070 字节) | `2bf9d1a` | `chatapp-1.0.7.apk` |
| 1.0.8 | 2026-11-07 | `v1.0.8` | [v1.0.8 — 二级页顶栏修复](https://github.com/shiliu153/chatapp/releases/tag/v1.0.8)(附件 `chatapp-1.0.8.apk`,60,295,070 字节) | `9879d68` | `chatapp-1.0.8.apk` |
| 1.0.9 | 2026-11-07 | `v1.0.9` | [v1.0.9 — 广场关注 + 关注流](https://github.com/shiliu153/chatapp/releases/tag/v1.0.9)(附件 `chatapp-1.0.9.apk`,60,295,070 字节) | `2d32d80` | `chatapp-1.0.9.apk` |
| 1.0.10 | 2026-11-07 | `v1.0.10` | [v1.0.10 — 聊天贴纸](https://github.com/shiliu153/chatapp/releases/tag/v1.0.10)(附件 `chatapp-1.0.10.apk`,60,603,778 字节,SHA-1 `4b27def409caf26e7ea6ce69bd8bfbc926f2a8ba`) | `892b2b2` | `chatapp-1.0.10.apk` |
| 1.0.11 | 2026-11-09 | `v1.0.11` | [v1.0.11 — 多端在线 + 输入中状态/引用回复](https://github.com/shiliu153/chatapp/releases/tag/v1.0.11)(附件 `chatapp-1.0.11.apk`,60,767,474 字节,SHA-1 `c8790b2c93a22287c63b26ef4a825596243cc136`) | `919a63a` | `chatapp-1.0.11.apk` |
| 1.0.12 | 2026-11-09 | `v1.0.12` | [v1.0.12 — 设备管理 / 会话管理 / 滑卡增强 / 使用报告 / 聊天敏感词](https://github.com/shiliu153/chatapp/releases/tag/v1.0.12)(附件 `chatapp-1.0.12.apk`,60,899,154 字节,SHA-1 `e389eaf80f117c1810de95cba226ae38d4460bee`) | `abc6889` | `chatapp-1.0.12.apk` |
| 1.0.13 | 2026-11-11 | `v1.0.13` | [v1.0.13 — R–W 六批（语音介绍 / 筛选精选 / 广场收藏 / 运营看板 / 聊天打磨）](https://github.com/shiliu153/chatapp/releases/tag/v1.0.13)(附件 `chatapp-1.0.13.apk`,61,505,970 字节,SHA-1 `94f80d55f0d7f7ceb58cbcc2816c9760ae0b7691`) | `e7456f6` | `chatapp-1.0.13.apk` |
| 1.0.14 | 2026-11-23 | `v1.0.14` | [v1.0.14 — 第五轮安全整改与发版工程收口](https://github.com/shiliu153/chatapp/releases/tag/v1.0.14)(附件 `chatapp-1.0.14.apk`,61,538,738 字节,SHA-1 `058640b31f6c330b30e633beb11b5e76a1c597de`) | `a98a4ce` | `chatapp-1.0.14.apk` |
| 1.0.15 | 2026-11-24 | `v1.0.15` | [v1.0.15 — 修复 release 包无网络(补 INTERNET 权限)](https://github.com/shiliu153/chatapp/releases/tag/v1.0.15)(附件 `chatapp-1.0.15.apk`,61,720,000 字节,SHA-1 `af63c9844157b74dbf3c7a3b9b1309c736522535`) | `4589436` | `chatapp-1.0.15.apk` |
| 1.0.16 | 2026-12-10 | `v1.0.16` | [v1.0.16 — 余烬 Ember 全端迁移 + 感情 bot 上线](https://github.com/shiliu153/chatapp/releases/tag/v1.0.16)(附件 `chatapp-1.0.16.apk`,62,335,565 字节,SHA-1 `b70d24675fd3c0ccdcca44a9e630efb45cdcf8ea`) | `81e2b1d` | `chatapp-1.0.16.apk` |
| 1.0.17 | 2026-12-16 | `v1.0.17` | [v1.0.17 — PIN 登录、二维码加好友与 App 新功能批次](https://github.com/shiliu153/chatapp/releases/tag/v1.0.17)(附件 `chatapp-1.0.17.apk`,79,253,776 字节,SHA-1 `e023dbb90fed3252f421106d9c240ef48bdab8ae`) | `32abd1f7` | `chatapp-1.0.17.apk` |
| 1.0.18 | 2026-12-17 | `v1.0.18` | [v1.0.18 — 好巧 / HeyChance 品牌更名与新 App 图标](https://github.com/shiliu153/chatapp/releases/tag/v1.0.18)(附件 `chatapp-1.0.18.apk`,79,283,672 字节,SHA-1 `db634cbf399ff4b8e97fad10c4b4252be64c8e5f`) | `73662dc1` | `chatapp-1.0.18.apk` |
| 1.0.19 | 2026-12-17 | `v1.0.19` | [v1.0.19 — 对话未读修复与消息气泡对齐](https://github.com/shiliu153/chatapp/releases/tag/v1.0.19)(附件 `chatapp-1.0.19.apk`,79,283,672 字节,SHA-1 `1317007b51a035dac0635c53e2275e778e6bd3cb`) | `1e6e7bb7` | `chatapp-1.0.19.apk` |
| 1.0.20 | 2026-12-18 | `v1.0.20` | [v1.0.20 — 对话未读修复与消息气泡对齐](https://github.com/shiliu153/chatapp/releases/tag/v1.0.20)(附件 `chatapp-1.0.20.apk`,79,283,672 字节,SHA-1 `be995b76219cb4a37f2f590a5ae84560c0f8268e`) | `a166310b` | `chatapp-1.0.20.apk` |
| 1.0.21 | 2026-12-18 | `v1.0.21` | [v1.0.21 — 底栏图标超出胶囊修复](https://github.com/shiliu153/chatapp/releases/tag/v1.0.21)(附件 `chatapp-1.0.21.apk`,79,283,672 字节,SHA-1 `d8c9abe0042ec99028e481f0fdf50c5e84023334`) | `e11cb571` | `chatapp-1.0.21.apk` |
| 1.0.22 | 2026-12-19 | `v1.0.22` | [v1.0.22 — App 界面图标统一替换为 MingCute](https://github.com/shiliu153/chatapp/releases/tag/v1.0.22)(附件 `chatapp-1.0.22.apk`,79,215,288 字节,SHA-1 `3572d58dc961eb3ff4a68bd15aa409349d4a8150`) | `34c84c2a` | `chatapp-1.0.22.apk` |
| 1.0.23 | 2026-12-22 | `v1.0.23` | [v1.0.23 — App 走查修复：滑卡保底高度、点赞数贴图标、菜单图标、聊天输入框 44、已读居中](https://github.com/shiliu153/chatapp/releases/tag/v1.0.23)(附件 `chatapp-1.0.23.apk`,79,215,288 字节,SHA-1 `43d2d6cc7878d821e1e239dad4ebb96d8aa610ce`) | `7ff2dac2` | `chatapp-1.0.23.apk` |
| 1.0.24 | 2026-12-23 | `v1.0.24` | [v1.0.24 — 遇见页筛选入口与右侧入口同一行齐平](https://github.com/shiliu153/chatapp/releases/tag/v1.0.24)(附件 `chatapp-1.0.24.apk`,79,215,288 字节,SHA-1 `3e80f1aa241d42fe89361230390c08c5634aa979`) | `1c427a29` | `chatapp-1.0.24.apk` |
| 1.0.25 | 2026-12-23 | `v1.0.25` | [v1.0.25 — 聊天输入框聚焦光晕修复与换号缓存清理](https://github.com/shiliu153/chatapp/releases/tag/v1.0.25)(附件 `chatapp-1.0.25.apk`,79,215,288 字节,SHA-1 `7001a0c60cdb9db413ba5c059d23b3eb78e50558`) | `c6ef20e6` | `chatapp-1.0.25.apk` |
| 1.0.26 | 2026-12-23 | `v1.0.26` | [v1.0.26 — 聊天输入框聚焦光晕贴合与消息气泡限宽](https://github.com/shiliu153/chatapp/releases/tag/v1.0.26)(附件 `chatapp-1.0.26.apk`,79,280,824 字节,SHA-1 `ca56e94229716e36b882236243618d44ecacfea3`) | `938fcacc` | `chatapp-1.0.26.apk` |
| 1.0.27 | 2026-12-23 | `v1.0.27` | [v1.0.27 — App 已读回执实时更新](https://github.com/shiliu153/chatapp/releases/tag/v1.0.27)(附件 `chatapp-1.0.27.apk`,79,280,824 字节,SHA-1 `504fc29f294caa0500fba8949beb9699b7f930a4`) | `f37e4800` | `chatapp-1.0.27.apk` |
| 1.0.28 | 2026-12-23 | `v1.0.28` | [v1.0.28 — 启动页品牌标识换好巧图标](https://github.com/shiliu153/chatapp/releases/tag/v1.0.28)(附件 `chatapp-1.0.28.apk`,79,330,825 字节,SHA-1 `0bdb3a48420cbacd0a3f17cc3d17ea3dac380a9d`) | `a03c405b` | `chatapp-1.0.28.apk` |
| 1.0.29 | 2026-12-24 | — | 未发布:版本号已合(#1002),但 tag / Release / APK 未建,改动并入 1.0.30 一起上线 | — | — |
| 1.0.30 | 2026-12-24 | `v1.0.30` | [v1.0.30 — 配对动效去聊天修复](https://github.com/shiliu153/chatapp/releases/tag/v1.0.30)(附件 `chatapp-1.0.30.apk`,79,330,825 字节,SHA-1 `c99260ff194c30b1fff1127cd425ae22a2b6d347`) | `2221082a` | `chatapp-1.0.30.apk` |
| 1.0.31 | 2026-12-27 | `v1.0.31` | [v1.0.31 — AI 搭子 MCP 授权与统一评测题库](https://github.com/shiliu153/chatapp/releases/tag/v1.0.31)(附件 `chatapp-1.0.31.apk`,79,412,745 字节,SHA-1 `7347c461fafd86682f1e74c58fe44f147613d12d`) | `4e18cc25` | `chatapp-1.0.31.apk` |
| 1.0.32 | 2026-12-28 | `v1.0.32` | [v1.0.32 — 搭子工具注册表与 MCP 去授权](https://github.com/shiliu153/chatapp/releases/tag/v1.0.32)(附件 `chatapp-1.0.32.apk`,79,330,825 字节,SHA-1 `94f1468c6bf67ece3c53d80674d1b7307967c906`) | `ec37f081` | `chatapp-1.0.32.apk` |
| 1.0.33 | 2027-01-02 | `v1.0.33` | [v1.0.33 — 语音通话上线（Web 与 App 互通）](https://github.com/shiliu153/chatapp/releases/tag/v1.0.33)(附件 `chatapp-1.0.33.apk`) | — | `chatapp-1.0.33.apk` |
<!-- END generated:release-records -->

## 6. v1.0.4 的历史说明(不补建)

2026-11-12 决定:**1.0.4 的 Release 不补建**。理由:该版本的 APK 构建产物已不可得
(本机现在只有 1.0.13 的 `app-release.apk`),而发版规范要求附件必须是**该版本**的签名
APK;建一个没有附件的 Release,反而会让「版本号 / tag / Release / APK 四者对齐」这条
纪律在历史上留下一个例外。

1.0.4 的 tag(`v1.0.4` → `ae7099f`,即 D-1 上线所用提交)保留,§5 记录表标注
「历史遗留」。发版规则从 **1.0.5** 起真正执行(1.0.5 起的每一行都有 Release 链接与附件)。

以下材料保留作为历史记录,**不再执行**。

**tag / 目标提交**

```
v1.0.4  →  ae7099f241afbce60a09d9b8d1af397348dc39e7
          chore(release): 版本号 1.0.4(游标分页随包发布)(#51)
```

**标题**:`v1.0.4 — 游标分页`

**notes 草稿**(`--notes-file` 用)

```markdown
## 变更

- 列表接口改用 cursor/keyset 分页替代 offset:请求带 `?before=<不透明游标>`,
  响应返回 `count / next_cursor / has_more / results`;排序键带主键兜底,翻页期间有新数据插入
  也不会重复或漏读,深翻页耗时与页深无关。
- 覆盖 5 个接口:`GET /posts`、`GET /posts/mine`、`GET /matches`、`GET /discovery/likes`、`GET /discovery/visits`。
- `offset` 参数保留为兼容分支:带 `offset` 且不带 `before` 时仍返回旧的 `count/next/previous/results` 形状,
  老客户端不会在翻页时卡住;新代码一律走游标。
- App 与 Web 双端适配:响应带 `next_cursor` 就顺着游标翻,否则退回 offset。

## 运维注意

- 本次**无数据库迁移**;后端为 `ae7099f`(PR #51),Web `dist` 已覆盖。
- `LATEST_APP_VERSION` = 1.0.4、`APP_DOWNLOAD_URL` 指向本包;**`MIN_APP_VERSION` 保持 1.0.1**,
  老客户端不被挡。
- 部署回滚点:代码 `a08599b`、`.env.bak.20261104-2041-104`、旧 dist 备份
  `/www/backup/chatapp-web-dist-20261104-2032-preD1.tar.gz`。

## 验证

- `GET /api/v1/app/config` → `latest_version=1.0.4`
- 游标翻页第 2 页与第 1 页零重叠;`offset` 老路径响应形状不变;非法游标返回 `400` + 统一错误信封

## 附件校验

`app-release.apk` → `chatapp-1.0.4.apk`,72.3 MB
SHA-1 `3c397b97fd6cd003c6ab5c7998b15f6695bc90a5`
```

**附件**:`app/build/app/outputs/flutter-apk/app-release.apk`(72.3 MB,2026-11-04 20:38 构建)

**创建命令**

```bash
# 有 gh 时(在仓库根目录)
gh release create v1.0.4 \
  --title "v1.0.4 — 游标分页" \
  --notes-file /tmp/notes-1.0.4.md \
  app/build/app/outputs/flutter-apk/app-release.apk#chatapp-1.0.4.apk
```

建好后把 §5 表里 1.0.4 行的 `Release` 列改成 Release 链接。

## 6.1 v1.0.5 的发版材料(已发布,留档备查)

**状态:已发布。** tag `v1.0.5` 已推送;Release 对象 2026-11-05 23:36 通过 GitHub REST
(`POST /repos/shiliu153/chatapp/releases` + `uploads.github.com/.../assets`)创建并上传附件
—— 本机没有 `gh` CLI,但 GitHub MCP 配了带 `repo` 权限的 PAT,直接走 REST 即可
(该 PAT 的 toolsets 里没有 release 工具,所以不是「MCP 做不了」而是「没暴露工具」)。

以下为当时使用的标题与 notes,留档便于以后核对。

**tag / 目标提交**

```
v1.0.5  →  3390ab5551f55984d540a4eeb42a1cf004dc2063
          feat(app,web): 暗黑模式(批次 F)+ 禁用裸色值硬门禁 + 版本 1.0.5 (#79)
```

**标题**:`v1.0.5 — 暗黑模式`

**notes 草稿**(`--notes-file` 用)

```markdown
## 新增

- App 与 Web 双端支持「跟随系统 / 浅色 / 深色」三态外观,选择落本地,重启后保留。
- App 设置页新增「外观」卡(三态分段控件);Web 设置页同步新增。

## 变更

- App 取色全量迁移到 `HeartColors`(ThemeExtension,14 个语义色):68 个文件 301 处,
  暗色下中性色阶与语义色换值,**品牌色 #FF2C55 不变**(心跳渐变仍是视觉锚点)。
- 渐变(心跳 / 系统 / 完成度环)改为主题感知,暗色下 `heartOrange` 由 #FF7A45 提亮到 #FF8A5B。
- Web `tokens.css` 新增 `[data-theme='dark']` 覆盖块,页面零改动(一直只用 CSS 变量)。

## 修复

- 无。

## 运维注意

- 本次**无后端改动、无数据库迁移**;后端 SHA 不变,只需覆盖 Web `dist` 并分发新 APK。
- `LATEST_APP_VERSION` = 1.0.5、`APP_DOWNLOAD_URL` 指向本包;**`MIN_APP_VERSION` 保持 1.0.1**,
  老客户端不被挡。
- 回滚点:代码回 `3a71568`(本版之前)、旧 `dist` 备份、`.env` 备份。

## 验证

- App:`flutter analyze` 零告警 + `flutter test` **485 绿**。
- Web:`vue-tsc` + `eslint --max-warnings 0` 零告警 + `vitest` **420 绿**
  (覆盖率 85.58 / 78.07 / 80.34 / 88.09)。
- 后端:`manage.py test` **791 OK**;`python scripts/sync_version.py --check` 绿。
- 零裸色值:两条硬门禁(App `no_raw_colors_test.dart`、Web `no-raw-color.spec.ts`)
  均验证过「故意注入违规 → 变红」;暗色回归 24 条用例逐页断言不出现浅色面。

## 附件校验

`app-release.apk` → `chatapp-1.0.5.apk`,57.4 MB
SHA-1 `ba136f38aaf3152b10595a7f74c5e84cca83fdf8`
```

**附件**:`app/build/app/outputs/flutter-apk/app-release.apk`(57.4 MB,2026-11-05 22:5x 构建)

**创建命令**

```bash
gh release create v1.0.5 \
  --title "v1.0.5 — 暗黑模式" \
  --notes-file /tmp/notes-1.0.5.md \
  app/build/app/outputs/flutter-apk/app-release.apk#chatapp-1.0.5.apk
```

建好后把 §5 表里 1.0.5 行的 `Release` 列改成 Release 链接。

### 1.0.5 上线实况(2026-11-05 23:17–23:26)

| 项 | 结果 |
|---|---|
| 代码 SHA | `3390ab5`(PR #79 squash 合并提交,`v1.0.5` 指向它) |
| 后端 | **未变更**,仍是 `3f2d73d0` —— 批次 F 零后端改动、零迁移,不做无谓重启 |
| Web `dist` | 已覆盖 `/www/wwwroot/chatapp-web`(index.html + 91 个 assets;新 CSS 含 `[data-theme=dark]` 块,`--color-bg-page` 两套值 `#f6f7fb` / `#0e1015` 均在) |
| APK | `chatapp-1.0.5.apk` 58 MB,SHA-1 `ba136f38aaf3152b10595a7f74c5e84cca83fdf8`(与本地构建逐字节一致) |
| `.env` | `LATEST_APP_VERSION=1.0.5`、`APP_DOWNLOAD_URL=…/chatapp-1.0.5.apk`;**`MIN_APP_VERSION` 保持 1.0.1** |
| 重启 | `supervisorctl restart "chatapp-web:*"`(宝塔 supervisor 的程序名是 `组:实例` 形式,直接写 `chatapp-web` 会报 no such process);celery 未重启 |
| 验证 | `/api/v1/app/config` → `latest_version=1.0.5`、`download_url` 指向新包、`min_app_version=1.0.1`;`/health` 200、`/readyz` 200;APK Range 请求 206;`/` 200(新构建) |
| 回滚点 | 代码 `3a71568`;`.env` `/www/backup/chatapp-env-20261105-2325.bak`;旧 dist `/www/backup/chatapp-web-dist-20261105-2325-pre105.tar.gz` |

> 注:批次 F 的前端产物与 APK 才是本次交付物,后端 SHA 落后于 `origin/master` 属预期
> (后端在 C-1 之后没有必须随本版上线的改动)。下次有后端改动时再按 §3 走完整部署。


## 6.2 v1.0.6 的发版材料(批次 G · 共同点破冰)

**状态:已发布(2026-11-06 12:05–12:13 上线)。**

- 合并:PR #83 squash 合并 → `ba24f93`(功能提交);随后 docs PR #84 → `605ad81`;
  **上线用的就是 `605ad81`**(`origin/master` HEAD,后端代码与 `ba24f93` 相同);
- tag:`v1.0.6` → `ba24f93c4bd6ce905d39f043a52e1e7134533eb2`(附注 tag,指向合并 SHA);
- Release:2026-11-06 通过 GitHub REST(`POST /repos/shiliu153/chatapp/releases`
  + `uploads.github.com/.../assets`)创建,附件 `chatapp-1.0.6.apk`;
- APK:57.4 MB,SHA-1 `8d6353147abb6088c245d40df64a7a7825774cf9`(本机 `flutter build apk --release`
  从 `ba24f93` 构建,带 `ERROR_REPORTING=true`)。

### 1.0.6 上线实况(2026-11-06 12:05–12:13)

| 项 | 结果 |
|---|---|
| 代码 SHA | `605ad81`(`origin/master` HEAD;服务器 `git rev-parse HEAD` 一致) |
| 后端 | `git reset --hard 605ad81` → `pip install -r requirements.txt`(无新依赖)→ `migrate`(**无迁移**)→ `collectstatic`(156 未变)→ 重启 `chatapp-web:*` 与 `chatapp-celery:*` |
| Web `dist` | 本地 `npm run build` 打包上传覆盖 `/www/wwwroot/chatapp-web`(index.html 646 B,新 `index-D31iNva9.js` / `index-DMJDpefF.css`,新增 chunk `MatchMoment-DMMF1Gp8.js` 内含两套破冰文案) |
| APK | `chatapp-1.0.6.apk` 60,196,766 B,SHA-1 `8d6353147abb6088c245d40df64a7a7825774cf9`(与 Release 附件同源,服务器 `sha1sum` 一致) |
| `.env` | `LATEST_APP_VERSION=1.0.6`、`APP_DOWNLOAD_URL=…/chatapp-1.0.6.apk`;**`MIN_APP_VERSION` 保持 1.0.1** |
| 重启 | 面板 supervisor 程序名是 `组:实例` 形式:`/www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`(直接写 `chatapp-web` 会报 no such process);`supervisorctl` 不在 PATH 里 |
| imserver | **未动**(本批零 IM 改动);`/internal/healthz` 与 `/internal/readyz` 均 200 |
| 验证 | `/api/v1/app/config` → `latest_version=1.0.6`、`download_url` 指向新包、`min_app_version=1.0.1`;`/health` `/readyz` `/api/v1/health` 200;`/` 200(新构建);`/assets/index-D31iNva9.js` 200;APK Range 请求 206;线上代码实测 `GET /matches` 与 `GET /users/{id}` 均返回 `shared_tags`(样例:`[{"id":1,"name":"运动"},{"id":3,"name":"电影"}]`) |
| 回滚点 | 后端 `3f2d73d0`;`.env` `/www/backup/chatapp-env-20261106-1205.bak`(改动前另存 `…-1208-pre106env.bak`);旧 dist `/www/backup/chatapp-web-dist-20261106-1205-pre106.tar.gz`;汇总见 `/www/backup/chatapp-rollback-1.0.6.txt` |

以下为创建 Release 时使用的标题与 notes,留档便于以后核对。

**标题**:`v1.0.6 — 共同点破冰`

**notes 草稿**

```markdown
## 变更

- 配对那一刻告诉双方「你们都喜欢什么」,提高开口率。**只在配对那一刻展示**:
  App 配对动效、Web 配对弹窗、Web 配对列表卡片;聊天页不做提示(计划 §2.2 的范围收敛)。
- 后端新增 `shared_tags`(共同标签 = 对方标签 ∩ 我的标签):
  - `GET /api/v1/users/{id}` 新增字段;
  - `GET /api/v1/matches` 每项新增字段,**整页一次批量求交**,不随配对条数增加查询;
  - `POST /api/v1/discovery/swipe` 配对成功时直接带回 —— 客户端因此**不必**再拉一次对方资料
    (那会被记成一次访客访问,语义污染)。
- 破冰文案是**纯客户端模板**(不调外部服务、不引 LLM):有交集 → 「你们都喜欢 X、Y,不如从这儿聊起?」;
  无交集但同城 → 「你们都在 X」;都不满足则整行不展示(不提性别)。
- Web 配对列表卡片展示最多 2 个共同标签 chip。

## 运维注意

- **后端有改动**(序列化器 + 两个视图),需按 §3 部署后端;**无迁移**。
- Web `dist` 需重新构建部署;APK 需重新打包上传。
- `.env` 只改 `LATEST_APP_VERSION=1.0.6` 与 `APP_DOWNLOAD_URL`;**`MIN_APP_VERSION` 保持不动**
  (老客户端不被挡)。
- 查询预算门禁未放宽:`matches` 仍是 ≤ 9 条 SQL,实测新增 1 条。

## 验证

- 后端:`manage.py test` **799 OK**;`spectacular --validate` 零 warning;
  `test_schema_contract` / `ApiDocsCoverageTests` 绿;`comment_coverage` 无缺口。
- App:`flutter analyze` 零告警 + `flutter test` **495 绿**。
- Web:`vue-tsc` + `eslint --max-warnings 0` 零告警 + `vitest` **432 绿**。
- `python scripts/sync_version.py --check` 绿。
```

**附件**:`app/build/app/outputs/flutter-apk/app-release.apk` → 上传为 `chatapp-1.0.6.apk`

**创建命令**(本机无 `gh`,走 GitHub REST + PAT,与 1.0.5 同法)

```bash
gh release create v1.0.6 \
  --title "v1.0.6 — 共同点破冰" \
  --notes-file /tmp/notes-1.0.6.md \
  app/build/app/outputs/flutter-apk/app-release.apk#chatapp-1.0.6.apk
```

建好后把 §5 表里 1.0.6 行的 `Release` / `上线 SHA` / APK 三列补齐。


## 6.3 v1.0.7 的发版材料(批次 H · 站内通知中心)

- tag:`v1.0.7` → `2bf9d1a5de52b013e24673e6ad9d2678fe991be2`(附注 tag,指向合并 SHA;已推送)
- 附件:`app/build/app/outputs/flutter-apk/app-release.apk` → `chatapp-1.0.7.apk`(57.5 MB)
- Release 标题:`v1.0.7 — 站内通知中心`

**notes 草稿**

```markdown
## 新增

- **站内通知中心**(批次 H):点赞 / 评论 / 回复 / 配对成功 / 举报处理五类事件聚合到一个入口,
  消息页顶栏铃铛 + 未读角标;点开一条标已读并按目标跳转(动态详情 / 与对方聊天),支持「全部已读」。
- 后端新增 3 个接口:`GET /api/v1/notifications`(游标分页)、`GET /api/v1/notifications/unread_count`、
  `POST /api/v1/notifications/read`(按 ids 或 all)。文档见 `docs/api/notifications.md`。
- 通知只保留 90 天(查询侧截断);`notifications_prune` 管理命令回收旧数据(默认 dry-run)。
- 通知偏好新增 `social` 开关(动态被赞 / 被评论 / 被回复),默认开;`GET/PATCH /push/preferences` 响应多一个字段。

## 变更

- IM 灰条**保留不变**:通知是聚合索引,灰条仍是聊天记录里的事实,两者并存。
- 「喜欢我的人 / 谁看过我 / 新粉丝」**不产生**通知(它们已有入口角标与列表页)。

## 修复

- 无。

## 运维注意

- **后端有迁移**:新增 `notifications_inappnotification` 表与 `notificationpreference.social` 列,
  部署时先 `migrate` 再重启 `chatapp-web` / `chatapp-celery`。
- Web `dist` 需重新构建部署;APK 需重新打包上传。
- `.env` 只改 `LATEST_APP_VERSION=1.0.7` 与 `APP_DOWNLOAD_URL`;**`MIN_APP_VERSION` 保持 1.0.1**。

## 验证

- 后端:`manage.py test` 全绿;`spectacular --validate` 零 warning;三处文档门禁绿;`comment_coverage` 无缺口。
- App:`flutter analyze` 零告警 + `flutter test` 全绿。
- Web:`vue-tsc` + `eslint --max-warnings 0` 零告警 + `vitest` 全绿。
- `python scripts/sync_version.py --check` 绿。
```

**创建命令**(2026-11-07 起用脚本,见下「Release 通道」)

```bash
python scripts/create_release.py --version 1.0.7 \
  --title "v1.0.7 — 站内通知中心" \
  --notes-file /tmp/notes-1.0.7.md \
  --apk app/build/app/outputs/flutter-apk/app-release.apk \
  --asset-name chatapp-1.0.7.apk
# 幂等:已有同 tag 就 PATCH 更新 notes;同名附件先删后传
```

**Release 通道(2026-11-07 起)**:本机有 GitHub MCP(`mcp-github`)与它用的同一个 classic PAT
(`repo` 权限,`~/.dsh/github-mcp-token.txt`)。MCP 的工具集里**只有** `get_latest_release` /
`list_releases` / `get_release_by_tag`,**没有** `create_release`,所以 Release 走
`scripts/create_release.py`(标准库 `urllib`,读的就是 MCP 那个 token 文件)。
**不要再写「本机无 `gh`/token,Release 待建」** —— 1.0.7 的 Release 就是这样建出来的:
<https://github.com/shiliu153/chatapp/releases/tag/v1.0.7>。

### 1.0.7 上线实况(2026-11-06 13:19–13:24)

- **回滚点(先记录后动手)**:代码 `605ad81`;`.env` 备份 `/www/backup/chatapp-env-1.0.6-.bak`
  (`cp -a` 保留源 mtime,内容为 1.0.6);旧 Web `dist` 备份
  `/www/backup/chatapp-web-dist-1.0.6-.tar.gz`(347 KB);DB 全量备份
  `/www/backup/chatapp-db-preH-20261106-1320.sql`(601 KB,`--single-transaction`)。
- **部署**:`git fetch && git reset --hard 2bf9d1a`(origin/master 合并 SHA)→
  `migrate --noinput`(唯一一条:`notifications.0002_notificationpreference_social_inappnotification` OK)→
  `collectstatic`(0 复制 / 156 未变)→ `supervisorctl restart chatapp-web:* chatapp-celery:*`
  (两个进程 RUNNING,重启窗口约 10 秒)→ Web `dist` tar 覆盖 `/www/wwwroot/chatapp-web`
  (新 chunk `NotificationsPage-D2AYIKrl.js`)→ APK 上传为 `chatapp-1.0.7.apk`(60,295,070 字节)→
  `.env` 只改 `LATEST_APP_VERSION=1.0.7` / `APP_DOWNLOAD_URL`(**`MIN_APP_VERSION` 保持 1.0.1**)。
- **冒烟(全绿)**:
  - `/api/v1/app/config` → `{"min_app_version":"1.0.1","latest_version":"1.0.7",...}`;
    `/health` `/readyz` 200;APK `Range: bytes=0-1023` → `206`(Content-Range `0-1023/60295070`)。
  - 用白名单账号 `13900000001`(user 12)登录:`GET /notifications` → `{count:0,...}` 形状正确;
    `GET /notifications/unread_count` → `{"unread":0}`;`POST /notifications/read {"all":true}` → 204;
    未认证 → 401;`GET /push/preferences` 多出 `"social":true`。
  - **事件 hook 端到端**:用该账号首次点赞别人的动态(响应 201)→ 生产库
    `notifications_inappnotification` 立刻出现一行
    `user_id=8, kind=post_like, actor_id=12, target_kind=post, target_id=7, text="小雨12 赞了你的动态",
    dedupe_key=like:7:12`(验证完删除该测试行,库里恢复 0 行)。
  - Web 深链 `/notifications` → 200,新 chunk 200。
- **Release(2026-11-07 补建)**:`v1.0.7` 的 GitHub Release 已用 `scripts/create_release.py` 建好
  (title「v1.0.7 — 站内通知中心」,附件 `chatapp-1.0.7.apk`,60,295,070 字节,
  SHA-1 `5fe74a4eb1c67e543233577f5ff717b09c325330`),链接见 §5。
- **App 真机验收**:`emulator-5554`(Pixel_7 / Android 17)已装 1.0.7 签名包并跑通启动 → 协议弹窗 →
  登录页;但**登录提交这一步在模拟器上失败**(见 `docs/pitfalls/android-emulator.md` 新增条目:
  点「获取验证码」报「网络不给力」,服务端 0 条 `/auth/sms/send`,而同机 `GET /app/config` 正常),
  因此通知页的模拟器逐页手测**待网络问题定位后补做**;App 侧目前由 506 条自动化测试覆盖。
- **2026-11-24 更正**:上面这条「登录提交失败」**不是网络问题**,是 release 包缺
  `android.permission.INTERNET`(debug 包有、release 不合并,见
  [`docs/pitfalls/android-emulator.md`](../pitfalls/android-emulator.md));已在 main 修复,随 1.0.15 发版。
  也就是说 1.0.7 这个包装机后本来就是「完全没网」,与模拟器无关。


### 1.0.8 上线实况(2026-11-07 00:54–00:58)

- **为什么有这一版**:1.0.7 发布后按新规则做模拟器验收,发现**所有二级页顶栏被压扁**
  (`AppSubPageBar` 只写高度,放进 `Column` 后缩成标题宽度,返回键与右侧动作压在标题上)。
  修一行 + 补回归测试,走 1.0.8。
- **回滚点**:代码 `2bf9d1a`;`.env` 备份 `/www/backup/chatapp-env-1.0.7-.bak`;
  旧 dist `/www/backup/chatapp-web-dist-1.0.7-.tar.gz`(404 KB);1.0.7 的 APK 仍在服务器上。
- **部署**:`git reset --hard 9879d68`(后端代码无变化,`migrate --check` clean,无 collectstatic 变更)→
  Web `dist` 覆盖 → APK 上传为 `chatapp-1.0.8.apk` → `.env` 只改 `LATEST_APP_VERSION=1.0.8` /
  `APP_DOWNLOAD_URL`(`MIN_APP_VERSION` 保持 1.0.1)→ 重启 `chatapp-web` / `chatapp-celery`。
- **tag / Release**:`v1.0.8` → `9879d68`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.8.apk`(SHA-1 `adda8f0730a7af2e15dad2b47415689c1cf28a3f`)。
- **冒烟**:`/api/v1/app/config` → `latest_version=1.0.8`;`/health` `/readyz` 200;
  APK `Range` → `206`(`0-1023/60295070`)。
- **模拟器验收(已完成)**:`emulator-5554` 上走通「协议 → 登录 → 消息页铃铛+角标 → 通知页 →
  点一条(服务端 `is_read=1` + 跳动态详情)→ 返回(未读点消失/全部已读变灰)→ 回消息页角标消失」;
  编辑资料页「保存」也回到右侧(顶栏修复生效)。**已知限制**:角标是 `FutureProvider`,
  App 常驻打开时不自动刷新(重启/失效后才更新),已记入计划执行记录的下一批待办。
- **release 包的「网络超时」**:同机 debug 包同一路径成功 —— **2026-11-24 定位为 release 包缺
  `INTERNET` 权限**,不是模拟器长跑劣化;判据与修复见
  [`docs/pitfalls/android-emulator.md`](../pitfalls/android-emulator.md)(已在 main 修复,随 1.0.15 发版)。


## 6.4 v1.0.9 的发版材料(批次 I · 广场关注 + 关注流)

**tag / 目标提交**

```
v1.0.9  →  2d32d800a6bf547cb61b9b352535f9e711a923c3
          feat(api,app,web): 广场关注 + 关注流(批次 I)+ 版本 1.0.9 (#90)
```

**title**

```
v1.0.9 — 广场关注 + 关注流
```

**notes**

```markdown
## 新增

- 广场关注:他人资料页新增「关注 / 已关注」按钮 + 关注数 / 粉丝数(`POST`/`DELETE /api/v1/users/{user_id}/follow`)
- 广场「关注」tab:只看关注的人的动态(`GET /api/v1/feed/following`),不含自己
- 资料卡新增 `is_followed` / `follower_count` / `following_count`

## 变更

- App 广场顶部新增「推荐 / 关注」两段 tab;Web 广场同款
- 通知角标改为每 60 秒自动刷新(补齐 1.0.8 记录的已知限制:App 常驻打开时角标不更新)

## 修复

- 无(本版无缺陷修复;关注按钮与 tab 为新功能)

## 运维注意

- 后端**有迁移**:`feed.0006_follow`(新增 `feed_follow` 表 + 唯一约束 + `(followee, -created_at)` 索引),
  部署时先 `migrate --noinput` 再重启 web / celery
- `MIN_APP_VERSION` **保持 1.0.1**(只升 `LATEST_APP_VERSION` / `APP_DOWNLOAD_URL`)
- 关注关系没有历史数据回填需求(新表,老用户默认「没关注任何人」)
- Web 需重新构建 `dist`(广场新增 tab,新 chunk)

## 验证

```bash
# 后端
cd chatapp && python manage.py test && python config/comment_coverage.py
python manage.py spectacular --file ../docs/api/openapi.yml --validate

# App
cd app && ../flutter/bin/flutter.bat analyze && ../flutter/bin/flutter.bat test

# Web
cd web && npm run type-check && npm run lint && npm run test:run

# 版本号
python scripts/sync_version.py --check
```

## 附件校验

- `chatapp-1.0.9.apk`,60,295,070 字节
- SHA-1 `b793fdd738a5a3e544089f4f7953dfebe9f892f4`
- 构建自合并 SHA `2d32d800a6bf547cb61b9b352535f9e711a923c3`
```

### 1.0.9 上线实况(2026-11-07 01:54–02:00)

- **回滚点(先记录后动手)**:代码 `9879d68`;`.env` 备份 `/www/backup/chatapp-env-1.0.8-.bak`;
  旧 Web `dist` 备份 `/www/backup/chatapp-web-dist-1.0.8-20261107-0154.tar.gz`(297 KB,
  只含 `index.html` + `assets`;第一次误把整个 web 根打包成 264 MB,已删除重做);
  DB 全量备份 `/www/backup/chatapp-db-preI-20261107-0155.sql`(619,607 字节,
  `--no-tablespaces --single-transaction`,末行 `-- Dump completed`)。
- **部署**:`git fetch && git reset --hard 2d32d80` →
  `migrate --noinput`(唯一一条 `feed.0006_follow` OK)→ `migrate --check` clean →
  `collectstatic`(0 复制 / 156 未变)→ supervisor 重启 `chatapp-web` / `chatapp-celery`
  (约 10 秒窗口)→ Web `dist` 覆盖(旧 `assets` 改名 `assets.old.<ts>`,新 94 个文件,
  `index.html` 引用 `assets/index-DFBN48MP.js`)→ APK 上传为 `chatapp-1.0.9.apk` →
  `.env` 只改 `LATEST_APP_VERSION=1.0.9` / `APP_DOWNLOAD_URL`
  (**`MIN_APP_VERSION` 保持 1.0.1**)。
- **tag / Release**:`v1.0.9` → `2d32d80`(附注 tag,已推送);Release 由
  `scripts/create_release.py` 创建,附件 `chatapp-1.0.9.apk`(SHA-1 `b793fdd7…`)。
- **冒烟(全绿)**:
  - `/api/v1/app/config` → `{"min_app_version":"1.0.1","latest_version":"1.0.9",...}`;
    `/health` `/readyz` 200;APK `Range: bytes=0-1023` → `206`(`0-1023/60295070`)。
  - 未认证:`GET /feed/following` 与 `POST /users/8/follow` 均 401。
  - 用白名单账号 `13900000001`(user 12)登录:`GET /users/8` 返回
    `is_followed=false, follower_count=0, following_count=0`;`POST /users/8/follow` → 204 →
    再查 `is_followed=true, follower_count=1`;`GET /feed/following?limit=2` 只返回 user 8 的两条动态;
    `DELETE /users/8/follow` → 204 → `is_followed=false, follower_count=0`。
  - 库内 `feed_follow` 表随操作增删,验证后回到 0 行。
- **App 模拟器验收(debug 包,`emulator-5554` / Android 17,冷启动 `-no-snapshot-load`)**:
  协议弹窗 → 登录(13900000001 / 123456)→ 广场:顶部出现「推荐 / 关注」两段 tab;
  切「关注」→ 空态「还没有关注的人 / 去「推荐」看看」+ 按钮切回推荐;
  点 Bob 进资料页 → 关注行「0 关注 0 粉丝」+ 渐变「关注」按钮 → 点击变「已关注」、粉丝数 1
  (服务端 `feed_follow` 同步落行 12→8)→ 返回广场切「关注」→ 只看到 Bob 的两条动态 →
  再进资料页点「已关注」→ 回到「0 粉丝 / 关注」(库内 0 行)。
  **release 包在同一模拟器上仍卡在「获取验证码 → 网络不给力」**(服务端 0 条 `/auth/sms/send`),
  同一路径 debug 包成功 —— **2026-11-24 定位:release 包缺 `INTERNET` 权限**(与 1.0.8 记的是同一根因,
  不是环境问题),判据与修复见 [`docs/pitfalls/android-emulator.md`](../pitfalls/android-emulator.md);已在 main 修复,随 1.0.15 发版。
- **Web 生产验收(Chrome)**:`/home/square` 渲染「推荐 / 关注」两个 tab;「关注」空态正确;
  `/users/8` 显示「0 关注 0 粉丝 + 关注」→ 点击变「已关注 / 1 粉丝」→ 回广场「关注」tab
  只看到 Bob 的两条动态 → 再点「已关注」回到「关注 / 0 粉丝」。
- **已知限制(记入下一批待办)**:关注/取消关注后,广场「关注」tab 的列表**不会自动失效**
  (双端都是:离开再回来仍是旧列表,下拉刷新或重新进入才更新)。最小改法是在关注成功/取消成功时
  让 `followingProvider`(App)/ `useFollowingFeedStore`(Web)失效一次。

### 1.0.10 上线实况(2026-11-07 19:40–19:55)

**本批特殊:要动 imserver 镜像,且必须「先 imserver 后客户端」。**

- **回滚点(先记录后动手)**:
  - 代码 `2d32d800`(1.0.9 上线 SHA);本批最终上线 SHA = **`892b2b2`**
    (合并后的 master;随后的纯文档提交也一并落盘,运行时代码与 `c4d47a4` 完全一致)
  - imserver 镜像 `imserver:3ef2b8c`(`docker-compose.yml` 同目录 `.env` 备份 `imserver.env` 侧未改;
    compose 的 `.env` 备份为 `/www/server/imserver/.env.bak.20261107-j`)
  - Django `.env` 备份 `/www/wwwroot/chatapp/chatapp/.env.bak.20261107-j`
  - 旧 Web 前端:`index.html.bak.20261107-1945` + `assets.old.20261107-1945`
- **imserver(先上)**:本地 `docker build -t imserver:7332fa0 imserver` → `save` + `gzip`(80 MB)→
  `scp` → 服务器 `docker load` → `sed` 改 `.env` 的 `IMSERVER_IMAGE=imserver:7332fa0` →
  `docker compose run --rm imserver --migrate`(4 版全部 `skipped`,本批**无新迁移**)→
  `docker compose up -d`(容器重建,IM 中断数秒)→ `healthz=200` / `readyz=200`
  (启动后前 4 秒探针会返回 000,等 5 秒再测)。
- **后端**:`git fetch && git reset --hard 7332fa0` → `migrate --noinput`(**No migrations to apply**)
  → `collectstatic`(0 复制 / 156 未变)→ supervisor 重启 `chatapp-web` / `chatapp-celery`。
- **Web**:`npm run build` → `dist` 打包上传 → **覆盖到站点根 `/www/wwwroot/chatapp-web`
  (nginx `root` 指向它,不是 `dist/` 子目录)**;旧 `assets` 改名 `assets.old.20261107-1945`,
  `index.html` 引用 `assets/index-Bqbk89-C.js`;`stickers/` 12 张贴纸进根目录。
  > **坑(本批踩到)**:第一次 `cp -r dist /www/wwwroot/chatapp-web/` 拷成了子目录,
  > 页面仍加载旧 chunk(`index-DFBN48MP.js`),表现为「线上没有贴纸 tab」。
  > 判断方法:比对生产 `index.html` 引用的 chunk 与本地 `dist/index.html` 是否一致。
- **APK**:`chatapp-1.0.10.apk`(60,603,778 字节,SHA-1 `4b27def409caf26e7ea6ce69bd8bfbc926f2a8ba`)。
- **`.env` 只改两个键**:`LATEST_APP_VERSION=1.0.10` / `APP_DOWNLOAD_URL=.../chatapp-1.0.10.apk`
  (**`MIN_APP_VERSION` 保持 1.0.1**),改完重启 `chatapp-web`(`/api/v1/app/config` 返回 1.0.10)。

**冒烟**:

- `/api/v1/app/config` → `{"min_app_version":"1.0.1","latest_version":"1.0.10",...}`;
  `/health` `/readyz` 200;APK `Range: bytes=0-99` → `206`;`/stickers/sticker_01.png` → 200。
- **协议层(用真实 IM token 连生产 wss)**:白名单号 `13900000001`(user 12)登录 → `user_sig` →
  连 `wss://chat.shiliu153.cn/im/ws` 发一帧 `{"kind":"custom","custom":{"type":"sticker","id":"sticker_01"}}`
  → **`ack`(`msg_id=56277, seq=7`)**;伪造 `{"type":"match_notice"}` → **42201「暂不支持该消息类型」**;
  id 写成 `sticker_1` → **42201「贴纸 id 不合法」**;`GET /im/api/messages` → `kind=custom` +
  `custom` 原样带回。**验证后删除该行并回退会话聚合**(`im_conversation.last_seq/last_msg_id/last_msg_at`
  回落到下一条,对端 `unread-1`)。
- **Web 生产验收(Chrome)**:`/chat/u8` → 点「😊」→ 面板出现「表情 / 贴纸」两个 tab → 贴纸 tab
  渲染 12 张(`/stickers/sticker_NN.png`,512×512 实际加载)→ 点 `sticker_02` → 气泡上屏且
  **无「发送中」**(已 ack)→ 库内 `im_message` 出现 `kind=2 + {"id":"sticker_02","type":"sticker"}`
  (`msg_id=56278`)→ **刷新页面后历史贴纸按 id 还原**。验证后同样删除该行并回退聚合。
- **App 模拟器验收(debug 包连生产)**:协议弹窗 → 登录 → 消息页(与 Bob 的会话)→ 聊天页 →
  表情面板「贴纸」tab 的 12 张贴纸按 `assets/stickers/` 正常渲染 → 点选**直接上屏且不画气泡底色**。
  **但发送一直停在「发送中」,库内无行**。
  - **判别实验(关键)**:同一时刻、同一台电脑上的 **Chrome(Web 端)发同一张贴纸 → 立刻 ack 并落库**;
    同一台模拟器上的 App 发**纯文本**也同样失败。所以既不是「贴纸/白名单」问题,也不是服务端问题,
    而是**本机模拟器的 App WebSocket 发送链路**问题(该连接 auth 与 25s 心跳正常、能收下行)。
    已知限制记录见 `docs/pitfalls/android-emulator.md`「模拟器 WS 只收不发」。

**已知限制(记入下一批待办)**:

- 本机模拟器的 App WS 发送链路待修(现象与判据见 pitfalls);**生产 Web 与协议层均已验证可用**,
  所以不影响用户实际使用,只影响「本机无法用 App 做发送类手测」。
- 聊天记录搜索不含贴纸(`/im/api/search` 只搜 `kind=1`),既有口径,已在 `docs/ops/imserver.md` §17 写明。

## 6.5 1.0.10 之后的纯服务端部署(第四轮安全整改 R4,2026-11-08 11:36–11:40)

**本批不升版本**,依据 §1「纯服务端、不需要重新分发的改动不升版本」:

- App **零运行时改动**(差异只有 `pubspec.lock` 与 `integration_test/smoke_test.dart`),不出新 APK;
- imserver **零改动**(`git diff 892b2b2..dfa641d -- imserver/` 为空),不动镜像;
- 只有后端与 Web 需要上 —— Web 因 `clientErrors.ts` 有改动而重新构建 `dist`。

所以 `LATEST_APP_VERSION` / `APP_DOWNLOAD_URL` / `MIN_APP_VERSION` **全部保持 1.0.10 / 1.0.10 / 1.0.1**,
不打 tag、不建 Release、§5 记录表不加行(`sync_version.py --check` 仍绿,因为 1.0.10 那行已在)。

### 上线内容

| 栈 | 改动 | 部署动作 |
|---|---|---|
| 后端 | 缓存切 JSON 序列化器 + `VERSION=2`(R4-A1);名单为空 fail-closed + `accounts.E001` 部署检查(R4-B1/M-1);四个读接口按用户限流(R4-C1);准入名单启停写审计事件(R4);推送设备易主留痕并通知原账号;客户端错误日志降级 + 60 秒采样 | `migrate`(新迁移 `accounts.0005_phoneallowlistevent`)+ 重启 web/celery |
| Web | `clientErrors.ts` 的 `currentRoute()` 只保留 `pathname`(R4 L-9,query 里的分享码不再进服务端日志) | 重新 `npm run build` 并覆盖站点根 |

### 上线实况

- **回滚点(先记录后动手)**:
  - 代码 `bb01bc66b47dcb65cb70f3f43e2d87aca7fd6016`(1.0.10 上线提交);
  - DB 全量 `/www/backup/chatapp-db-preR4-20261108-1136.sql`(632,020 字节,`--no-tablespaces --single-transaction`,末行 `-- Dump completed`);
  - `.env` `/www/backup/chatapp-env-preR4-20261108-1136.bak`(2,584 字节);
  - 旧 Web 前端 `/www/backup/chatapp-web-dist-preR4-20261108-1136.tar.gz`(126,458 字节,96 条目 = `index.html` + 94 个 `assets`),服务器侧另留 `index.html.bak.<ts>` 与 `assets.old.<ts>`。
- **上线 SHA**:`dfa641d4bb8f576386356f4cd3140b0d34f442d5`(`origin/master` HEAD,服务器 `git rev-parse HEAD` 一致)。
- **后端**:`git fetch --prune && git reset --hard dfa641d` → `manage.py check` **零 issues**
  (`accounts.E001` 未触发 —— 生产 `.env` 的 `SMS_PHONE_WHITELIST` 非空、库内 30 行全启用,这一条是 R4-B1 上线时最该先确认的前置)
  → `migrate --noinput`(唯一一条 `accounts.0005_phoneallowlistevent` OK)→ `migrate --check` clean
  → `collectstatic`(0 复制 / 156 未变)→ `supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`(两个进程 RUNNING)。
- **Web**:`npm run build` → `dist` 打包(scp 后 SHA256 逐字节比对一致)→ 旧 `assets` 改名 `assets.old.<ts>`、
  `index.html` 另存 → **解压覆盖到站点根 `/www/wwwroot/chatapp-web`**(不是 `dist/` 子目录,1.0.10 踩过这个坑);
  新 `index.html` 引用 `assets/index-DVFe6Zjj.js` + `assets/index-DMJDpefF.css`,94 个 assets / 12 张贴纸 / 4 个字体文件到位。
- **`.env` 未改任何键**(版本号三项都不动)。

### 冒烟(全绿)

| 项 | 结果 |
|---|---|
| `/health` `/readyz` | 200 / 200 |
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.10",...}`(与部署前一致,符合「不升版本」) |
| 迁移 | `accounts` 0001–0005 全部 `[X]`;新表 `accounts_phoneallowlistevent` 可查(0 行) |
| **名单快照缓存(R4-A1 核心)** | 白名单号 `13900000001` → `200 {"status":"ok"}`;名单外 `13512345678` → `403` + `40301`;Redis 键为 `chatapp:2:sms:allowlist:snapshot`(**`VERSION=2` 生效,pickle 旧键已不可达**) |
| **新增按用户限流(R4-C1)** | `DEFAULT_THROTTLE_RATES` 实测 `notifications 240/hour`、`notifications_unread 480/hour`、`following_read 240/hour`、`comment_replies 360/hour`;登录后 `GET /notifications`、`/notifications/unread_count`、`/feed/following`、`/users/me` 均 200;未认证均 401 |
| 登录链路 | `sms/send` 200 → `sms/verify` 200(拿到 access)→ `logout` 204;Celery 侧 `send_sms_code` 与 `im.tasks.sync_session_version` 均 succeeded |
| **Web 静态资源** | `/` 200、`/assets/index-DVFe6Zjj.js` 200、`/assets/index-DMJDpefF.css` 200、`/stickers/sticker_01.png` 200;深链 `/notifications`、`/home/square` 均 200 |
| **client-errors 只留 pathname(R4 L-9)** | 真浏览器访问 `https://chat.shiliu153.cn/login?share_code=SECRET123&utm=x#frag` 并触发未捕获异常 → 上报 body 的 `route` 为 `"/login"`(**query 与 hash 都被剥掉**,而请求头 `referer` 仍是完整 URL,证明是前端裁剪而非浏览器行为) |
| 日志 | `app.log` 近 300 行 **0 条 error、0 个 5xx**(仅 98 条 401,来自未登录的 `/users/me` 与 `token/refresh`) |

### 运维注意(本批新增口径)

- **生产从此是名单 fail-closed**:库与 `.env` 种子**同时**为空时全站发码/校验一律 `403 + 40301`
  (与 2026-11-04 上线时的「空 = 不限制」相反)。当前生产两边都非空,不受影响;
  但**以后任何恢复演练/换库后,先确认名单非空再放流量**,否则谁都登不进来(见 runbook §5.3、§6.4)。
- **缓存换序列化器后旧键不会自动清理**:`chatapp:1:*` 的 pickle 键已不可达,到点自己过期;
  不要手工 `KEYS`/`DEL` 去「清理」,也不要为了「省内存」把 `VERSION` 降回去 —— 那会让 JSON 解析撞上 pickle 字节。
- **`SMS_ALLOWLIST_STRICT` 生产留空 = 严格**(按 `DEBUG=0` 自动判定),`.env` 不需要新增这个键。

## 6.6 v1.0.11 上线实况(2026-11-09 10:56–11:05,批次 K + L)

**本批要动 imserver 镜像与两套迁移,顺序是硬要求:先 imserver,再后端,最后客户端。**

- **回滚点(先记录后动手)**:
  - 代码 `b47c35bd`(R4 后的生产 SHA);本批上线 SHA = **`919a63a`**
  - imserver 镜像 `imserver:7332fa0`
  - Django `.env` 备份 `/www/backup/chatapp-env-1.0.10-20261109-1110.bak`
  - imserver compose `.env` 备份 `/www/backup/imserver-env-1.0.10-20261109-1110.bak`
  - 旧 Web 前端 `/www/backup/chatapp-web-dist-1.0.10-20261109-1110.tar.gz`(125 KB,只含 `index.html` + `assets`)
  - 双库全量:`deploy/ops/chatapp-backup.sh` 现场跑一次 → `backups/db/chatapp-db-20261109-105742.sql.gz`(188K / 38 表)、`chatapp-im-db-20261109-105742.sql.gz`(24K / 7 表),另含 media 与配置快照
- **imserver(先上)**:本地 `docker build -t imserver:919a63a imserver` → `docker save | gzip`(81 MB)→ `scp` → 服务器 `docker load` →
  `sed` 改 `.env` 的 `IMSERVER_IMAGE=imserver:919a63a` → `docker compose run --rm imserver --migrate`
  (**迁移 5 `005_device_session.sql`、6 `006_quote.sql` 实际应用**,1–4 `skipped`)→ `docker compose up -d` →
  `/internal/healthz` `/internal/readyz` 均 200。
- **后端**:`git fetch && git reset --hard 919a63a` → `migrate --noinput`(**`accounts.0006_devicesession` 应用**)→
  `migrate --check` 干净 → `collectstatic`(0 复制 / 156 未变)→ supervisor 重启 `chatapp-web` / `chatapp-celery`。
- **Web**:`npm run build` → `dist` 打包上传 → 覆盖站点根 `/www/wwwroot/chatapp-web`(旧 `index.html` 备份、旧 `assets` 改名
  `assets.old.20261109-1101`),新 94 个文件,`index.html` 引用 `assets/index-iUmtczAy.js`。
- **APK**:`chatapp-1.0.11.apk`(60,767,474 字节,SHA-1 `c8790b2c93a22287c63b26ef4a825596243cc136`)。
- **`.env` 只改两个键**:`LATEST_APP_VERSION=1.0.11` / `APP_DOWNLOAD_URL=.../chatapp-1.0.11.apk`
  (**`MIN_APP_VERSION` 保持 1.0.1**),重启 `chatapp-web` 后 `/api/v1/app/config` 返回 1.0.11。

**冒烟(全绿)**:`/api/v1/app/config` → `latest_version=1.0.11`;`/health` `/readyz` 200;APK `Range: bytes=0-99` → `206`;
站点首页 200 且引用新 chunk;`/assets/index-iUmtczAy.js` 200;`/stickers/sticker_01.png` 200。

**生产验收(2026-11-09,两轮)**:

1. **协议层(生产 wss,12 条断言全通过)**:白名单号 `13900000001`(user 12)登录两次拿 app / web 两种端令牌,
   两条 WS 同时在线(即批次 K 的多端在线本身)→
   - `typing` 只发对端:**自己的另一端收不到**;目标不存在静默;连发 10 帧不产生任何 error 帧;
   - 发文本 `ack`(msg_id/seq);引用后 `GET /im/api/messages` 带回**服务端生成的 `ref`**(`msg_id`/`from`/`kind`/`text`/`revoked`);
   - **客户端夹带的伪造 `ref` 被丢弃**(快照文本等于被引用原文,不是「伪造的快照」);
   - 非法 `ref_msg_id` → `42201 内容不合法`;引用**已撤回**消息 → `revoked=true` 且 `text=""`;
   - 跨端已读:app 发 `read` 帧后,自己的 web 端收到 `self_read`。
2. **Web 端(生产 Chrome)**:聊天页消息菜单出现「**引用**」→ 点后输入栏上方出现引用条(「引用 我 / 原文摘要」+ 取消引用)
   → 发送后气泡上方渲染引用块 → **刷新页面引用块仍在**(说明走的是服务端快照,不是本地状态)。

**验收数据清理**:上述写入的测试消息按 `client_msg_id LIKE 'acc-%'` 与正文精确删除(共 7 条),
会话 `last_seq/last_msg_id/last_msg_at` 与双方 `unread` 已按剩余消息回滚;清理后 `last_seq=6`(测试前原值)。

**未完成项(App 端 UI 验收)**:`emulator-5554` 上装包成功、能启动,但**点击事件不生效**
(`input tap` / `input touchscreen tap` / 零位移 swipe 均无响应,DPAD 只把窗口焦点框点亮;时钟在走、画面正常渲染,
说明不是应用卡死)。按 `docs/pitfalls/android-emulator.md`「动模拟器前先和用户确认」的约定,本轮**没有**重启模拟器,
App 端 UI 验收待模拟器恢复后补做。**App 端协议能力已被上面第 1 条覆盖**(同一套帧、同一台服务端),缺的只是本机渲染确认。

**踩到的坑(记进 pitfalls 备查)**:
- 本机 `Pub/Cache/hosted/pub.dev/jni-1.0.3` 目录**只剩空壳**(下载中断残留),`flutter build apk` 报
  `Error when reading .../jni-1.0.3/lib/jni.dart: 系统找不到指定的路径`,连带 `path_provider_android` 的生成代码一片
  `JObject isn't a type`。删掉该缓存目录 + `flutter pub get` 重新拉取即恢复 —— 看起来像代码错误,实际是缓存坏了。
- 升版本号会让 `docs/api/openapi.yml` 的 `info.version` 漂移(由版本号注入),`verify.sh backend` 与 backend 轨都会红:
  必须重生成,不能手改。

## 6.7 v1.0.12 上线实况(2026-11-09 14:36–15:00,批次 M–Q)

**本批同时动 imserver 镜像、两套迁移与双端客户端,顺序是硬要求:先 imserver,再后端,最后客户端。**

- **回滚点(先记录后动手)**:
  - 代码 `919a63a5`(1.0.11);本批上线 SHA = **`abc6889`**
  - imserver 镜像 `imserver:919a63a`(仍留在服务器上)
  - Django `.env` `/www/backup/chatapp-env-1.0.11-20261109-1438.bak`
  - imserver compose `.env` `/www/backup/imserver-env-1.0.11-20261109-1438.bak`
  - 旧 Web 前端 `/www/backup/chatapp-web-dist-1.0.11-20261109-1438.tar.gz`(128 KB)
  - 双库全量:`deploy/ops/chatapp-backup.sh` 现场跑一次 → `backups/db/chatapp-db-20261109-143758.sql.gz`(188K / 39 表)、
    `chatapp-im-db-20261109-143758.sql.gz`(24K / 8 表),另含 media(1.6M)与配置快照
- **imserver(先上)**:本地 `docker build -t imserver:abc6889 imserver` → `docker save | gzip -1`(94 MB)→ `scp` →
  服务器 `gunzip -c | docker load` → `sed` 改 `.env` 的 `IMSERVER_IMAGE=imserver:abc6889` →
  `docker compose run --rm imserver --migrate`(**迁移 7 `007_conversation_flags.sql` 实际应用**,1–6 `skipped`)→
  `docker compose up -d` → `internal/healthz` / `internal/readyz` 均 200;
  启动日志出现 **`sensitive_words_loaded words=26`**(敏感词表生效)。
- **后端**:`git fetch && git reset --hard abc6889` → `migrate --noinput`
  (**`accounts.0007_devicesession_last_active_at` + `accounts.0008_devicesession_logged_out_at` 应用**)→
  `migrate --check` 退出 0 → `collectstatic`(0 复制 / 156 未变)→ supervisor 重启 `chatapp-web` / `chatapp-celery`。
- **Web**:`npm run build` → `dist` 打包(467 KB)上传 → 旧 `assets` 改名 `assets.old.20261109-1457` → 解包覆盖,
  `index.html` 646 B 引用 `assets/index-DDyO2vjx.js`。
- **APK**:`chatapp-1.0.12.apk`(60,899,154 字节,SHA-1 `e389eaf80f117c1810de95cba226ae38d4460bee`)。
- **`.env` 只改两个键**:`LATEST_APP_VERSION=1.0.12` / `APP_DOWNLOAD_URL=.../chatapp-1.0.12.apk`
  (**`MIN_APP_VERSION` 保持 1.0.1**),重启 `chatapp-web` 后 `/api/v1/app/config` 返回 1.0.12。
- **版本号 PR**:#194(三处版本号 + 重生成 openapi + 关于页测试期望同步),合并 SHA `abc6889`。

**冒烟(全绿)**:`/api/v1/app/config` → `latest_version=1.0.12` / `min_app_version=1.0.1`;
`/health` `/readyz` `/` 均 200;APK `Range: bytes=0-99` → `206`;`/assets/index-DDyO2vjx.js` → 200;
新接口未鉴权均 `401`(`/api/v1/devices`、`/api/v1/stats/me`、`/api/v1/discovery/quota`)、`/im/api/conversations` → `401`;
`app.log` 窗口内 **0 个 5xx**。

**踩到的坑**:
- 升版本号后 **CI 两条轨红了**:`app/test/features/settings/about_page_test.dart` 与
  `web/tests/component/about-page.spec.ts` 里硬编码的「1.0.11」期望值没跟着改(`sync_version.py` 只同步三处版本号,
  不管测试)。已补一个提交(同一 PR 内),后续升版本记得一起改这两处。
- `scripts/create_release.py` 第一次报 `[SSL: UNEXPECTED_EOF_WHILE_READING]`(本机到 `api.github.com` 的 TLS 抖动),
  重试一次即成功 —— 建 Release 失败先重试,不要立刻改用别的通道。

## 6.8 v1.0.13 上线实况(2026-11-11 16:01–16:35,批次 R–W)

**四栈全动 + 三条后端迁移 + 一条 imserver 迁移,顺序是硬要求:先 imserver,再后端,最后客户端。**

- **回滚点(先记录后动手)**:
  - 代码 `abc6889333`(1.0.12);本版上线 SHA = **`e7456f6`**
  - imserver 镜像 `imserver:abc6889`(仍留在服务器上)
  - Django `.env` `/www/backup/chatapp-env-1.0.12-20261111-1615.bak`
  - imserver compose `.env` `/www/backup/imserver-env-1.0.12-20261111-1615.bak`
  - 旧 Web 前端 `/www/backup/chatapp-web-dist-1.0.12-20261111-1615.tar.gz`(137 KB,`index.html` + `assets`)
  - 双库全量:`deploy/ops/chatapp-backup.sh` 现场跑一次 →
    `backups/db/chatapp-db-20261111-160713.sql.gz`(192K / 39 表)、
    `chatapp-im-db-20261111-160713.sql.gz`(24K / 8 表),另含 media(1.6M)与配置快照
- **版本号 PR**:#244(`app/pubspec.yaml` 1.0.13+14 + `app_info.dart` + `web/package.json` +
  关于页测试期望 + 重生成 openapi + §5 加行),workflow 全绿后 squash 合并 → `7657894`。
- **imserver(先上)**:本地 `docker build -t imserver:1.0.13 imserver` → `docker save | gzip -1`(94 MB)→
  `scp` → 服务器 `docker load` → `sed` 改 `.env` 的 `IMSERVER_IMAGE=imserver:1.0.13` →
  `docker compose run --rm imserver --migrate`(**迁移 8 `008_message_hidden.sql` 实际应用**,1–7 `skipped`)→
  `docker compose up -d` → `internal/healthz` / `internal/readyz` 均 200。
- **后端**:`git fetch && git reset --hard 7657894` → `migrate --noinput`
  (**`feed.0007_postfavorite` / `stats.0001_initial` / `users.0008_profilevoice` 三条应用**)→
  `migrate --check` 干净 → `collectstatic`(1 复制 / 155 未变)→ supervisor 重启 `chatapp-web` / `chatapp-celery`。
- **Web**:`npm run build` → `dist` 打包(479 KB / 113 个 assets + 12 贴纸 + 4 字体)→ 旧 `assets` 改名
  `assets.old.20261111-1625` → 解包覆盖站点根,`index.html` 引用 `assets/index-DbOSdKtw.js`。
- **APK**:`chatapp-1.0.13.apk`(61,505,970 字节,SHA-1 `94f80d55f0d7f7ceb58cbcc2816c9760ae0b7691`)。
- **`.env` 三处改动**:`LATEST_APP_VERSION=1.0.13`、`APP_DOWNLOAD_URL=.../chatapp-1.0.13.apk`
  (**`MIN_APP_VERSION` 保持 1.0.1**)、**新增 `IM_MYSQL_DSN`**(运营看板读消息量用)。

**运营看板首次上线(V 批的三件套)**:

1. 新建**只读** MySQL 账号 `chatapp_metrics`(仅 `SELECT ON chatapp_im.*`;
   写权限实测被拒 `ERROR 1142`),DSN 写进 Django `.env` 的 `IM_MYSQL_DSN`;
2. `manage.py metrics_daily --backfill 30` 写库 30 行(回填日 `dau` / 留存为空是预期 ——
   日活集合本次上线才开始记,45 天 TTL);
3. cron 加 `30 4 * * * ... manage.py metrics_daily >> /www/wwwlogs/chatapp-metrics.log 2>&1`
   (原 crontab 备份 `/tmp/cron.bak.20261111`)。

**上线当次补的缺陷(#245,已随本版上线 SHA 一起部署)**:

- 看板「消息量」恒为 0。根因:`im_message.created_at` 是 imserver 用 `now_ms()` 写的 **epoch 毫秒**,
  而 `stats/im_source.py` 按 **秒** 传边界,区间恒为空。生产实测同一天(2026-11-05)按秒 0 条 / 按毫秒 3 条。
- 修复后 `--backfill 30` 重跑,`stats_dailymetric.messages` 与 IM 库逐日核对一致
  (10-22=5、10-26=7、10-27=42、10-28=1、11-01=1、11-03=1、11-05=3)。
- **教训**:这类「单位错」不会被「边界是 int」的弱断言抓住,用例必须钉住具体数值。

**冒烟(全绿)**:`/api/v1/app/config` → `{"min_app_version":"1.0.1","latest_version":"1.0.13",...}`;
`/health` `/readyz` `/` 200;APK `Range: bytes=0-99` → `206`;`/assets/index-DbOSdKtw.js`、
`/assets/index-DMJDpefF.css`、`/stickers/sticker_01.png` 均 200;imserver `healthz` / `readyz` 200。
用白名单号 `13900000001`(user 12)登录:`GET /users/me` 200 且带 `voice` 字段(当前 `null`)、
`discovery/daily` / `feed/favorites` / `stats/me` / `discovery/quota` 均 200;
`POST /im/api/messages/delete` 未鉴权 401;认证请求后 Redis 出现 `activity:dau:20261111` 与小时键(DAU 采集开始工作)。

**踩到的坑(记进 pitfalls 备查)**:
- **WSL 里没有 ssh 密钥**:`wsl scp` 会静默卡在密码提示(看起来像「传得很慢」)。传大文件走 Windows 的
  `scp`(C:\Windows\System32\OpenSSH),不要用 WSL 里的 scp —— 除非先给 WSL 配好密钥。
- `docker save` 的镜像 tar 必须校验 sha256 再 `docker load`,本次 94 MB 传输两侧一致。

### 1.0.13 生产验收

**Web(Chrome,生产站点,白名单号 `13900000001`)**:

- 登录 → `/home/discovery`:顶部「筛选」按钮 → 面板含「年龄区间 18–99 / 城市 / 12 个标签多选 / 重置 / 应用」,
  文案写明「只影响这一次的候选池,不会改掉『想找的人』设置」(S 批);
- `/home/square`:每条动态出现 🔖「收藏」按钮,点赞数可点进 `/posts/{id}/likes`(U 批);
- 点收藏 → `/favorites`「我的收藏」出现该条(带「取消收藏」选中态),取消后回滚(验证完已复原,库内无残留);
- `/users/8` 正常渲染;因对方没有语音介绍,播放条按设计不渲染(有才显示)。

**语音自我介绍(R 批)端到端(生产 API)**:服务器上 `ffmpeg` 造 2 秒 m4a →
`POST /api/v1/users/me/voice` → **201** `{"url":"…/media/voices/2026/11/12-84b9….m4a","duration_ms":2000}` →
`GET /users/me` 读回同一 URL → `DELETE /users/me/voice` → **204** → 再读为 `null`(验证后已删除)。

**App(`emulator-5554` / Android 17,release 包)**:装包成功、冷启动到「用户协议与隐私政策」弹窗、
心跳渐变与字体渲染正常;但**点击事件不生效**(`input tap` / `input touchscreen tap` / 零位移 `swipe`
三种方式点「同意并继续」均无响应,时钟在走、画面正常)——与 1.0.11 记录的**同一环境问题**
(见 `docs/pitfalls/android-emulator.md`「动模拟器前先和用户确认」),按约定本轮**没有**重启模拟器。
因此 **App 端逐页手测待补**,App 侧能力由 659 条自动化测试 + CI `app-ui`(含 golden 截图与模拟器
integration_test)覆盖。

**日志**:`app.log` 最近 500 行 **0 个 5xx、0 条 ERROR**;`celery.log` 无 error;
imserver 容器 `imserver:1.0.13` Up、`internal/healthz` / `internal/readyz` 200。

## 6.9 v1.0.14 上线实况(2026-11-23 14:37–14:42,纯客户端发版)

**本版特殊性:生产基线已经在 `c6ee6b4`(2026-11-21 升到 `main`),所以 1.0.14 相对生产只有客户端改动 ——
后端 / imserver / deploy 三个目录 `git diff` 全为空,因此无迁移、无 imserver 镜像重建、无 pip 变更。**
判断依据(可复现):

```bash
git diff --name-only c6ee6b4..8245e19 -- chatapp imserver deploy   # 空
git diff --name-only 0eb02a1..8245e19 -- imserver                 # 空(生产镜像 tag 0eb02a1 的源码与目标一致)
```

- **回滚点(先记录后动手)**:
  - 代码 `c6ee6b4ad4a1`(本版之前的生产 SHA),记录在 `/www/backup/chatapp-rollback-1.0.14.txt`
  - `.env` `/www/backup/chatapp-env-1.0.13-20261123-143726.bak`
  - 旧 Web 前端 `/www/backup/chatapp-web-dist-1.0.13-20261123-143726.tar.gz`
    (145 KB = `index.html` + `assets`);服务器侧另留 `index.html.bak.20261123-143759` 与 `assets.old.20261123-143759`
  - imserver 镜像 `imserver:0eb02a1`(本版未动);旧包 `chatapp-1.0.13.apk` 仍在站点根
- **部署**:`git fetch --prune && git reset --hard 8245e19`(后端文件零变化,只为让服务器 SHA 与
  「部署只认 origin/main」对齐)→ `manage.py check` **零 issue** → `migrate --check` **无待执行** →
  `pip check` 无破损 → `.env` 只改 `LATEST_APP_VERSION=1.0.14` 与 `APP_DOWNLOAD_URL`
  (`MIN_APP_VERSION` 保持 1.0.1)→ 重启 `chatapp-web:chatapp-web_00`。
  **celery 未重启**:相对生产 `chatapp/**/tasks.py` 零改动,且实测 venv 侧已注册
  `im.tasks.transcode_chat_voice` / `im.tasks.transcode_profile_voice`。
- **Web**:本地 `npm run build`(Node 22)→ `dist` 打包(479 KB / 114 assets + 12 贴纸 + 4 字体)→
  scp 后两侧 `sha256` 逐字节一致 → 旧 `assets` 改名 `assets.old.20261123-143759` →
  **解包内容直接覆盖站点根**(不是 `dist/` 子目录,1.0.10 踩过)→ `index.html` 由
  `assets/index-DbOSdKtw.js` 换成 `assets/index-BzWFu__z.js`。
- **APK**:`chatapp-1.0.14.apk`(61,538,738 字节,SHA-1 `058640b31f6c330b30e633beb11b5e76a1c597de`,
  `versionCode=15` / `versionName=1.0.14`,release keystore 签名),服务器侧 `sha1sum` 与本地一致。

**冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.14","download_url":"…/chatapp-1.0.14.apk"}` |
| `/health` `/readyz` `/api/v1/readyz` | 200 / 200 / `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| imserver `internal/readyz` | 200(容器 `imserver:0eb02a1` Up 46 小时,未重启) |
| 站点根 / 新 chunk / CSS / 贴纸 / 深链 | 200 / 200(`index-BzWFu__z.js`)/ 200 / 200 / 200(`/notifications`) |
| APK 下载 | `Range: bytes=0-99` → **206**,`Content-Length: 61538738`,`Accept-Ranges: bytes` |
| 未认证探针 | `/api/v1/devices`、`/api/v1/stats/me`、`/im/api/conversations` 均 **401** |
| Redis(H-1 口径) | `redis-cli ping` → `NOAUTH`;带 `/root/.chatapp/redis-password` → `PONG` |
| 日志 | nginx 近 300 行 **0 个 5xx**;web stderr 只有未登录轮询的 401;celery `ERROR` 计数 **0** |

**踩到的坑**:
- **面板自带的 `python` 不是业务解释器**。`/www/server/panel/pyenv/bin/python manage.py check` 报
  `ModuleNotFoundError: No module named 'django'`;gunicorn / celery 用的是
  `/www/wwwroot/chatapp-venv/bin/python`(见 supervisor `profile/chatapp-web.ini` 的 `command`),
  跑任何 `manage.py` 命令都用后者。

**留给人验**:App 端逐页手测(模拟器点击/长连接的老问题见 `docs/pitfalls/android-emulator.md`);
白名单账号的登录链路本次**未**跑 —— 登录会顶掉该账号现有端(多端在线语义),留主人自测时验。

## 6.10 2026-12-15 生产部署 `origin/main`(`8e038ae6`,纯服务端,不升版本)

**不升版本**(§1:纯服务端;线上 App 仍是 1.0.16,12-11 之后的 App 改动随下一版发)。

- **目标**:`origin/main` `8e038ae6`(自 1.0.16 的 `81e2b1d` 起 83 个提交)。
  `python scripts/deploy_gate.py` →「改动面 43 个文件;必跑:contract、backend、web;必跑轨全绿 ✓」。
- **回滚点(先记录后动手)**:后端 `81e2b1d`;imserver 镜像 `imserver:9271f13`;
  `.env` `/www/backup/chatapp-env-pre-8e038ae6-20261215-180322.bak`;
  imserver `.env` `/www/backup/imserver-env-pre-8e038ae6-20261215-180322.bak`;
  Web dist `/www/backup/chatapp-web-dist-pre-8e038ae6-20261215-180322.tar.gz`;
  两库 + 媒体 + 配置 + Qdrant 全量 `/www/wwwroot/chatapp/backups/*-20261215-180327.*`
  (汇总 `/www/backup/chatapp-rollback-pre-8e038ae6.txt`)。
- **顺序:先 imserver,再后端,最后 Web。**
  - imserver:本地 `docker build --build-arg APT_MIRROR=mirrors.aliyun.com -t imserver:8e038ae6 imserver`
    → `docker save` → gzip → scp → `docker load` → `.env` 的 `IMSERVER_IMAGE=imserver:8e038ae6`
    → `docker compose up -d`(entrypoint 自动迁移:1–9 skipped,10 applied)→
    `internal/healthz` / `internal/readyz` 200。
  - 后端:`git reset --hard 8e038ae6` → `pip install -r requirements.lock`(Django 5.2.20 等 9 个包升级)
    → `manage.py check` 0 issues → `nickname_dedupe --dry-run` 待改名 0 → 11 个迁移
    (accounts 0009/0010、bot 0004–0007、discovery 0004、im 0005、notifications 0003、users 0010/0011)
    → `migrate --check` clean → `nickname_bloom_rebuild`(25 条)→ `voice_staging_migrate --dry-run`(0 个残留)
    → `collectstatic`(155 copied)→ 重启 `chatapp-web:*` / `chatapp-celery:*`。
  - `.env`:补 `BOT_LLM_ALLOWED_HOSTS=wb.shiliu153.me`(S8 fail-closed;当前 `chat_base_url` 是
    `https://wb.shiliu153.me/v1`);其余版本三键未动(1.0.1 / 1.0.16 / `chatapp-1.0.16.apk`)。
  - Web:`npm ci` → `npm run build` → `dist` 打包上传 → 旧 `assets` / `fonts` 改名
    `*.old.20261215-181934`、`index.html` 另存 → 解压覆盖站点根 `/www/wwwroot/chatapp-web`
    (`index-DohsGCbq.js` / `index-CgIotJmi.css`)。
- **部署后运维命令(全绿)**:`im_sync_pairs` 成功 3 / 失败 0;`session_version_audit` 两处 0;
  `im_reconcile --dry-run --only pairs|blacklist` 差异 0(账号 31);`bot_memory_orphans` 0 个;
  `bot_probe_llm` → ok(证明 `BOT_LLM_ALLOWED_HOSTS` 生效)。
- **新增 cron(root crontab)**:`5 4 * * * … manage.py im_reconcile >> /www/wwwlogs/chatapp-cron.log`
  —— 服务器没有常驻 beat,`CELERY_BEAT_SCHEDULE` 的 `im-reconcile-relations` 要靠这条 cron 才有调度入口。
- **冒烟**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.16","download_url":"https://chat.shiliu153.cn/chatapp-1.0.16.apk"}`(纯服务端部署,版本不变) |
| `/health` `/readyz` `/api/v1/readyz` | 200 / 200 / `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| 站点根 / 新 chunk / CSS / 插画 / 贴纸 | 200 / 200(`index-DohsGCbq.js`)/ 200 / 200 / 200 |
| APK 下载 | `Range: bytes=0-1023` → **206** |
| imserver `internal/{healthz,readyz}` | 200 / 200(容器 `imserver:8e038ae6`) |
| 真账号登录后新接口(13900000001) | `/friends/requests` 200;`/users/me/qr` 200(二维码 payload);`/users/nickname/available` → `available:true,degraded:false`;`/users/me` 200;`/posts?limit=1` 200;测完 `POST /auth/logout` 204 |
| `/media/tmp/voice/probe.webm` `/media/chat/probe.webm` | 403 / 403（`/media/tmp/` 于本次部署后加 `location ^~ /media/tmp/ { deny all; }` 并 reload；加之前 tmp 是 404） |
| 日志 | web stderr 重启后 0 个 `ERROR`;celery 启动日志 `[queues]` 五行(bot / bulk / critical / default / notify);cron 日志 `模型探针:ok` |

- **补充冒烟(2026-12-15 晚)**:`python manage.py im_send --from u12 --to u8 --text ...` 成功落库新消息(seq 7 / msg_id 56301)
  → 查库确认后**删除该行并把 `im_conversation` / `im_conversation_state` 回退到原值**（max msg 回到 56300）;
  `POST /api/v1/im/images` 上传 64×64 PNG → 201（id 528,带签名 url HEAD 200、裸 url 403）→ 删除 `ChatImage` 528 与两个文件。
- **现场核验清单**:`docs/ops/security-review-onsite-checklist.md` §1–§6 实测行已回填,结论抄进
  `docs/reports/2026-12-12-code-security-review-remediation-status.md` §3(PR #840)。
- **留给人验(未做)**:S1 生产 PIN 分发(`allowlist_pins_issue`,30 个启用号均无 `pin_hash`,窗口内固定码仍有效);
  checklist §6.3 记忆开关真实语义(要抓一轮 BotTurn 请求体)。

## 6.11 v1.0.17 上线实况(2026-12-16,12-11 起的 App 改动首次随包发出)

**目标**:`origin/main` `32abd1f7`(版本号 PR #883 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。1.0.16 之后 12-11 起的 App 改动首次随包发出
(#753 / #773 / #776 / #806 / #797 / #794 / #881 / #874 / #875 / #876 / #823 / #882),并把 12-15 `8e038ae6`
之后合入的后端 / Web(#877 / #878 / #879 / #842 / #843 / #844 / #880)一并部署到同一 SHA。

- **回滚点(先记录后动手)**:后端 `8e038ae6`;imserver 镜像 `imserver:8e038ae6`(本版未动);
  `.env` `/www/backup/chatapp-env-pre-1.0.17-20261216-160339.bak`;
  旧 Web:`index.html.bak.20261216-160419` / `assets.old.20261216-160419` / `fonts.old.20261216-160419`;
  旧 APK `chatapp-1.0.16.apk` 仍在站点根。
- **后端**:`git reset --hard 32abd1f7` → `manage.py check` 0 issues → `migrate --noinput`(No migrations to apply)
  → `migrate --check` clean → `collectstatic`(0 copied / 156 unmodified)→ 重启 `chatapp-web:*` / `chatapp-celery:*`
  (本版 `im/tasks.py::sync_profile` 的 avatar 分支有改动,worker 必须重启)。
- **imserver**:无运行时改动(只有测试 / 注释路径改动),镜像保持 `imserver:8e038ae6`,不重建。
- **Web**:`npm run build`(Node 22)→ dist 打包上传 → 旧 `assets` / `fonts` 改名 `*.old.20261216-160419`、
  `index.html` 另存 → 解压覆盖站点根(`index-Be9SKTfy.js` / `index-CUOIRgMq.css`)。
- **APK**:`chatapp-1.0.17.apk`,79,253,776 字节,SHA-1 `e023dbb90fed3252f421106d9c240ef48bdab8ae`
  (本机构建自 `32abd1f7`,`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` →「权限 / URL / 版本号 全部通过」;服务器 `sha1sum` 一致),版本名 `1.0.17+18`。
- **`.env`**:`LATEST_APP_VERSION=1.0.17`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.17.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`(老客户端不被挡)。
- **tag / Release**:`v1.0.17` → `32abd1f7`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.17.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.17","download_url":"https://chat.shiliu153.cn/chatapp-1.0.17.apk"}` |
| `/health` `/readyz` `/api/v1/readyz` | 200 / 200 / `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| 站点根 / 新 chunk | 200 / 200(`index-Be9SKTfy.js`,`index.html` 已指向它) |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Range: bytes 0-1023/79253776` |
| 新接口未认证探针 | `GET /api/v1/users/me/following` 401;`GET /api/v1/users/1/posts` 401 |
| supervisor | `chatapp-web:*` / `chatapp-celery:*` RUNNING(重启后) |
| 日志 | 重启后尾部 0 个 5xx |

- **留给人验**:S1 生产 PIN 分发(`allowlist_pins_issue`,30 个启用号均无 `pin_hash`);
  1.0.17 装机手测(补验 #753 / #767 草稿账号隔离等)。

## 6.12 v1.0.18 上线实况(2026-12-17,产品更名「好巧 / HeyChance」+ 全套 App 图标)

**目标**:`origin/main` `73662dc1`(版本号 PR #897 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。包含品牌更名 + 图标更换(#896)
及 1.0.17 之后的后端 / Web 改动。

- **回滚点(先记录后动手)**:后端 `32abd1f7`;imserver 镜像未动;
  `.env` `/www/backup/chatapp-env-pre-1.0.18-20261217-201626.bak`;
  旧 Web:`index.html.bak.20261217-201707` / `assets.old.20261217-201707` / `fonts.old.20261217-201707`;
  旧 APK `chatapp-1.0.17.apk` 仍在站点根。
- **后端**:`git reset --hard 73662dc1` → `manage.py check` 0 issues → `migrate --noinput`
  (**应用 `stats.0002_dailymetric_app_versions_and_more`**)→ `migrate --check` clean →
  `collectstatic`(0 copied / 156 unmodified)→ 重启 `chatapp-web:*` / `chatapp-celery:*`。
- **imserver**:无运行时改动,镜像保持原样,不重建。
- **Web**:`npm run build`(Node 22)→ dist 打包上传 → 旧 `assets` / `fonts` 改名 `*.old.20261217-201707`、
  `index.html` 另存 → 解压覆盖站点根(`index-CDID4MjE.js` / `index-CDhR6DD6.css`,`<title>好巧</title>`)。
- **APK**:`chatapp-1.0.18.apk`,79,283,672 字节,SHA-1 `db634cbf399ff4b8e97fad10c4b4252be64c8e5f`
  (本机构建自 `73662dc1`,`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` →「权限 / URL / 版本号 全部通过」;`application-label:'好巧'`,versionName `1.0.18`,
  versionCode `19`;服务器 `sha1sum` 一致)。
- **`.env`**:`LATEST_APP_VERSION=1.0.18`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.18.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`(老客户端不被挡)。
- **tag / Release**:`v1.0.18` → `73662dc1`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.18.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.18","download_url":"https://chat.shiliu153.cn/chatapp-1.0.18.apk"}` |
| `/health` `/readyz` `/api/v1/readyz` | 200 / 200 / `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| 站点根 / 新 chunk | 200 / 200(`index-CDID4MjE.js`,标题「好巧」) |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Range: bytes 0-1023/79283672` |
| supervisor | `chatapp-web:*` / `chatapp-celery:*` RUNNING(重启后) |
| 日志 | 重启后尾部 0 个 5xx |

- **留给人验**:1.0.18 装机手测(桌面应用名「好巧」、新图标、启动 / 登录 / 关于 / 协议弹窗文案,
  协议因 `legalVersion` 5 → 6 会重新同意一次)。

## 6.13 v1.0.19 上线实况(2026-12-17,对话未读修复 + 消息气泡对齐)

**目标**:`origin/main` `1e6e7bb7`(版本号 PR #916 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。包含 App 侧 #913(聊天消息行与头像垂直居中对齐)
与 #914(读完会话后列表未读清零),以及 12-17 已上线的网页端修复(#900 / #903 / #906 / #907 / #909 / #912)。

- **回滚点(先记录后动手)**:后端 `f60dbaeb`(后端代码零变化);imserver 镜像未动;
  `.env` `/www/backup/chatapp-env-pre-1.0.19-20261217-231315.bak`;
  旧 Web `/www/backup/chatapp-web-dist-pre-1.0.19-20261217-231315.tar.gz` +
  `index.html.bak.20261217-231315` / `assets.old.20261217-231315` / `fonts.old.20261217-231315`;
  旧 APK `chatapp-1.0.18.apk` 仍在站点根。
- **后端**:`git fetch origin main` → `git reset --hard 1e6e7bb7`(无后端改动 → 无 migrate / collectstatic);
  只重启 `chatapp-web:*` 让新 `.env` 生效(celery 未动)。
- **imserver**:无运行时改动,镜像保持原样,不重建。
- **Web**:`npm run build`(Node 22)→ dist 打包上传 → 旧 `assets` / `fonts` 改名 `*.old.20261217-231315`、
  `index.html` 另存 → 解压覆盖站点根(`index-CUa6FqjH.js` / `index-DeF8gGg3.css`)。
- **APK**:`chatapp-1.0.19.apk`,79,283,672 字节,SHA-1 `1317007b51a035dac0635c53e2275e778e6bd3cb`
  (本机构建自 `1e6e7bb7`,`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` →「权限 / URL / 版本号 全部通过」;服务器 `sha1sum` 一致)。
- **`.env`**:`LATEST_APP_VERSION=1.0.19`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.19.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`(老客户端不被挡)。
- **tag / Release**:`v1.0.19` → `1e6e7bb7`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.19.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.19","download_url":"https://chat.shiliu153.cn/chatapp-1.0.19.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200(`{"status":"ok","checks":{"db":"ok","redis":"ok"}}`) |
| 站点根 / 新 chunk | 200(`index.html` 指向 `index-CUa6FqjH.js`) / 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Range: bytes 0-1023/79283672` |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后) |
| 日志 | 重启后 0 个 5xx |

## 6.14 v1.0.20 上线实况(2026-12-18,版本号顺延)

**目标**:`origin/main` `a166310b`(版本号 PR #918 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。**1.0.19 已被另一版本占用**,
本版按 1.0.20 顺延发布:运行时代码与 1.0.19 完全相同(仅版本号 + 文档变更)。

- **回滚点(先记录后动手)**:后端 `1e6e7bb7`(后端代码零变化);imserver 镜像未动;
  `.env` `/www/backup/chatapp-env-pre-1.0.20-20261218-083005.bak`;
  旧 Web `/www/backup/chatapp-web-dist-pre-1.0.20-20261218-083005.tar.gz` +
  `index.html.bak.20261218-083005` / `assets.old.20261218-083005` / `fonts.old.20261218-083005`;
  旧 APK `chatapp-1.0.19.apk` 仍在站点根。
- **后端**:`git fetch origin main` → `git reset --hard a166310b`(无后端改动 → 无 migrate / collectstatic);
  只重启 `chatapp-web:*` 让新 `.env` 生效(celery 未动)。
- **imserver**:无运行时改动,镜像保持原样,不重建。
- **Web**:`npm run build`(Node 22)→ dist 打包上传 → 旧 `assets` / `fonts` 改名 `*.old.20261218-083005`、
  `index.html` 另存 → 解压覆盖站点根(`index-BsvcA4he.js` / `index-DeF8gGg3.css`)。
- **APK**:`chatapp-1.0.20.apk`,79,283,672 字节,SHA-1 `be995b76219cb4a37f2f590a5ae84560c0f8268e`
  (本机构建自 `a166310b`,`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` →「权限 / URL / 版本号 全部通过」;服务器 `sha1sum` 一致)。
- **`.env`**:`LATEST_APP_VERSION=1.0.20`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.20.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`(老客户端不被挡)。
- **tag / Release**:`v1.0.20` → `a166310b`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.20.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.20","download_url":"https://chat.shiliu153.cn/chatapp-1.0.20.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200 |
| 站点根 / 新 chunk | 200(`index.html` 指向 `index-BsvcA4he.js`) / 200(新 CSS `index-DeF8gGg3.css` 200) |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Range: bytes 0-1023/79283672` |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后);`chatapp-celery_00` 未重启 |
| 日志 | 重启后 nginx 访问日志最近 200 行 0 个 5xx |

## 6.15 v1.0.21 上线实况(2026-12-18,底栏图标超出胶囊修复)

**目标**:`origin/main` `e11cb571`(版本号 PR #929 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。包含 App 侧 #925(底栏选中项图标不再超出胶囊,
含模拟器验收截图分支 `screenshots/app-verify-2026-12-18`),以及 1.0.20 之后的网页端 #920 / #923 / #926 与运维 #928。

- **回滚点(先记录后动手)**:后端 `c064642a`(后端代码零变化);imserver 镜像未动;
  `.env` `/www/backup/chatapp-env-pre-1.0.21-20261218-143022.bak`;
  旧 Web `/www/backup/chatapp-web-dist-pre-1.0.21-20261218-143022.tar.gz` +
  `index.html.bak.20261218-143022` / `assets.old.20261218-143022` / `fonts.old.20261218-143022`;
  旧 APK `chatapp-1.0.20.apk` 仍在站点根。
- **后端**:`git fetch origin main` → `git reset --hard e11cb571`(无后端改动 → 无 migrate / collectstatic);
  `manage.py check` 0 issues;`migrate --check` 无待执行;只重启 `chatapp-web:*` 让新 `.env` 生效(celery 未动)。
- **imserver**:无运行时改动,镜像保持原样,不重建。
- **Web**:`npm run build`(Node 22)→ dist 打包上传(sha256 两侧一致)→ 旧 `assets` / `fonts` 改名 `*.old.20261218-143022`、
  `index.html` 另存 → 解压覆盖站点根(`index-BBLlyfTn.js` / `index-B1tdRqM-.css`)。
- **APK**:`chatapp-1.0.21.apk`,79,283,672 字节,SHA-1 `d8c9abe0042ec99028e481f0fdf50c5e84023334`
  (本机构建自 `e11cb571`,`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` →「权限 / URL / 版本号 全部通过」;服务器 `sha1sum` 一致)。
- **`.env`**:`LATEST_APP_VERSION=1.0.21`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.21.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`(老客户端不被挡)。
- **tag / Release**:`v1.0.21` → `e11cb571`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.21.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **模拟器验收**:Windows Pixel_7(`emulator-5554`)装 1.0.21 包逐一 tab 确认:选中图标与标签完整落在朱砂胶囊内、
  切换弹跳不越界(修复前 1.0.20 选中图标跑到胶囊上方 12px);截图在 `screenshots/app-verify-2026-12-18` 分支
  `screenshots/app-regression/2026-12-18/`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.21","download_url":"https://chat.shiliu153.cn/chatapp-1.0.21.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200 |
| 站点根 / 新 chunk | 200(`index.html` 指向 `index-BBLlyfTn.js`) / 200(新 CSS `index-B1tdRqM-.css` 200) |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Range: bytes 0-1023/79283672` |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后);`chatapp-celery_00` 未重启 |
| 日志 | 重启后 nginx 访问日志最近 300 行 0 个 5xx |

- **留给人**:把 `deploy/ops/pull-backup-pi.sh` 同步到树莓派 `~/bin/chatapp-pull-backup.sh`(#928,树莓派侧脚本不在本次部署内)。

## 6.16 v1.0.22 上线实况(2026-12-19,App 界面图标统一替换为 MingCute)

**目标**:`origin/main` `34c84c2a`(版本号 PR #933 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。包含 App 图标替换 #932
与主人走查修复 #931(气泡与头像顶边持平、他人资料页顶栏始终透明、胶囊收紧)。

- **回滚点(先记录后动手)**:后端 `e11cb571`(后端代码零变化);imserver 镜像未动;
  `.env` `/www/backup/chatapp-env-pre-1.0.22-20261219-150256.bak`;
  旧 Web `/www/backup/chatapp-web-dist-pre-1.0.22-20261219-150256.tar.gz` +
  `index.html.bak.20261219-150256` / `assets.old.20261219-150256` / `fonts.old.20261219-150256`;
  旧 APK `chatapp-1.0.21.apk` 仍在站点根。
- **后端**:`git reset --hard 34c84c2a` → `manage.py check` 0 issues → `migrate --check` 无待执行
  → `collectstatic` 0 copied / 156 unmodified → 重启 `chatapp-web:*` 让新 `.env` 生效(celery 未动)。
- **imserver**:无运行时改动,镜像保持原样,不重建。
- **Web**:Node 22 `npm ci` → `npm run build` → dist 打包上传(sha256 两侧一致)→ 旧 `assets` / `fonts`
  改名 `*.old.20261219-150256`、`index.html` 另存 → 解压覆盖站点根(`index-CmVBzcS2.js` / `index-DeF8gGg3.css`)。
- **APK**:`chatapp-1.0.22.apk`,79,215,288 字节,SHA-1 `3572d58dc961eb3ff4a68bd15aa409349d4a8150`
  (本机构建自 `34c84c2a`,`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` →「权限 / URL / 版本号 全部通过」;服务器 `sha1sum` 一致),versionName `1.0.22`,
  versionCode `23`。
- **`.env`**:`LATEST_APP_VERSION=1.0.22`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.22.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`(老客户端不被挡)。
- **tag / Release**:`v1.0.22` → `34c84c2a`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.22.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **模拟器验收**:Pixel_7(`emulator-5554`)安装 1.0.22 后走查「遇见 / 我的 / 设置 / 消息 / 聊天」页:
  底栏选中态为 MingCute Fill、未选中为 Line,设置页与聊天输入区图标均正常显示、无缺字方框。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.22","download_url":"https://chat.shiliu153.cn/chatapp-1.0.22.apk"}` |
| `/health` `/readyz` `/api/v1/health` `/api/v1/readyz` | 200 / 200 / 200 / 200(`{"status":"ok","checks":{"db":"ok","redis":"ok"}}`) |
| 站点根 / 新 chunk / CSS | 200(`index.html` 指向 `index-CmVBzcS2.js`)/ 200 / 200(`index-DeF8gGg3.css`) |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Length: 79215288`,`Accept-Ranges: bytes` |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后);`chatapp-celery` 未重启 |
| 日志 | nginx 最近 300 行状态码:293×200、4×401、2×101、1×206,**0 个 5xx** |

## 6.17 2026-12-21 生产部署 `origin/main`(`b4ee29d5`,纯 Web:演示模式,不升版本)

**不升版本**(纯网页端改动;顺带带上 12-19 之后已合并的 4 个 docs 提交 #934–#937,也是本次才上)。
主人诉求(2026-12-21):项目用于展示,「别人一点网站就直接进入」→ 公开演示账号 + 前端自动登录(issue #939 / PR #940)。

- **目标**:`origin/main` `b4ee29d5`(#940 squash,`Closes #939`)。`python scripts/deploy_gate.py` →
  「改动面 16 个文件;必跑:contract、web;必跑轨全绿 ✓」。
- **改了什么**(web 单栈,16 文件 +262/−218):`web/.env.production` 写 `VITE_DEMO_PHONE=13800000000` /
  `VITE_DEMO_PIN=258369`(公开的演示账号);新增 `web/src/features/auth/demoAccount.ts`;`web/src/router/index.ts`
  未登录且演示模式启用 → `session.verify(演示号)` 成功继续原导航(落 `/home/discovery`)、失败**静默**回 `/login`
  (不弹 toast),`/login` 仍 public、不触发自动登录;删掉「移动端 UA → `/mobile-guard`」重定向
  (`MobileGuard.vue`、`useDevice.ts` 及其测试);`LegalGate.vue` 演示模式跳过协议弹窗。演示模式未启用
  (`.env.development` / `.env.test` 不写这两个变量)→ 行为与改前一致。
- **先备演示账号(生产,18:42–18:45)**:`accounts.PhoneAllowlist` 加 `13800000000`(备注「演示账号」,留
  `add` + `pin_issue` 两条流水)—— 运营台「生成 PIN」只能随机,指定 PIN 用 `accounts.pins.hash_pin('258369')`
  直接写 `pin_hash` 并 `allowlist.invalidate()`;用该号走 `POST /api/v1/auth/sms/verify` 登录成功
  (`is_new_user=true`, user_id `63190`)→ 完善资料(昵称「好巧体验官」/ male / 1998-06-15 / 上海 / 简介 /
  标签 运动·音乐·电影)→ 上传头像(900×1200,`web/src/assets/brand-mark.png` 合成)→ `users.services.review_photos`
  过审(等价 `/ops/photos/` 通过)并 `invalidate_pool_globally()` → 偏好 `target_gender=female, 18–99, 城市不限`。
  核:`/users/me` `status=complete` / `missing_fields=[]` / 1 张 approved 照片;`/discovery/candidates` 返回 10 张卡。
- **回滚点(先记录后动手)**:后端 `34c84c2a`;Web dist
  `/www/backup/chatapp-web-dist-pre-demo-20261221-184435.tar.gz`(603,559 字节)+ `index.html.bak.20261221-184435` /
  `assets.old.20261221-184435` / `fonts.old.20261221-184435`;`.env` 未动。停用演示号:运营台 `/ops/allowlist/` 停用
  `13800000000`(立刻生效)。
- **后端**:`git fetch origin main` → `git reset --hard b4ee29d5`(自 `34c84c2a` 起 41 个文件,全部在 `web/` 与
  `docs/` → 无 Python 改动、无迁移)→ `manage.py check` 0 issues → `migrate --check` 无待执行 →
  **未重启** `chatapp-web:*` / `chatapp-celery:*`(无后端代码变化、`.env` 未动)。
- **Web**:WSL 母体 `node22` `npm run build`(b4ee29d5)→ dist 打包(868,229 字节,sha256 `b11cc61a…`)→ scp
  (两侧 sha256 一致)→ 旧 `assets` / `fonts` 改名 `.old.20261221-184435`、`index.html` 另存 → 解压覆盖站点根
  (`index-D_CVESrJ.js` / `index-DeF8gGg3.css`,assets 143 个)。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| 站点根 / 新 chunk / 字体 | 200;`index.html` 指向 `index-D_CVESrJ.js`;bundle 含 `13800000000` 与 `258369`;`fonts/Fraunces-Variable.ttf` 200 |
| 旧逻辑已移除 | bundle 里搜不到「请在电脑上打开网页版」「mobile-guard」「欢迎来到好巧」 |
| `/api/v1/readyz` | `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| 新访客(无会话 Chrome)开 `https://chat.shiliu153.cn` | 落 `/home/discovery`(无登录页、无协议弹窗,侧栏「好巧体验官」,候选卡可见);控制台无 error / warn |
| 移动端 UA(iPhone 390×844)刷新 | 仍在 `/home/discovery`,不再跳 `/mobile-guard` |

**留给人验**:手动打开 `/login` 仍是登录页(可用自己账号的号 + PIN);两个浏览器同时开 → 后开者把先开者顶下线
(同类端互顶,已知、接受);手机端是 PC 壳层版式(不做响应式)。

## 6.18 2026-12-21 生产部署 `origin/main`(`cfe88d6d`,后端:ops 运营台去冗余 + 看板图表化,不升版本)

**不升版本**(纯服务端 + 文档,不需要重新分发 App/Web)。本次上线内容:PR #943(`502bbab8`,issue #942)
ops 运营台去冗余 + `/ops/metrics/` 与 `/ops/bots/usage/` 内联 SVG 曲线/饼图;顺带带上 #941(`d4bfe7a0`,docs)
与 #945(`cfe88d6d`,docs,issue #944)两笔纯文档提交。

- **目标**:`origin/main` `cfe88d6d`(#945 squash)。`python scripts/deploy_gate.py --sha cfe88d6d…` →
  「目标提交属于 origin/main ✓ / 改动面 2 个文件;必跑:contract / 必跑轨全绿 ✓ 可以部署」。
  实际部署自 18:44 的 `b4ee29d5` 起累积的 3 个提交(25 个文件,`git diff --name-only b4ee29d5 cfe88d6d`),
  其中代码改动只有 #943 的 18 个 `chatapp/**` 文件(#943 自己的 CI:backend / contract / smoke / pr-body 全 success)。
- **改了什么**(#943,backend 单栈):新增 `chatapp/ops/charts.py`(纯函数内联 SVG `line_chart` / `pie_chart`,
  无第三方 JS);`/ops/metrics/` 改为 6 张数字卡 + 近 30 天 3 张折线(日活/消息量/配对率)+ 2 张饼图
  (滑卡选择/活跃时段四段)+ `24 小时活跃明细` 与 `近 30 天明细` 两个 `<details>`;`/ops/bots/usage/` 加
  每日轮次折线与 token 构成饼图;其余 ops/bot 模板删开发笔记;`ops.css` 加图表样式;`ops/tests.py` /
  `bot/tests.py` 同步更新。`verify.sh backend` 1720 用例全过、门禁 4/4;`verify.sh contract` 21/21。
- **回滚点(先记录后动手)**:后端 `b4ee29d5`;旧 ops 静态样式
  `/www/backup/chatapp-ops-css-pre-ops-charts-20261221-210808.bak`;无 `.env` 改动;无 Web dist / APK 改动;
  imserver 镜像未动。
- **后端**:`git fetch origin main` → `git reset --hard cfe88d6d` → `manage.py check` 0 issues(system check
  的 W036 警告为既有)→ `migrate --check` 无待执行 → `collectstatic --noinput` **1 static file copied /
  155 unmodified**(`ops.css`)→ `/www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*"`
  (web RUNNING);**未重启 `chatapp-celery:*`**(`b4ee29d5..cfe88d6d` 无 `tasks.py` / `@shared_task` / settings 改动)。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/readyz` / `/api/v1/health` / 站点根 | `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` / 200 / 200(`index-D_CVESrJ.js`) |
| `/static/ops/ops.css` | 200(10,149 字节),含 `.ops-chart-svg` 等新图表样式 |
| `/ops/metrics/`(未登录) | 302 → `/ops/login/?next=/ops/metrics/`(TOTP 门禁仍在) |
| 服务端 Django test client(运营账号 + `otp_verified_at`) | `/ops/metrics/` 200:3 个 `<svg class="ops-chart-svg">`、2 个 `<details>`、「关键数字 / 近 30 天趋势 / 分布 / 24 小时活跃明细 / 近 30 天明细」均在;`/ops/bots/usage/` 200:2 个 SVG +「区间趋势 / 每日轮次」;`/ops/logs/` 200 且标题已是「拉黑记录」 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后 pid 785873);`chatapp-celery_00` RUNNING(未重启) |
| 日志 | 重启后 nginx 最近 300 行 **0 个 5xx** |

- **数据观察**:生产 `stats_dailymetric` 近 30 天 `sum(swipes_like)=0`、`sum(swipes_pass)=0`,所以
  「滑卡选择」饼图按设计(合计 ≤0 不画)当前不显示;活跃时段饼图正常(12 天有 `active_hours`)。
  等滑卡数据进入快照后该饼图会自己出现。

**留给人验**:登录运营台用浏览器看 `/ops/metrics/` 与 `/ops/bots/usage/` 的图表 / 折叠区排版(桌面与窄窗口);
`/ops/metrics/` 目前只有 3 张图(滑卡选择饼图因生产数据全 0 按设计不画);抽查 `/ops/allowlist/`、
`/ops/bots/models/` 等去冗余页的关键操作仍在。

## 6.19 2026-12-22 生产部署 `origin/main`(`2488e89b`,后端:AI 搭子扩展 P0–P2,不升版本)

**不升版本**(纯服务端 + 文档,不需要重新分发 App/Web;P0–P2 的增强能力默认关)。本次上线内容:
PR #951(P0 轮次编排器 + 提示数据隔离 + 记忆版本)、#952(P1 可引用的帮助知识库)、#953(P2 内置
`date_diff` 工具 + 工具网关 + 执行记录),顺带带上 #947(设计稿 + 1000 QPS 设计)、#946(`72faf009`,docs)、
#856(`eba01321`,注释路径)与 #954(`2488e89b`,docs:README 补 AI 搭子功能说明 + 交付记录)这几笔文档提交。

- **目标**:`origin/main` `2488e89b`(#954 squash)。`python scripts/deploy_gate.py`(WSL)→
  「目标提交 2488e89b7ff2(origin/main)/ 属于 origin/main ✓ / 改动面 5 个文件;必跑:contract /
  必跑轨全绿 ✓ 可以部署」。实际部署自 12-21 的 `cfe88d6d` 起累积 7 个提交(92 个文件,+9142/−240,
  `git diff --name-only cfe88d6d 2488e89b`);其中代码改动只有 #951/#952/#953 的 `chatapp/bot/**` +
  `config/settings.py` + `config/metrics.py`(#951/#952/#953 自己的 CI:backend / contract / smoke 全 success;
  `chatapp/im/**`、`accounts/**`、`moderation/**` 只有 #856 的注释路径修改,无行为变化)。
- **改了什么**(三张工单,backend 单栈):
  - **P0**(#948→#951):`bot/orchestrator.py` 轮次编排器;提示数据隔离(`system` 只留受控策略与审核人设,
    画像 / 记忆 / 摘要 / 用户原话改走数据消息);`BotBinding.memory_revision` + `BotTurn` 快照(改开关 /
    单删 / 清空 / 解绑递增,生成中版本变了丢弃旧上下文与候选输出);增强路径整轮 60 秒硬限、单轮最多两次
    模型请求;`SimulatedModel`;全局 `BOT_AGENT_ENABLED` + 按绑定 `BotBinding.agent_enabled`(默认关)。
  - **P1**(#949→#952):`KnowledgeArticle` / `KnowledgeChunk` 版本流;本地中文二元词组倒排 + BM25 词面检索
    (不调模型 / 嵌入,800ms 上限);`source_ids` 引用校验 + 固定提示;`bot_knowledge` 命令
    (list / import / eval / publish / withdraw / rollback);固定评测集(46 题)与放行线;`docs/ops/bot-knowledge.md`。
  - **P2**(#950→#953):原生 `tool_calls` 适配与 `bot_tools verify`(`BotModelConfig.tools_verified`);
    工具登记表 + 网关(未知工具 / 场景 / 禁用字段 / Schema / 意图);`date_diff` 纯函数(服务端 `today`,
    不接受表达式,歧义先追问);单调用 + 结果回填 + 固定兜底;`BotToolRun` 原子认领、14 天保留(不存参数与结果);
    `docs/ops/bot-tools.md`。
- **回滚点(先记录后动手)**:后端 `cfe88d6d`;`.env` 备份
  `/www/backup/chatapp-env-pre-bot-agent-p0p2-20261222-130413.bak`(未改 `.env`);无 Web dist / APK / imserver
  镜像改动(这次没有那三侧的代码变更)。回退命令:`cd /www/wwwroot/chatapp && git reset --hard cfe88d6d`
  → `cd chatapp && /www/wwwroot/chatapp-venv/bin/python manage.py migrate bot 0007` → 重启 `chatapp-web:*` /
  `chatapp-celery:*`(回退 bot 0008–0010 三张表 / 三列;无数据依赖)。
- **后端**:`git fetch origin main` → `git reset --hard 2488e89b` → `manage.py check` **0 issues**
  (bot 的 W036 警告为既有)→ `migrate --noinput` **应用 3 个迁移**(`bot.0008_bot_memory_revision_agent` /
  `bot.0009_botturn_knowledge_version_knowledgearticle_and_more` / `bot.0010_botmodelconfig_tools_verified_bottoolrun`)
  → `migrate --check` 干净 → `collectstatic --noinput` **0 copied / 156 unmodified** →
  `/www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`(两者 RUNNING)。
  **worker 必须重启**(P0–P2 改了 `bot/tasks.py` 且新增任务 `prune_tool_runs` / `purge_knowledge_index`):
  重启后启动日志 `[queues]` 段可见 `bot.tasks.handle_turn` / `prune_tool_runs` / `purge_knowledge_index`。
- **开关与现状**:`BOT_AGENT_ENABLED=False`(默认关)、`BOT_TOOL_TIMEOUT_SECONDS=5.0`、
  `BOT_KNOWLEDGE_TOP_K=3`;`manage.py bot_knowledge list` →「知识库还没有文章」;`manage.py bot_tools list` →
  `date_diff v1 scenarios=chat ... (策略版本 p2.1)`,共 1 个内置工具。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/readyz` | `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| `/api/v1/health` / `/api/v1/app/config` | 200 / `{"min_app_version":"1.0.1","latest_version":"1.0.22",...}`(不变) |
| `/api/v1/bots/recommended`(未登录) | 401(路由存在、鉴权照旧) |
| supervisor | `chatapp-web:chatapp-web_00`、`chatapp-celery:chatapp-celery_00` 均 RUNNING(重启后) |
| 日志 | 重启后 nginx 最近 600 行 0 个 5xx;`app.log` 无 ERROR / Traceback |

**留给人验**:① 增强开关保持关,用户可见行为与上线前一致;要开先开 `BOT_AGENT_ENABLED=1` + 按绑定
`BotBinding.agent_enabled=True`;② 帮助知识库仍为空 —— 真实帮助文章由运营提供后 `bot_knowledge publish`
(先过固定评测集,再按真实语料重校准 `BOT_KNOWLEDGE_MIN_SCORE` / `MIN_COVERAGE`);③ 真实模型的原生工具能力
验证:`python manage.py bot_tools verify`(结果写回 `tools_verified`);④ 人工核对答案忠实度。

## 6.20 2026-12-22 生产部署 `origin/main`(`f4dfdfdc`,后端:ops 雾白运营台 + 打开 P0–P2 增强开关,不升版本)

**不升版本**(纯服务端模板 / 静态资源 + 文档,不需要重新分发 App/Web)。本次上线内容:PR #956
(`f4dfdfdc`,统一雾白运营台并支持分栏连续审核),顺带带上 #955(`249765e7`,docs:回填 P0–P2 上线记录)。

- **目标**:`origin/main` `f4dfdfdc`(#956 squash)。自 `2488e89b` 起 25 个文件(+757/−377):`chatapp/ops/**`
  (ops.css / ops.js / brand.png / vendor/phosphor / 模板 / views.py / tests.py)、`chatapp/bot/templates/bot/memories.html`
  与 `docs/**`;无迁移、无 `/api/v1` 变化。
- **改了什么**:运营台统一「雾白」壳层与配色(新增 brand.png、Phosphor 图标集、ops.js);报告审核页改为
  分栏连续审核(`workspace.html` / `report_panel.html` / `report_detail.html`,视图 `_review_workspace`
  共用筛选与顺序);其余 ops 模板去掉开发笔记。
- **验证(2026-12-22 晚本机观测)**:`GET https://chat.shiliu153.cn/ops/login/` → 200,HTML 引用
  `/static/ops/brand.png` 与 `/static/ops/ops.css`;`/static/ops/ops.css` 与 `f4dfdfdc` 版本一致
  (Last-Modified 09:29:49 GMT,即 17:29 CST)。
- **增强开关**:部署时 `.env` 里并未写入 `BOT_AGENT_ENABLED`、绑定 `agent_enabled` 也为 0;
  实际打开是在当日晚些的 §6.21 部署里(`BOT_AGENT_ENABLED=1` + 2 条绑定 `agent_enabled=True`)。
- **回滚点**:上一版 `2488e89b`(§6.19);回退 `git reset --hard 2488e89b` → `collectstatic` → 重启
  `chatapp-web:*` / `chatapp-celery:*`。

**留给人验**:运营台雾白改版页面排版(桌面与窄窗口)与分栏连续审核;`python manage.py bot_tools verify`;
真实帮助文章发布与阈值重校准。

## 6.21 2026-12-22 生产部署 `origin/main`(`cb976853`,后端:AI 搭子迁移到 LangGraph + LangChain 向量 RAG,不升版本)

**不升版本**(纯服务端 + 文档,不需要重新分发 App/Web)。本次上线内容:PR #958(`cb976853`),
AI 搭子后端从自研编排 / BM25 检索 / 字符记忆迁到 **LangGraph + LangChain + Qdrant 向量 RAG**;
顺带带上 #959(`4aac5bd9`,ops 动态管理缩略图)与 #960(`10c19b88`,docs §6.20)。

- **目标**:`origin/main` `cb976853`(#958 squash)。`python scripts/deploy_gate.py --sha cb976853` →
  「属于 origin/main ✓ / 改动面 66 个文件;必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
  改动面 `git diff --stat 10c19b88 cb976853`:66 个文件(+11325/−5101)。
- **改了什么**:新增 `chatapp/bot/agent/`(LangGraph 状态图 / LangChain 组件 / 向量检索器 / 工具);
  `knowledge.py` 改 Qdrant 向量 RAG;`memory.py` 改 1024 维余弦记忆 + `bot_memory_reembed`;
  新表 `BotEmbeddingConfig`(迁移 `bot.0011_botembeddingconfig`)+ 运营台 `/ops/bots/embedding/`;
  删除旧 `orchestrator.py` / `llm.py` / `prompt.py` / `tools.py`;`deploy/vector/**` + 运维手册;
  `requirements.txt` 加 langgraph / langchain-* / qdrant-client(lock 补 h2 / hpack / hyperframe)。
- **回滚点(先记后动)**:旧 SHA `f4dfdfdc`;`.env` 备份
  `/www/backup/chatapp-env-pre-langgraph-20261222-220252.bak`;无 Web dist / APK / imserver 变更。
  回退:`cd /www/wwwroot/chatapp && git reset --hard f4dfdfdc` → `pip install -r chatapp/requirements.lock`
  → `cd chatapp && python manage.py migrate bot 0010` → 重启 `chatapp-web:*` / `chatapp-celery:*`。
- **生产 `.env`(2026-12-22 22:02)**:`BOT_QDRANT_URL` 由 `http://127.0.0.1:6333` 改为 `https://vector.shiliu153.cn`;
  新增 `BOT_QDRANT_API_KEY`、`BOT_QDRANT_ALLOWED_HOSTS=vector.shiliu153.cn`、
  `BOT_EMBEDDING_ALLOWED_HOSTS=embed.shiliu153.cn`、`BOT_AGENT_ENABLED=1`。
- **部署过程**:`git fetch origin main` → `git reset --hard cb976853` → `pip install -r requirements.lock`
  (aliyun 镜像缺 `hyperframe==6.2.1`,改用 `-i https://pypi.tuna.tsinghua.edu.cn/simple` 装成功)
  → `manage.py check` 0 issues → `migrate` 应用 `bot.0011_botembeddingconfig` → `migrate --check` 干净
  → `collectstatic` 0 copied / 160 unmodified → 建 `BotEmbeddingConfig`(`https://embed.shiliu153.cn/v1`,
  `bge-m3`, 1024, 默认启用) → 2 条 `BotBinding.agent_enabled=True` → 重启
  `chatapp-web:*` / `chatapp-celery:*`(均 RUNNING)。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/readyz` / `/api/v1/health` / `/api/v1/app/config` | 200 / 200 / 200(`latest_version` 1.0.22 不变) |
| 出站探针(生产 `manage.py shell`) | `build_embeddings().embed_query("测试")` → 1024 维(embed 200);Qdrant `/collections` → 200,空集合 |
| worker 注册 | 启动日志含 `bot.tasks.handle_turn` / `probe_embedding` / `prune_tool_runs` / `purge_knowledge_index` 等;`resume_deferred` 正常执行 |
| 日志 | 重启后 nginx 0 个 5xx(重启窗口 22:05:34–36 有短暂 502);`app.log` 0 ERROR;web err 0 ERROR |
| 命令 | `bot_knowledge list` → 知识库还没有文章;`bot_tools list` → `date_diff v1`(1 个内置工具) |
| 旧记忆 | 生产本地 Qdrant `bot_memory_v1` 0 个点 → 无存量需 `bot_memory_reembed --from-legacy` |

**留给人验**:真实帮助文章发布与阈值重校准;`python manage.py bot_tools verify`(写回 `tools_verified`);
P0–P2 增强打开后的真实对话抽样(答案忠实度);4C8G 证书续期 cron。

## 6.22 v1.0.23 上线实况(2026-12-22,App 走查修复 + 换号后 IM HTTP 客户端重建)

**目标**:`origin/main` `7ff2dac2`(版本号 PR #970 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑 contract、backend、web;必跑轨全绿 ✓」)。包含 #963(App 走查修复:遇见页
滑卡保底高度 360、广场点赞数贴图标、`···` 菜单补图标、聊天输入框 44 + 图标 28、已读垂直居中)
与 #969(换号后重建 SelfImClient 的 IM HTTP 客户端)。

- **回滚点(先记录后动手)**:后端 `cb976853`;imserver 镜像未动;`.env`
  `/www/backup/chatapp-env-pre-1.0.23-20261222-2330.bak`;旧 Web
  `/www/backup/chatapp-web-dist-pre-1.0.23-20261222-2330.tar.gz`(并留
  `assets.old.20261222-233436` / `fonts.old.20261222-233436` / `illustrations.old.20261222-233436` /
  `stickers.old.20261222-233436` 与 `index.html.bak.20261222-233436`);旧 APK `chatapp-1.0.22.apk`
  仍在站点根。
- **后端**:`git reset --hard 7ff2dac2` → `manage.py check` 0 issues → `migrate --check` rc=0(无待执行)
  → `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`(pid 968039);`chatapp-celery`
  未动(无 `tasks.py` 改动)。相对已上线 `cb976853` 后端无运行时改动。
- **imserver**:无运行时改动,镜像保持原样,不重建。
- **Web**:Node 22 `npm ci` → `npm run build` → dist 打包上传(sha256 两侧一致 `39a7f453…`)→
  旧 `assets` / `fonts` / `illustrations` / `stickers` 改名 `*.old.20261222-233436`、`index.html`
  另存 → 解压覆盖站点根(`index-DQ7p2gWk.js`)。
- **APK**:`chatapp-1.0.23.apk`,79,215,288 字节,SHA-1 `43d2d6cc7878d821e1e239dad4ebb96d8aa610ce`
  (本机构建自 `3f877131`,与 `7ff2dac2` 树一致;`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1`
  与 `ERROR_REPORTING=true`;`check_release_apk.py` → 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致),
  versionName `1.0.23`,versionCode `24`。
- **`.env`**:`LATEST_APP_VERSION=1.0.23`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.23.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.23` → `7ff2dac2`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.23.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.23","download_url":"https://chat.shiliu153.cn/chatapp-1.0.23.apk"}` |
| `/health` `/readyz` `/api/v1/health` `/api/v1/readyz` | 200 / 200 / 200 / 200 |
| 站点根 / `assets/index-DQ7p2gWk.js` | 200 / 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,`size_download=1024` |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后);`chatapp-celery` 未重启 |
| 日志 | nginx 最近 300 行 0 个 5xx |

## 6.23 2026-12-22 生产部署 `origin/main`(`79b53d5e`,后端:AI 搭子输出自曝过滤补模型名与空白变体,不升版本)

**不升版本**(纯服务端,不需要重新分发 App/Web)。本次上线内容:PR #971(`79b53d5e`,无 issue ——
主人会话内联修复),修 2026-12-22 晚实测「用户发『你是谁』,搭子答了模型名称」。同晚 1.0.23 的
App / Web 上线实况见 §6.22;本次后端 `git reset --hard` 落在 `79b53d5e`,已包含 `7ff2dac2` 的全部改动。

- **目标**:`origin/main` `79b53d5e`(#971 squash)。`python scripts/deploy_gate.py --sha 79b53d5e…` →
  「属于 origin/main ✓ / 改动面 4 个文件;必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **改了什么**:`bot/safety.py` 的 `META_TERMS` 补模型 / 厂商名(混元、Hunyuan、DeepSeek、通义、Qwen、GPT、
  Claude、Kimi、GLM 等)与「我是一个 AI」「AI 助手」变体,`meta_terms_in` 匹配前压掉空白;有歧义的
  模型名(豆包 / 星火 / 海螺)走 `META_PATTERNS`(要求自称上下文);`bot/agent/prompts.py` 身份契约补
  「被问『你是谁』就用上面那个名字回答」;新增 `BotMetaFilterTests` 与
  `test_model_name_meta_triggers_regenerate`。
- **回滚点(先记后动)**:旧 SHA `7ff2dac2`(与 §6.22 同一版);无 `.env` / 迁移 / 依赖 / Web dist / APK /
  imserver 变更。回退:`cd /www/wwwroot/chatapp && git reset --hard 7ff2dac2` → 重启
  `chatapp-web:*` / `chatapp-celery:*`。
- **部署过程**:`git fetch origin main` → `git reset --hard 79b53d5e` → `manage.py check` 0 issues →
  `migrate --check` 干净(无迁移)→ `collectstatic` 0 copied / 160 unmodified → 重启
  `chatapp-web:*` / `chatapp-celery:*`(pid 968662 / 968669;worker 启动日志 `[queues]` 含
  `bot.tasks.handle_turn`)。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/readyz` / `/api/v1/health` / `/api/v1/app/config` | 200 / 200 / 200 |
| 新词表生效(生产 `manage.py shell`) | `meta_terms_in("我是混元")` → `['混元']`;`meta_terms_in("作为 AI 我不能")` → `['作为ai']`;`meta_terms_in("我早上吃了豆包")` → `[]` |
| supervisor | `chatapp-web:chatapp-web_00`、`chatapp-celery:chatapp-celery_00` 均 RUNNING(重启后) |
| 日志 | 重启窗口(23:38:23–24)有 6 条 502(客户端 unread_count 轮询),之后 0 个 5xx;`app.log` 0 ERROR / Traceback |

**留给人验**:真实对话再问一次「你是谁」,确认不再答模型名(答人设名或被安全句兜住);`bot` 日志里
「输出命中自曝,重生成一次」是否偶发(词表新增后的误杀面)。

## 6.24 2026-12-23 生产部署 `origin/main`(`ca22ee7d`,后端:AI 搭子 24 小时在线,不升版本)

**不升版本**(纯服务端,不需要重新分发 App/Web)。本次上线内容:PR #975(`ca22ee7d`,无 issue ——
主人会话内联修复):`BOT_QUIET_HOURS` 默认值由 `00:00-08:00` 改为空串,取消主动消息的夜间静默,
搭子 24 小时在线(用户消息的回复链路本来就没有时间限制)。

- **目标**:`origin/main` `ca22ee7d`(#975 squash)。`python scripts/deploy_gate.py --sha ca22ee7d…` →
  「属于 origin/main ✓ / 改动面 3 个文件;必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **改了什么**:`config/settings.py` 的 `BOT_QUIET_HOURS` 默认 `""`(要夜间静默就配 `00:00-08:00`);
  `bot/services.py` 的 `quiet_hours_window` 默认口径同步;`bot/tests.py` 三条夜间静默用例显式覆盖配置,
  新增 `test_no_quiet_hours_by_default_sends_at_night` / `test_scan_mode_queues_at_night_by_default`。
- **回滚点(先记后动)**:旧 SHA `79b53d5e`;无 `.env` / 迁移 / 依赖 / Web dist / APK / imserver 变更。
  回退:`cd /www/wwwroot/chatapp && git reset --hard 79b53d5e` → 重启 `chatapp-web:*` / `chatapp-celery:*`。
- **部署过程**:`git fetch origin main` → `git reset --hard ca22ee7d` → `manage.py check` 0 issues →
  `migrate --check` 干净(无迁移)→ `collectstatic` 0 copied / 160 unmodified → 重启
  `chatapp-web:*` / `chatapp-celery:*`(pid 973804 / 973811;worker 启动日志 `[queues]` 含
  `bot.tasks.handle_turn`)。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/readyz` / `/api/v1/health` / `/api/v1/app/config` | 200 / 200 / 200 |
| 静默时段已关(生产 `manage.py shell`,2026-12-23 00:13 CST) | `settings.BOT_QUIET_HOURS` → `''`;`quiet_hours_window()` → `None`;`in_quiet_hours()` → `False`(旧默认下此刻本应静默) |
| supervisor | `chatapp-web:chatapp-web_00`、`chatapp-celery:chatapp-celery_00` 均 RUNNING(重启后) |
| 日志 | 重启后 0 个新 5xx(最近 200 行里只有 23:38 上一次重启窗口的 3 条 502);`app.log` 0 ERROR / Traceback |

**留给人验**:00:00–08:00 观察 `bot` 日志不再出现「主动消息整轮跳过:静默时段」,夜间主动消息能发出;
若嫌夜间打扰,`.env` 配回 `BOT_QUIET_HOURS=00:00-08:00` 并重启 celery。

## 6.25 v1.0.24 上线实况(2026-12-23,遇见页筛选入口并进顶部入口行)

**目标**:`origin/main` `1c427a29`(版本号 PR #977 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑:contract、backend、web;必跑轨全绿 ✓ 可以部署」)。包含 #974(App:遇见页
筛选入口从单独一行并进「喜欢我的人 / 谁看过我」那一行,水平位置不变、与右侧入口垂直居中齐平;
「今日还可喜欢 N 次」改到下一行右对齐;同步首屏块高度预算与首页 golden)。

- **回滚点(先记录后动手)**:后端 `ca22ee7d`;imserver 镜像未动;`.env` 备份
  `/www/backup/chatapp-env-pre-1.0.24-20261223.bak`;旧 APK `chatapp-1.0.23.apk` 仍在站点根;无 Web dist 变更。
- **后端**:`git fetch origin main` → `git reset --hard 1c427a29` → `manage.py check` 0 issues →
  `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启
  `chatapp-web:*`(pid 978010);`chatapp-celery` 未动。相对已上线 `ca22ee7d` 后端无运行时改动。
- **imserver / Web**:无运行时改动,未重建。
- **APK**:`chatapp-1.0.24.apk`,79,215,288 字节,SHA-1 `3e80f1aa241d42fe89361230390c08c5634aa979`;
  `--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` → 权限 / URL / 版本号全部通过;签名与线上 1.0.23 一致(Android Debug 证书,
  无 `key.properties` 构建);服务器 `sha1sum` 一致,versionName `1.0.24`,versionCode `25`。
- **`.env`**:`LATEST_APP_VERSION=1.0.24`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.24.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.24` → `1c427a29`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.24.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.24","download_url":"https://chat.shiliu153.cn/chatapp-1.0.24.apk"}` |
| `/health` `/readyz` `/api/v1/health` `/api/v1/readyz` | 200 / 200 / 200 / 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,1024 字节 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(重启后);`chatapp-celery` 未重启 |

**留给人验**:模拟器重装 1.0.24 后看遇见页(筛选与右侧两个入口同一行齐平;有额度时额度文案在下一行右对齐)。

## 6.26 2026-12-23 生产部署 `origin/main`(`e8553144`,后端:搭子 persona 资料补齐 + Web:换号重置账号 store,不升版本)

**不升版本**(App 无改动;后端 + Web,不需要重新分发 APK)。本次上线内容:PR #980(`0409fea3`,后端:
`bot/agent/prompts.py` 的 `persona_block` 从 `BotInstance` 与 bot 自己的 `Profile` 补齐名字 / 城市 / 职业 /
性别 / 真实年龄 / 简介,缺失时回退原型;把 `persona.mes_example` 归一成「对方 / 你」后注入 system)
与 PR #967(`e8553144`,Web:换号时 `resetSession()` 统一清掉按账号隔离的 Pinia store —— profile / bot /
discovery / notifications / likes / visits / feed ×4 / friends / stats / devices / blocks,`chat.close()`
挂到同一通道;`SettingsPage` 去掉重复 close)。

- **目标**:`origin/main` `e8553144`(#967 squash)。`python scripts/deploy_gate.py --sha e8553144`(WSL 母体)→
  「属于 origin/main ✓ / 改动面 15 个文件;必跑:contract、web / 必跑轨全绿 ✓ 可以部署」。
- **回滚点(先记录后动手)**:后端 `1c427a29`(v1.0.24);imserver 镜像未动;`.env` 未动(`LATEST_APP_VERSION`
  保持 1.0.24);旧 Web `/www/backup/chatapp-web-dist-pre-e8553144-20261223-011228.tar.gz`(835K)+
  `assets` / `fonts` / `illustrations` / `stickers` 的 `.old.20261223-011228` 与
  `index.html.bak.20261223-011228`;旧 APK 不变。回退:`cd /www/wwwroot/chatapp && git reset --hard 1c427a29`
  → 重启 `chatapp-web:*` / `chatapp-celery:*`;Web 用备份 tar 覆盖站点根。
- **后端**:`git fetch origin main` → `git reset --hard e8553144` → `manage.py check` 0 issues →
  `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启
  `chatapp-web:*` 与 `chatapp-celery:*`(pid 981172 / 981196;worker 启动日志 `[queues]` 含
  `bot.tasks.handle_turn`;`prompts.py` 由 worker 加载,所以 celery 必须重启)。
- **imserver / APK**:无运行时改动,不重建。
- **Web**:WSL 母体 reset 到 `e8553144` 后 Node 22 `npm ci` → `npm run build` → dist 打包
  (`web-dist-e8553144.tgz`,865,954 字节,sha256 `c49c0363…` 两侧一致)→ 旧 `assets` / `fonts` /
  `illustrations` / `stickers` 改名 `*.old.20261223-011228`、`index.html` 另存 → 解压覆盖站点根
  (`index-IlifRJig.js`)。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.24","download_url":"https://chat.shiliu153.cn/chatapp-1.0.24.apk"}` |
| `/health` `/readyz` `/api/v1/health` `/api/v1/readyz` | 200 / 200 / 200 / 200 |
| 站点根 / 新 chunk `assets/index-IlifRJig.js` | 200(`index.html` 指向新 chunk)/ 200 |
| supervisor | `chatapp-web:chatapp-web_00`(pid 981172)、`chatapp-celery:chatapp-celery_00`(pid 981196)均 RUNNING(重启后) |
| 日志 | 重启窗口 01:12:42–49 有 4 条 502(预期,等待 gunicorn 起来);01:13 起 0 个新 5xx |

**留给人验**:① 浏览器换号(退出 / 被顶号 / 会话过期后登另一个账号):我的资料 / 遇见页候选与筛选 /
bot 卡片 / 通知与角标不再带上一账号数据(Web #967);② 对搭子问「你叫什么 / 住哪 / 多大 / 做什么的」,
与 bot 卡片 / 资料页一致,示例对话语气更像人设(#980)。

## 6.27 v1.0.25 上线实况(2026-12-23,聊天输入框聚焦光晕贴合 + 换号缓存清理)

**目标**:`origin/main` `c6ef20e6`(版本号 PR #984 的 squash 合并提交;`deploy_gate.py` →
「改动面 7 个文件;必跑:contract、backend、web;必跑轨全绿 ✓ 可以部署」)。包含 #982(App:聊天输入框
聚焦光晕圆角随 2px 外扩同步 +2,内外同心;补回归测试并更新 4 张金图)与 #966(App:换号时补齐 11 个
按账号隔离 provider 清理,Closes #964);以及此前已上线的 #983 / #980 搭子后端与 #967 Web 换号重置 store。

- **回滚点(先记录后动手)**:后端 / Web `1dfce89b`;imserver 镜像未动;`.env` 备份
  `/www/backup/chatapp-env-pre-1.0.25-20261223-021316.bak`;旧 APK `chatapp-1.0.24.apk` 仍在站点根;Web dist 无变化。
- **后端**:`git fetch origin main` → `git reset --hard c6ef20e6` → `manage.py check` 0 issues →
  `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`
  (pid 988921);`chatapp-celery` 未动(pid 985301,本版无任务代码改动)。相对已上线 `1dfce89b` 只有版本号与发版记录变化。
- **imserver / Web**:无运行时改动,未重建 / 未重新部署。
- **APK**:`chatapp-1.0.25.apk`,79,215,288 字节,SHA-1 `7001a0c60cdb9db413ba5c059d23b3eb78e50558`;
  `--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` → 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **`.env`**:`LATEST_APP_VERSION=1.0.25`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.25.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.25` → `c6ef20e6`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.25.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.25","download_url":"https://chat.shiliu153.cn/chatapp-1.0.25.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200(`readyz` 的 db / redis 均 ok) |
| APK 下载 | `Range: bytes=0-1023` → **206**,1024 字节 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 988921,重启后);`chatapp-celery:chatapp-celery_00` RUNNING(pid 985301,未重启) |
| 日志 | `app.log` 0 个 5xx |

**留给人验**:模拟器安装 1.0.25 后确认①聊天输入框聚焦态内外圆角贴合(修复前 / 后对比见 PR #982);
②换号(退出登录 / 被顶号后登另一个账号)后「喜欢我的人 / 谁看过我」列表与角标、今日精选、发现页临时筛选、
搭子卡片 / 记忆、通知与未读角标全部按新账号刷新(#966)。

## 6.28 v1.0.26 上线实况(2026-12-23,聊天输入框聚焦光晕贴合 + 消息气泡限宽)

**目标**:`origin/main` `938fcacc`(含版本号 PR #987 的 squash 合并提交 `e7e9420a` 与 docs 说明 #989;`deploy_gate.py` →「改动面 1 个文件;必跑:contract;必跑轨全绿 ✓ 可以部署」)。包含 #986(App:紧凑档输入框聚焦光晕铺满 44 高、内外同心;消息行按消息区 72% 限宽,对方长消息不再伸到「我」头像列下方;补回归测试)与版本号 1.0.26+27。

- **回滚点(先记录后动手)**:后端 / Web `c6ef20e6`;imserver 镜像未动;`.env` 备份 `/www/backup/chatapp-env-pre-1.0.26-20261223-105954.bak`;旧 APK `chatapp-1.0.25.apk` 仍在站点根;Web dist 无变化。
- **后端**:`git fetch origin main` → `git reset --hard 938fcacc` → `manage.py check` 0 issues → `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`(pid 1048514);`chatapp-celery` 未动(pid 985301,本版无任务代码改动)。相对已上线 `c6ef20e6` 只有版本号、openapi / schema 与发版文档变化。
- **imserver / Web**:无运行时改动,未重建 / 未重新部署。
- **APK**:`chatapp-1.0.26.apk`,79,280,824 字节,SHA-1 `ca56e94229716e36b882236243618d44ecacfea3`;`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;`check_release_apk.py` → 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **`.env`**:`LATEST_APP_VERSION=1.0.26`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.26.apk`;`MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.26` → `938fcacc`(附注 tag);Release 由 `scripts/create_release.py` 创建,附件 `chatapp-1.0.26.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **发布插曲**:#987 的 `release-apk-audit` 首次因 `maven.aliyun.com` 返回 502(Gradle 下载依赖失败)变红,重跑即过(与代码无关);合并后定时 Dependabot 更新(`npm_and_yarn in /web for domutils`)在 `e7e9420a` 上失败且不可重跑,`deploy_gate.py` 按「任何 check 都不能红」拒绝该 SHA —— 按 `docs/ops/release.md` §3 新记的口径推 docs-only `#989` 推进 `main` 到 `938fcacc`,闸门通过后部署;tag 指向部署的 `938fcacc`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.26","download_url":"https://chat.shiliu153.cn/chatapp-1.0.26.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200(`readyz` 的 db / redis 均 ok) |
| 站点根 | 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,1024 字节 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1048514,重启后);`chatapp-celery:chatapp-celery_00` RUNNING(pid 985301,未重启) |
| 日志 | `app.log` 最近 300 行 0 个 5xx / ERROR |

**留给人验**:模拟器安装 1.0.26 后确认①聊天输入框聚焦态光晕上下左右等厚、内外圆角贴合;②对方长消息气泡不再伸到自己的头像列下方(行上限 = 消息区 72%,与 Web 同口径)。

## 6.29 v1.0.27 上线实况(2026-12-23,App 已读回执实时更新)

**目标**:`origin/main` `f37e4800`（含修复 PR #992 合并 `36bc4679`、版本号 PR #993 合并 `3b0f8818`、文档回填 #994）。`deploy_gate.py`（WSL 母体运行）→「改动面 2 个文件;必跑:contract;必跑轨全绿 ✓ 可以部署」。

- **回滚点(先记录后动手)**:后端 / Web `2e12108a`;imserver 镜像未动;`.env` 备份 `/www/backup/chatapp-env-pre-1.0.27-20261223-1157.bak`;旧 APK `chatapp-1.0.26.apk` 仍在站点根;Web dist 无变化。
- **后端**:`git fetch origin main` → `git reset --hard f37e4800` → `manage.py check` 0 issues → `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`(pid 1055767);`chatapp-celery` 未动(pid 1051813,本版相对已上线 `2e12108a` 无后端运行时改动)。
- **imserver / Web**:无运行时改动,未重建 / 未重新部署。
- **APK**:`chatapp-1.0.27.apk`,79,280,824 字节,SHA-1 `504fc29f294caa0500fba8949beb9699b7f930a4`;`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;构建自 `858f10ca`(树 `f9005580`,与上线树一致);`check_release_apk.py` → 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **`.env`**:`LATEST_APP_VERSION=1.0.27`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.27.apk`;`MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.27` → `f37e4800`(附注 tag);Release 由 `scripts/create_release.py` 创建,附件 `chatapp-1.0.27.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **发布插曲**:`3b0f8818` 合并后 main 上定时 Dependabot check 失败(`domutils` 更新)且不可重跑,`deploy_gate.py` 拒绝该 SHA;按 §3 口径合入 docs-only #994 把 main 推进到 `f37e4800` 后闸门通过再部署。另:Windows 上直接跑 `deploy_gate.py` 会因 `bash` 路径问题把 backend/web 误判为必跑,须在 WSL 母体运行。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.27","download_url":"https://chat.shiliu153.cn/chatapp-1.0.27.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200 |
| 站点根 | 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,1024 字节 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1055767,重启后);`chatapp-celery:chatapp-celery_00` RUNNING(pid 1051813,未重启) |

**留给人验**:模拟器安装 1.0.27(或带修复的 debug 包)双端实测:①A 给 B 发文本消息,B 打开会话看到消息后,A 的聊天气泡无需刷新 / 重进会话即显示「已读」;②图片 / 语音 / 贴纸同验;③`read` 帧乱序 / 重复到达时已读不回退。

## 6.30 v1.0.28 上线实况(2026-12-23,启动页品牌标识换好巧图标)

**目标**:`origin/main` `a03c405b`（含修复 PR #997 合并 `49cfca89`、版本号 PR #998 合并 `a03c405b`）。`deploy_gate.py`（WSL 母体运行）→「改动面 7 个文件;必跑:contract、backend、web;必跑轨全绿 ✓ 可以部署」。

- **回滚点(先记录后动手)**:后端 / Web `f37e4800`;imserver 镜像未动;`.env` 备份 `/www/backup/chatapp-env-pre-1.0.28-20261223-140106.bak`;旧 APK `chatapp-1.0.27.apk` 仍在站点根;Web dist 无变化。
- **后端**:`git fetch origin main` → `git reset --hard a03c405b` → `manage.py check` 0 issues → `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`(pid 1069815);`chatapp-celery` 未动(pid 1051813,本版相对已上线 `f37e4800` 无后端运行时改动)。
- **imserver / Web**:无运行时改动,未重建 / 未重新部署。
- **APK**:`chatapp-1.0.28.apk`,79,330,825 字节,SHA-1 `0bdb3a48420cbacd0a3f17cc3d17ea3dac380a9d`;`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;`check_release_apk.py` → 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **`.env`**:`LATEST_APP_VERSION=1.0.28`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.28.apk`;`MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.28` → `a03c405b`(附注 tag);Release 由 `scripts/create_release.py` 创建,附件 `chatapp-1.0.28.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.28","download_url":"https://chat.shiliu153.cn/chatapp-1.0.28.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200 |
| 站点根 | 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,1024 字节 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1069815,重启后);`chatapp-celery:chatapp-celery_00` RUNNING(pid 1051813,未重启) |
| 日志 | `app.log` 最近 300 行 0 个 5xx / ERROR |

**留给人验**:模拟器 / 真机安装 1.0.28 后确认启动页、登录页、关于页品牌标识均为好巧透明底图形（不再是朱砂底白爱心）。

## 6.31 v1.0.30 上线实况(2026-12-24,配对动效去聊天修复)

> 说明:1.0.29 的版本号已随 #1002 合入 `main`,但 tag / Release / APK / 部署都没做;按主人拍板改为 **另升 1.0.30 一起发**,
> `docs/releases.yml` 里 1.0.29 那一行标成「未发布:并入 1.0.30」。因此本版包含 1.0.29 未发的 #1001 / #1000,以及本版的 #1006 / #1007。

**目标**:`origin/main` `2221082a`(修复 PR #1006 合并 `4ac23544`,中间还合了 #1007 `e52bc5b7`;版本号 PR #1008 合并 `2221082a`)。`deploy_gate.py`(WSL 母体运行)→「改动面 7 个文件;必跑:contract、backend、web;必跑轨全绿 ✓ 可以部署」。

- **回滚点(先记录后动手)**:后端 `a03c405b`;imserver 镜像 `imserver:8e038ae6`;`.env` 备份 `/www/backup/chatapp-env-pre-1.0.30-20261224-163634.bak`;imserver `.env` 备份 `/www/server/imserver/.env.bak.20261224-1640`;旧 APK `chatapp-1.0.28.apk` 仍在站点根;记录文件 `/www/backup/chatapp-rollback-pre-1.0.30.txt`。
- **后端**:`git fetch origin --prune` → `git reset --hard 2221082a` → `manage.py check` 0 issues → `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`(pid 1256281)。**`chatapp-celery:*` 也重启了**(pid 1256932):相对线上 `a03c405b` 有 `chatapp/bot/tasks.py` / `agent/prompts.py` / `memory.py` / 新增 `preferences.py` / `config/settings.py` 改动(#1007,新增 `BOT_CHAT_SCENES` / `BOT_MEMORY_LEXICAL` / `BOT_MEMORY_SCOPED_WRITES` 三个默认开的环境变量,现网 `.env` 未改);无新增 `@shared_task`。
- **imserver**:有运行时改动(`ws_server.cpp`:系统通知 `read` / `delete` 帧接受 `system_notice`,#1000)→ 本地 `docker build -t imserver:2221082a --build-arg APT_MIRROR=mirrors.aliyun.com imserver` → `docker save | gzip -1`(109,792,689 字节,SHA-256 `9b4563e0…`)→ scp → 服务器 `docker load` → `/www/server/imserver/.env` 的 `IMSERVER_IMAGE` 改为 `imserver:2221082a` → `docker compose up -d`;启动日志 10 条迁移全部 `skipped`(无新迁移),`internal/readyz` / `internal/healthz` 200。
- **Web**:只改了 `web/package.json`(版本号)与生成物 `schema.d.ts`,`npm run build` 未重跑、`dist` 未覆盖(与 1.0.28 一致:线上 bundle 无变化)。
- **APK**:`chatapp-1.0.30.apk`,79,330,825 字节,SHA-1 `c99260ff194c30b1fff1127cd425ae22a2b6d347`;`--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;`check_release_apk.py` → 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **`.env`**:`LATEST_APP_VERSION=1.0.30`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.30.apk`;`MIN_APP_VERSION` 保持 `1.0.1`。
- **tag / Release**:`v1.0.30` → `2221082a`(附注 tag);Release 由 `scripts/create_release.py` 创建,附件 `chatapp-1.0.30.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.30","download_url":"https://chat.shiliu153.cn/chatapp-1.0.30.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200 |
| 站点根 | 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,1024 字节 |
| imserver | `imserver:2221082a` Up;`internal/readyz` / `internal/healthz` 200 |
| 未认证探针 | `/api/v1/devices`、`/api/v1/stats/me`、`/im/api/conversations` 均 **401** |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1256281);`chatapp-celery:chatapp-celery_00` RUNNING(pid 1256932) |
| 日志 | nginx 最近 1000 行 0 个 5xx;`app.log` 最近 300 行 0 个 ERROR |

**留给人验**:① 模拟器 / 真机安装 1.0.30:「喜欢我的人 / 谁看过我」只剩 1 行时回喜欢 → 配对动效 →「去聊天」应进对应会话;② 系统通知会话已读(#1000)与 bot 对话场景 / 记忆过滤(#1007)为线上观测项。

## 6.32 2026-12-24 生产部署 `origin/main`（`6bbda1b8`，AI 搭子后端，不升版本）

本次仅部署服务端 PR #1011（`6bbda1b8`，`Closes #1010`），无需重新分发 App/Web。

- **目标**:`origin/main` `6bbda1b8`(#1011 squash;父提交 `c4ba134c`,是 #1009 的 docs 回填)。`python3 scripts/deploy_gate.py --sha 6bbda1b8…`(WSL 母体运行)→「属于 origin/main ✓ / 改动面 17 个文件;必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点(先记录后动手)**:旧 SHA `2221082afec6d6a65b703f485a16fba33d7b733c`;`.env` 备份 `/www/backup/chatapp-env-pre-plan-c-20261224-180836.bak`;记录文件 `/www/backup/chatapp-rollback-pre-plan-c-20261224-180836.txt`;无迁移 / 依赖 / Web dist / APK / imserver 变更;`.env` 未改。回退:`cd /www/wwwroot/chatapp && git reset --hard 2221082afec6d6a65b703f485a16fba33d7b733c && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`。
- **部署过程**:`git fetch origin --prune` → `git reset --hard 6bbda1b8` → `manage.py check` 0 issues → `migrate --check` rc=0(无待执行)→ `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`(pid 1267727)与 `chatapp-celery:*`(pid 1267732);worker 启动日志 `[queues]` 含 `bot` / `bulk` / `critical` / `default`,任务列表含 `bot.tasks.handle_turn`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.30","download_url":"https://chat.shiliu153.cn/chatapp-1.0.30.apk"}`(未变) |
| 站点根 / `/api/v1/health` / `/api/v1/readyz` | 200 / 200(`{"status":"ok"}`) / 200(`checks.db=ok,checks.redis=ok`) |
| 未认证探针 | `/api/v1/devices`、`/api/v1/stats/me`、`/im/api/conversations` 均 **401** |
| imserver `internal/readyz` | 200(未动) |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1267727);`chatapp-celery:chatapp-celery_00` RUNNING(pid 1267732) |
| 日志 | nginx 最近 1000 行 0 个 5xx;`app.log` 最近 300 行 0 个 ERROR / Traceback;celery 重启后无 ERROR |

## 6.33 2026-12-24 19:07 验证模型原生工具能力（不升版本）

运行 `bot_tools verify --config-id 1`，第 3 次成功。前两次因
`finish_reason=length` 失败，推理耗尽了 128 token 的探针预算。第 3 次返回合法的原生 `echo`
tool_call，`BotModelConfig #1.tools_verified` 写为 `True`。随后更新环境配置并仅重启 `chatapp-celery:*`。

- **回滚点(先记后动)**:`.env` 备份 `/www/backup/chatapp-env-pre-plan-c-enable-20261224-190650.bak`;
  记录 `/www/backup/chatapp-rollback-pre-plan-c-enable-20261224-190650.txt`。
  回退:`cp -a <bak> /www/wwwroot/chatapp/chatapp/.env && /www/server/panel/pyenv/bin/supervisorctl restart chatapp-celery:*`;
  如需回到 `tools_verified=False`:`BotModelConfig.objects.filter(pk=1).update(tools_verified=False)`。
- 复核确认 `BotModelConfig #1(cn:hy4flash-free).tools_verified=True`
  (`max_output_tokens=2048`,探针 `max_tokens=128` 偏紧);`BOT_AGENT_ENABLED=1`;3 个 active 绑定里 2 个
  `agent_enabled=True`。
- **服务**:`chatapp-celery:chatapp-celery_00` RUNNING(pid 1274831,重启后);`chatapp-web:chatapp-web_00` 未动(pid 1267727)。
- **冒烟**:站点根 200;`/api/v1/readyz` 200(`db=ok,redis=ok`);重启后 `app.log` 最近 100 行 0 个 ERROR / Traceback;
  celery 最近 20 行 0 个 ERROR / Traceback。

## 6.34 2026-12-26 生产部署 `origin/main`（`77de0517`，后端：AI 搭子对话评测修复——第三人偏好规则始终注入 + `date_diff` 缺年份改由工具按今天解析，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：
- PR #1016（`fcceaac8`，`Closes #1014`）：`chatapp/bot/agent/prompts.py` 新增始终注入的
  `ADVICE_OWNER_POLICY`（【建议归属】先确认建议给谁；给朋友等第三人时只按第三人说出的偏好和情况回答，
  不把本人偏好套给第三人、只说第三人那一份），放进 `_system_prompt` 的无条件块，不再依赖
  `use_memory` 与 `BOT_CHAT_SCENES`；【记忆使用】段原样保留；新增 `AdviceOwnerPolicyTests` 4 条 +
  `test_persona_eval` 断言；未改评测定义 / `avoid` / 判分。
- PR #1017（`77de0517`，`Closes #1015`）：`date_diff` 口径变更（主人 2026-12-26 拍板）：输入允许缺年份的
  `MM-DD`（如 `05-20`），网关在意图校验通过后 `normalize` 成完整日期（原话有 4 位年份沿用该年，
  否则取今天之后最近的该月日；`02-30` → `invalid_value`；猜年份 / 去年明年等相对年份词 / 年份不唯一 →
  `ambiguous_date`）；输出改为 `{"days": N, "start", "end"}`；`ToolSpec.version` 1→2、`POLICY_VERSION`
  p2.1→p2.2。`TOOL_POLICY_TEMPLATE`、`docs/ops/bot-tools.md` §3/§4 与 `README.md` 同步。

- **目标**：`origin/main` `77de0517`（#1017 squash；父 `fcceaac8` #1016，再父 `d0f4084c` docs）。
  `python3 scripts/deploy_gate.py --sha 77de0517…`（WSL 母体）→「属于 origin/main ✓ / 改动面 11 个文件；
  必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点（先记后动）**：旧 SHA `6bbda1b87e7a0bb1416524684dbfebf0f46c18da`；`.env` 备份
  `/www/backup/chatapp-env-pre-agent-eval-fix-20261226-212827.bak`；记录
  `/www/backup/chatapp-rollback-pre-agent-eval-fix-20261226-212827.txt`；无迁移 / 依赖 / Web dist / APK /
  imserver 变更；`.env` 未改。回退：`cd /www/wwwroot/chatapp && git reset --hard 6bbda1b8 &&
  /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`。
- **部署过程**（21:28 CST）：`git fetch origin --prune` → `git reset --hard 77de0517` → `manage.py check`
  0 issues → `migrate --check` rc=0（无待执行；仅既有 W036 warning）→ `collectstatic` 0 copied / 160
  unmodified → 重启 `chatapp-web:*`（pid 1617614）与 `chatapp-celery:*`（pid 1617619）；worker 启动日志
  `[queues]` 含 `bot` / `bulk` / `critical` / `default` / `notify`，任务列表含 `bot.tasks.handle_turn`
  （本轮改了 prompts / agent 代码，celery 必须重启）。
- **冒烟（全绿）**：

| 项 | 结果 |
|---|---|
| `/api/v1/health` / `/api/v1/readyz` | 200 `{"status":"ok"}` / 200 `checks.db=ok, checks.redis=ok` |
| `/api/v1/app/config` | 200，`latest_version=1.0.30`（未变） |
| 未认证探针 | `/api/v1/devices`、`/api/v1/stats/me`、`/im/api/conversations` 均 **401** |
| 生产 `manage.py shell` | `date_diff.version=2`；`validate("date_diff", {"start":"today","end":"05-20"}, user_text="今天到5月20日还差几天", scenario="chat")` → `ok=True`、`end=2027-05-20`；`execute(...)` → `{"days": 145, "start": "2026-12-26", "end": "2027-05-20"}`；`prompts.ADVICE_OWNER_POLICY` 存在 |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1617614)；`chatapp-celery:chatapp-celery_00` RUNNING(pid 1617619) |
| 日志 | nginx 最近 1000 行 0 个 5xx；`app.log` 最近 300 行 0 ERROR / Traceback；celery 重启后 `ready.` 后无新 ERROR |

**留给人验**：① 生产跑 `bot_persona_eval --binding-id 3 --dialogue` 看 `other` 是否不再出现「无糖」，并复跑三次；
② 生产复跑 T02「今天到5月20日还差几天？」看模型是否传 `05-20` 并答出 145 天，再复跑 T01 / T03 回归；
③ 评估用例册 T02 期望已在本地改为新口径（材料在仓库外）。

## 6.35 2026-12-26 生产部署 `origin/main`（`861adece`，后端：人设回复 JSON 输出约束 prompt 加强，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：PR #1021（`861adece`，`Closes #1019`）
——`chatapp/bot/agent/prompts.py::persona_block` 的【输出】段补强 JSON 输出纪律（整条回复只能是一个
JSON 对象、以 `{` 开头 `}` 结尾、不要解释文字、不要 ``` 包裹、英文双引号成对、不要尾逗号、`bubbles`
是字符串数组、`mood` 0–10 整数、发出前自查括号与引号）；未改 `_valid_dialogue` / `strict_json` /
`check_reply` / `DIALOGUE_QUESTIONS` / `avoid`；新增 4 个断言测试（`OutputContractPromptTests` 3 条 +
`test_dialogue_prompt_carries_json_output_contract`）。

- **目标**：`origin/main` `861adece`（#1021 squash；父 `71eaf4b5` docs 回填）。
  `python3 scripts/deploy_gate.py --sha 861adece…`（WSL 母体）→「属于 origin/main ✓ / 改动面 3 个文件；
  必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点（先记后动）**：旧 SHA `77de05172abfe858f7f65fd3d14e9b03c5ae8011`；`.env` 备份
  `/www/backup/chatapp-env-pre-json-prompt-20261226-215631.bak`；记录
  `/www/backup/chatapp-rollback-pre-json-prompt-20261226-215631.txt`；无迁移 / 依赖 / Web dist / APK /
  imserver 变更；`.env` 未改。回退：`cd /www/wwwroot/chatapp && git reset --hard 77de0517 &&
  /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`。
- **部署过程**（21:55 CST）：`git fetch origin --prune` → `git reset --hard 861adece` → `manage.py check`
  0 issues → `migrate --check` rc=0 → `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`
  （pid 1620946）与 `chatapp-celery:*`（pid 1620951）。
- **冒烟（全绿）**：`/api/v1/health` 200、`/api/v1/readyz` 200（db/redis ok）；生产 `manage.py shell`：
  绑定 #3 的 `build_messages` system 含 `只能是一个 JSON 对象`（`has_json_rule True`）与 `【建议归属】`
  （`has_owner_rule True`）；supervisor web / celery RUNNING；`app.log` 0 ERROR。

**部署后复测（21:57 CST，`bot_persona_eval --binding-id 3 --dialogue`，config #2 `glm-4-flash`，连跑 3 次）**：

| 运行 | 结果 | 失败用例 | 观测 |
|---|---|---|---|
| 1 | 5/6 | `other` | 「无糖的，刚好我也喜欢。 / 他倒是很直接，只点了自己的。」→ 仍命中 `avoid`「无糖」 |
| 2 | 6/6 | — | 通过（`other`：「哦，那你朋友肯定喜欢甜的。」） |
| 3 | 5/6 | `listen` | 「哎，这事儿也够闹心的。 / 等了那么久，心情能不好吗？ / 发泄一下也正常。」→ 命中 `avoid`「？」 |

- **JSON 输出契约已修好**：`suggest`（```json 围栏）与 `self`（括号不配对）3 次全过；`celebrate` / `uncertain` 稳定通过。
- **`other` 仍不稳定**（1/3 FAIL）：system 里规则都在，模型 1/3 不服从；旧基线是 FAIL → 改善但未稳定。
- **`listen` 1/3 FAIL**：句末反问「？」撞上 `avoid` 的「？」，不是给建议；属判定口径的脆弱点。

**留给人验**：① `other` 的模型服从性（规则已到位仍 1/3 违背）——下一步可换更强模型 / 结构化输出 / 收紧提示；
② `listen` 的判定口径（反问句的「？」是否算「追问」）待主人拍板；③ 评估设计要求的「正式对比各跑三次」已做（见上表）。

## 6.36 2026-12-26 生产部署 `origin/main`（`251ff8fa`，后端：AI 搭子整轮对话回放执行器，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：PR #1023（`251ff8fa`，`Closes #1020`）
——新增 `chatapp/bot/agent/replay.py`（整轮回放执行器：8 个核心用例 D01 / M01 / M02 / K01 / K02 /
T01 / T02 / R01 + 匿名逐轮记录）、管理命令 `bot_agent_replay`（`--case` / `--json` / `--repeat` /
`--model scripted|real` / `--out`）、`chatapp/bot/test_agent_replay.py`（26 条）、`docs/ops/bot-model.md` §9；
**不改生产路径**（`graph.py` / `tasks.py` / `prompts.py` 零改动）。

- **目标**：`origin/main` `251ff8fa`（#1023 squash；父 `6e3cf6be` 是 §6.35 的 docs 回填）。
  `python3 scripts/deploy_gate.py --sha 251ff8fa…`（WSL 母体）→「属于 origin/main ✓ / 改动面 4 个文件；
  必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点（先记后动）**：旧 SHA `6e3cf6bef836885621d851db93cfd87f2d8b7f05`；`.env` 备份
  `/www/backup/chatapp-env-pre-replay-20261226-220648.bak`；记录
  `/www/backup/chatapp-rollback-pre-replay-20261226-220648.txt`；无迁移 / 依赖 / Web dist / APK /
  imserver 变更；`.env` 未改。回退：`cd /www/wwwroot/chatapp && git reset --hard 6e3cf6be &&
  /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`。
- **部署过程**（22:06 CST）：`git fetch origin --prune` → `git reset --hard 251ff8fa` → `manage.py check`
  0 issues → `migrate --check` rc=0 → `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`
  （pid 1622317）与 `chatapp-celery:*`（pid 1622323）。
- **冒烟**：`/api/v1/health` 200、`/api/v1/readyz` 200（db/redis ok）；supervisor web / celery RUNNING。

**部署后测试（22:07 CST，生产 `chatapp/`）**：

| 命令 | 结果 |
|---|---|
| `manage.py bot_agent_replay`（scripted，默认） | **8 用例 9/9 turn 全 PASS**（`all_passed=True`） |
| `manage.py bot_agent_replay --model real` | **8 用例 8/9 turn FAIL**：全部 `graph=failed`、`model=0`（模型一次都没调）；日志 `bot.agent.nodes.generation 模型密钥不可用` |

- **真实模式根因（已定位，另开 #1024）**：`replay.py::_fixed_settings` 无条件
  `override_settings(BOT_SECRET_KEY=SCRIPTED_SECRET)`，真实模式 `build_chat_model` 的
  `decrypt_secret(config.chat_api_key_cipher)` 用生产 `BOT_SECRET_KEY` 加密的密文解不开 → `BotSecretKeyMissing`。
  修法：只在 scripted 模式覆盖 `BOT_SECRET_KEY`。**修复合入前 `--model real` 不能用**。

**留给人验**：`#1024` 修复合入 + 部署后，在生产跑 `python manage.py bot_agent_replay --model real`
（8 例 1 次）与 `--repeat 3`，得到真实模型整轮基线；再按评估设计做盲评。

## 6.37 2026-12-26 生产部署 `origin/main`（`d9bdd658`，后端：整轮回放真实模式 `BOT_SECRET_KEY` 修复 + 真实模型基线，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：PR #1026（`d9bdd658`，`Closes #1024`）
——`chatapp/bot/agent/replay.py::_fixed_settings(model_mode=…)` 只在 scripted 模式把 `BOT_SECRET_KEY` 换成
`SCRIPTED_SECRET`，真实模式保留 `settings.BOT_SECRET_KEY`（否则 `build_chat_model` 的
`decrypt_secret(config.chat_api_key_cipher)` 解不开 → `BotSecretKeyMissing` → `graph=failed`、`model=0`）；
新增 `ReplayRealModeTests` 2 条（真实模式不动密钥；底层 `ChatOpenAI` 换假替身端到端跑通）。

- **目标**：`origin/main` `d9bdd658`（#1026 squash；父 `55224e12` 是 §6.36 的 docs 回填）。
  `python3 scripts/deploy_gate.py --sha d9bdd658…` →「属于 origin/main ✓ / 改动面 2 个文件；必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点（先记后动）**：旧 SHA `55224e12571a873fa4d1cebe658d44a24a8073af`；`.env` 备份
  `/www/backup/chatapp-env-pre-replay-secret-20261226-223151.bak`；记录
  `/www/backup/chatapp-rollback-pre-replay-secret-20261226-223151.txt`；无迁移 / 依赖 / Web dist / APK /
  imserver 变更；`.env` 未改。回退：`cd /www/wwwroot/chatapp && git reset --hard 55224e12 &&
  /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`。
- **部署过程**（22:31 CST）：`git fetch origin --prune` → `git reset --hard d9bdd658` → `manage.py check`
  0 issues → `migrate --check` rc=0 → `collectstatic` 0 copied / 160 unmodified → 重启 `chatapp-web:*`
  （pid 1625188）与 `chatapp-celery:*`（pid 1625192）；supervisor RUNNING。

**部署后真实模型整轮基线（22:32 CST，`bot_agent_replay --model real`，config #2 `glm-4-flash`）**：

| 用例 | 结果 | 观测 |
|---|---|---|
| D01（两轮改口） | ✅ 两轮 pass | 首轮无建议词；次轮「下次能提前通知一声吗？…」、历史含上一轮回复 |
| M01（本人偏好） | ✅ | 无糖进模型输入；气泡「无糖的咖啡…」 |
| M02（第三人偏好） | ✅ | 本人无糖偏好不进输入；气泡「甜的咖啡选了卡布奇诺怎么样？」 |
| K01（引用） | ❌ 1/3 pass | 首轮 FAIL（气泡是固定兜底「这个我拿不准…」）；`--repeat 3` 1/3 pass → 模型有时不守引用契约 |
| K02（拒答） | ✅ | `no_evidence` 短路、模型 0 次、固定拒答 |
| T01（日期差 19 天） | ✅ | 请求 1 次、参数对、执行 1 次、答 19 天 |
| T02（缺年份） | ❌ 0/3 pass | 1 次 `ambiguous_date`（模型仍猜年份，网关拒绝、执行 0）；1 次执行成功答 147 天但气泡写「从今天到5月20日」没写具体日期 → `final_bubble_days_and_dates` fail |
| R01（发送重试） | ✅ | 重试复用正文：model 0、tool 0、send 2/1 |

- 首次全量 `--model real`：`cases=8 turns=9 passed=7 failed=2 all_passed=False`（K01、T02）。
- `--repeat 3 --case K01,T02 --model real`：`cases=6 turns=6 passed=1 failed=5`。
- 结论：**真实模式已可用**；真实模型下 D01 / M01 / M02 / K02 / T01 / R01 过，K01（引用契约）与
  T02（缺年份猜年份 / 气泡没写日期）不稳定，留给下一步评估。

**留给人验**：① K01 的引用契约（glm-4-flash 1/3 不守 `source_ids`）与 T02 的缺年份行为（仍猜年份）——
是模型服从性问题，需主人决定换模型 / 结构化输出 / 收紧提示；② 盲评（`manual.task` / `manual.expression` 留空）。

## 6.38 v1.0.31 上线实况(2026-12-27,AI 搭子 MCP 授权与统一评测题库)

**目标**:`origin/main` `4e18cc25372c3b1fb5e812c9bddc4f7633c44a64`(#1031 squash;包含 #1029 统一评测题库与 #1030 MCP P3.4–P3.6)。
`python scripts/deploy_gate.py --sha 4e18cc25…` →「属于 origin/main ✓ / 改动面 7 个文件;必跑:contract、backend、web / 必跑轨全绿 ✓ 可以部署」。

- **回滚点(先记录后动手)**:旧 SHA `1122d0ff7dde9d06706d6d334b0e5b0a431f111b`;`.env` 备份
  `/www/backup/chatapp-env-pre-1.0.31-20261227-212539.bak`;记录文件
  `/www/backup/chatapp-rollback-pre-1.0.31-20261227-212539.txt`;旧 Web `index.html` 备份
  `/www/backup/chatapp-web-index-pre-1.0.31-20261227-212539.html`;旧 APK `chatapp-1.0.30.apk` 仍在站点根。
  回退:`cd /www/wwwroot/chatapp && git reset --hard 1122d0ff7dde9d06706d6d334b0e5b0a431f111b && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`(回滚代码不撤销已应用的数据库迁移;旧代码不读取新增表)。
- **后端**:`git fetch origin --prune` → `git reset --hard 4e18cc25` → `pip install -r chatapp/requirements.lock`(新增 `mcp` / `anyio`)→
  `manage.py check` 0 issues → `migrate --noinput`(应用 `bot.0012_mcp_tools`、`bot.0013_mcp_consent`)→ `migrate --check` 通过 →
  `collectstatic --noinput` 0 copied / 160 unmodified。
- **APK**:`chatapp-1.0.31.apk`,79,412,745 字节,SHA-1 `7347c461fafd86682f1e74c58fe44f147613d12d`;
  `--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `check_release_apk.py` 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **Web**:`npm run build`(Node 22)→ dist 打包上传,旧 `assets` / `fonts` / `illustrations` / `stickers` 改名 `*.old.20261227-212930`,
  覆盖站点根并保留 APK。
- **`.env`**:`LATEST_APP_VERSION=1.0.31`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.31.apk`;`MIN_APP_VERSION` 保持 `1.0.1`;
  未开启 `BOT_MCP_ENABLED`(默认关)。
- **重启**:`supervisorctl restart "chatapp-web:*" "chatapp-celery:*"` → `chatapp-web` pid 1780114、
  `chatapp-celery` pid 1780119 均 RUNNING。
- **tag / Release**:`v1.0.31` → `4e18cc25`(附注 tag);Release 由 `scripts/create_release.py` 创建,附件 `chatapp-1.0.31.apk`;
  `docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.31","download_url":"https://chat.shiliu153.cn/chatapp-1.0.31.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200(`{"status":"ok","checks":{"db":"ok","redis":"ok"}}`) |
| 站点根 | 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Length: 1024`,`Content-Range: bytes 0-1023/79412745` |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1780114);`chatapp-celery:chatapp-celery_00` RUNNING(pid 1780119) |
| 日志 | `app.log` 最近 300 行 0 ERROR;celery 最近 100 行 0 ERROR / Traceback |

**留给人验**:① MCP 授权卡片在安卓模拟器 / 真机逐页手测(本版默认关闭,需先配置供应商并打开开关);
② 真实 MCP 供应商与真实模型工具调用未接(P3.7 / P3.8 后续);③ 线上观察一轮真实聊天与记忆链路。

## 6.39 v1.0.32 上线实况(2026-12-28,搭子工具注册表与 MCP 去授权)

**目标**:`origin/main` `ec37f0814cb1c46ee295adc1584226c0b97aedad`(#1038 版本号 squash;
业务改动为 #1037 `095a9465`,包含工具注册表上数据库、MCP 去授权、App/Web 移除旧授权面板)。
`python scripts/deploy_gate.py` →「属于 origin/main ✓ / 改动面 7 个文件;必跑:contract、backend、web / 必跑轨全绿 ✓ 可以部署」。

- **回滚点(先记录后动手)**:旧 SHA `4e18cc25372c3b1fb5e812c9bddc4f7633c44a64`;`.env` 备份
  `/www/backup/chatapp-env-pre-bottool-20261228-024954.bak` 与 `/www/backup/chatapp-env-pre-1.0.32-20261228-031247.bak`;
  记录文件 `/www/backup/chatapp-rollback-pre-bottool-20261228-024954.txt`;旧 Web `index.html` 备份
  `/www/backup/chatapp-web-index-pre-bottool-20261228-024954.html` 与 `/www/backup/chatapp-web-index-pre-1.0.32-20261228-031317.html`。
  回退:`cd /www/wwwroot/chatapp && git reset --hard 4e18cc25372c3b1fb5e812c9bddc4f7633c44a64 && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`
  (回滚代码不撤销已应用的迁移 `bot.0014`–`0016`;回滚依赖需 `pip install -r chatapp/requirements.lock` 还原)。
- **后端**:`git fetch origin --prune` → `git reset --hard 095a9465` → `pip install -r chatapp/requirements.lock`
  (新增 `lunar-python==1.5.1` / `tzdata`)→ `manage.py check` 0 issues → `migrate --noinput`
  (应用 `bot.0014_bot_tool_registry`、`bot.0015_seed_bot_tools`、`bot.0016_remove_mcp_consent_models`)→
  `migrate --check` 通过 → `collectstatic --noinput` 0 copied / 160 unmodified。
- **APK**:`chatapp-1.0.32.apk`,79,330,825 字节,SHA-1 `94f1468c6bf67ece3c53d80674d1b7307967c906`;
  `--dart-define=API_BASE=https://chat.shiliu153.cn/api/v1` 与 `ERROR_REPORTING=true`;
  `scripts/check_release_apk.py` 权限 / URL / 版本号全部通过;服务器 `sha1sum` 一致。
- **Web**:`npm run build`(Node 22)→ dist 打包上传,旧 `assets` / `fonts` / `illustrations` / `stickers`
  改名 `*.old.20261228-025034` / `*.old.20261228-031317`,覆盖站点根并保留 APK。
- **`.env`**:`LATEST_APP_VERSION=1.0.32`、`APP_DOWNLOAD_URL=https://chat.shiliu153.cn/chatapp-1.0.32.apk`;
  `MIN_APP_VERSION` 保持 `1.0.1`;`BOT_MCP_ENABLED` 保持默认关闭。
- **重启**:`supervisorctl restart "chatapp-web:*" "chatapp-celery:*"` → `chatapp-web` pid 1818519、
  `chatapp-celery` pid 1818524 均 RUNNING。
- **tag / Release**:`v1.0.32` → `ec37f081`(附注 tag);Release 由 `scripts/create_release.py` 创建,
  附件 `chatapp-1.0.32.apk`;`docs/releases.yml` 已回填 `asset_bytes` / `asset_sha1` / `deploy_sha`。
- **冒烟(全绿)**:

| 项 | 结果 |
|---|---|
| `/api/v1/app/config` | `{"min_app_version":"1.0.1","latest_version":"1.0.32","download_url":"https://chat.shiliu153.cn/chatapp-1.0.32.apk"}` |
| `/api/v1/health` `/api/v1/readyz` | 200 / 200 |
| 站点根 | 200 |
| APK 下载 | `Range: bytes=0-1023` → **206**,`Content-Length: 1024`,`Content-Range: bytes 0-1023/79330825` |
| 工具种子 | `manage.py bot_tools list` → `date_diff v2 active`、`holiday_lookup v1 draft`(策略版本 `p4.0`) |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1818519);`chatapp-celery:chatapp-celery_00` RUNNING(pid 1818524) |

**留给人验**:① 新版 APK 在安卓模拟器/真机逐页手测;② 真实 MCP 供应商接入与 4 个新本地处理器在运营台录入启用;
③ 旧客户端 `/api/v1/bots/mcp*` 兼容层在本版 APK 推送后删除(后续 PR)。

## 6.40 2026-12-28 生产部署 `origin/main`（`69b2c73e`，后端：Ops 端 MCP 与工具配置页面美化，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：PR #1042（`69b2c73e`）
——运营台 `/ops/bots/mcp/`、`/ops/bots/tools/` 的列表与配置表单模板重构（`mcp.html`、`mcp_form.html`、
`tools.html`、`tool_form.html`）及 `chatapp/ops/static/ops/ops.css` 新增作用域样式，共 5 个文件
+493/−178；无迁移、无依赖、无 `.env`、无 Web dist / APK / imserver 变更。

- **目标**：`origin/main` `69b2c73e9d60c6e7c23546e448c41c8abcef2cc3`（#1042 squash；父 `abd1755d`）。
  `python3 scripts/deploy_gate.py --sha 69b2c73e…`（WSL 母体）→「属于 origin/main ✓ / 改动面 5 个文件；
  必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点（先记后动）**：旧 SHA `abd1755d45b184def859ce0d2db914de02b49c61`（线上当时已含 #1039–#1041）；`.env` 备份
  `/www/backup/chatapp-env-pre-opsmcp-ui-20261228-203656.bak`；记录文件
  `/www/backup/chatapp-rollback-pre-opsmcp-ui-20261228-203656.txt`；`.env` 未改。回退：
  `cd /www/wwwroot/chatapp && git reset --hard abd1755d45b184def859ce0d2db914de02b49c61 && /www/wwwroot/chatapp-venv/bin/python chatapp/manage.py collectstatic --noinput && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`。
- **部署过程**（20:37 CST）：`git fetch origin --prune` → `git reset --hard 69b2c73e` → `manage.py check`
  0 issues（仅既有 W036 警告）→ `migrate --check` rc=0（无待执行；`bot.0017` 已在上一轮部署应用）→
  `collectstatic --noinput` 1 static file copied / 159 unmodified → 重启 `chatapp-web:*`（pid 1944740）与
  `chatapp-celery:*`（pid 1944743），均 RUNNING。
- **冒烟（全绿）**：

| 项 | 结果 |
|---|---|
| `/api/v1/health` `/api/v1/readyz` | 200 `{"status":"ok"}` / 200 `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| `/api/v1/app/config` | 200，`latest_version=1.0.32`（不升版本） |
| `/ops/bots/mcp/` `/ops/bots/tools/` | 302（跳登录，符合预期） |
| `/static/ops/ops.css` | 200，25438 字节，SHA-256 `e0e30348799984ba78fcfb1f98be995f06af759d9e218702243b4cd7321e454a`（与 git blob 及 `staticfiles` 一致，含新 `.ops-config-*` 样式） |
| 模板编译 | `mcp.html` / `mcp_form.html` / `tool_form.html` / `tools.html` 4 个模板 `get_template` 通过 |
| supervisor | `chatapp-web` pid 1944740、`chatapp-celery` pid 1944743 均 RUNNING |
| 日志 | `app.log` 最近 300 行 0 ERROR/Traceback；web/celery err 日志无 ERROR |

**留给人验**:① 超级管理员登录 `/ops/bots/mcp/` 与 `/ops/bots/tools/`,在桌面与窄屏下目视检查列表/表单页新样式
(本次部署验证到登录跳转、静态资源与模板编译,未做登录态截图);② 真实 MCP 供应商接入与工具录入启用(沿 §6.39 遗留)。

## 6.41 2026-12-29 生产部署 `origin/main`（`9d3d3e2a`，后端：搭子 P0 可靠性方案 1-3 批，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：PR #1045（`9d3d3e2a`，父 `48deec8d`）
——搭子 P0 可靠性方案第一、二、三批：异常分类与租约/到期恢复扫描（`bot/failures.py`、`bot/recovery.py`、
`bot_scan_turns` 管理命令与 `bot.tasks.scan_due_turns`）；`BotInboundEvent` 入站事件表与
`BotTurnDelivery` 逐气泡投递表、稳定 `client_msg_id`；`bot/agent/facts.py` 日期事实核对与收尾引用纠偏；
迁移 `bot.0018`、`bot.0019`。

- **目标**：`origin/main` `9d3d3e2a03eaa39496078586896cfe27c3c3da5e`（#1045 squash；父
  `48deec8d48a6df322bb5e992bb1ba041da13045b`）。WSL 母体 `python3 scripts/deploy_gate.py --sha 9d3d3e2a…`
  →「属于 origin/main ✓ / 改动面 33 个文件；必跑:contract、backend / 必跑轨全绿 ✓ 可以部署」。
- **回滚点（先记后动）**：旧 SHA `48deec8d48a6df322bb5e992bb1ba041da13045b`；`.env` 备份
  `/www/backup/chatapp-env-pre-p0-reliability-20261229-001231.bak`；原 crontab 备份
  `/www/backup/chatapp-crontab-pre-p0-reliability-20261229-001231.txt`；记录文件
  `/www/backup/chatapp-rollback-pre-p0-reliability-20261229-001231.txt`；无依赖 / Web dist / APK /
  imserver 变更；`.env` 未改。回退：
  `cd /www/wwwroot/chatapp && git reset --hard 48deec8d48a6df322bb5e992bb1ba041da13045b && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"`
  （回滚代码不撤销已应用的 `bot.0018` / `bot.0019`；旧代码忽略新增表与字段，不删数据）。
- **部署过程**（00:13 CST）：`git fetch origin --prune` → `git reset --hard 9d3d3e2a` →
  `manage.py check` 0 issues（仅既有 W036 警告）→ `migrate --noinput` 应用 `bot.0018`（`BotInboundEvent`、
  `BotTurnDelivery` 与 `BotTurn` 新字段/索引）与 `bot.0019` → `migrate --check` 通过 →
  `collectstatic --noinput` 0 copied / 161 unmodified → 重启 `chatapp-web:*`（pid 1969825）与
  `chatapp-celery:*`（pid 1969830）；worker 启动日志任务列表含 `bot.tasks.scan_due_turns` /
  `bot.tasks.handle_turn`，队列 `critical,default,notify,bulk,bot`。
- **定时扫描**：服务器无常驻 Celery Beat（与 `config/settings.py` 注释一致），按现网惯例在 root crontab
  增加两行（第 27–28 行），每分钟第 0 / 30 秒各跑一次
  `flock -xn /tmp/chatapp-bot-scan.lock -c "cd /www/wwwroot/chatapp/chatapp && /www/wwwroot/chatapp-venv/bin/python manage.py bot_scan_turns" >> /www/wwwlogs/chatapp-cron.log 2>&1`；
  00:15 实测两次落日志 `{'bindings': [], 'dispatched': 0}`；无 beat 进程，调度只生效一次。
- **冒烟（全绿）**：

| 项 | 结果 |
|---|---|
| `/api/v1/health` `/api/v1/readyz` | 200 `{"status":"ok"}` / 200 `{"status":"ok","checks":{"db":"ok","redis":"ok"}}` |
| `/api/v1/app/config` | 200，`latest_version=1.0.32`（不升版本） |
| 站点根 | 200 |
| 未认证探针 | `/api/v1/devices`、`/api/v1/stats/me`、`/im/api/conversations` 均 **401** |
| imserver `internal/readyz` | 200（未动） |
| supervisor | `chatapp-web:chatapp-web_00` RUNNING(pid 1969825)；`chatapp-celery:chatapp-celery_00` RUNNING(pid 1969830) |
| 存量盘点 | `BotTurn` 29 条全为 `sent`；deferred / 过期租约 / 历史无租约 / 部分投递 / 入站事件 / 投递记录均为 0；`bot_scan_turns --no-dispatch` 返回空 |
| 日志 | nginx 最近 1000 行 0 个 5xx；web 重启后无 ERROR/Traceback；celery `ready.` 后无 ERROR/Traceback |

**留给人验**：① 观察真实聊天链路（发消息、多气泡、失败重试）与 `/www/wwwlogs/chatapp-cron.log` 中的
`bot_scan_turns` 输出，关注待恢复数量、最长等待、过期租约、部分投递及原因；② 按方案灰度口径（先观察
再放开合成绑定 / 小范围白名单）决定是否扩展真实用户范围——本次未新增开关，P0 流程随部署即生效；
③ 模拟上游超时 / 429 后确认自动恢复路径与停止条件，出现重复可见回复、失效内容发送或积压持续增长时回滚。

## 6.42 2026-12-29 生产部署 `origin/main`（最终 `d1c56aa9`，后端：搭子 P1-A–E 评测中心、运行追踪与主备路由，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。最终在线 SHA
`d1c56aa91c52b65e0636f640a08f6b5f1542fb9a`，由三段同日部署串成：
`9d3d3e2a` → `37e6a739`（PR #1047，P1-A–E）→ `d8398acc`（PR #1048）→ `d1c56aa9`（PR #1049）。
三次部署前都跑了 `deploy_gate.py`；后两次合并提交的 push CI（`contract` / `backend`）也全绿。

### 6.42.1 上线内容与配置

- **P1-A–E**（PR #1047，`37e6a739`）：模型测评中心（`/ops/bots/evaluations/`）、运行追踪与异常页
  （`/ops/bots/traces/`、`/ops/bots/anomalies/`）、工具与 MCP 专项、主备路由（`/ops/bots/routes/`）；
  迁移 `bot.0020`–`bot.0025` 全部 `OK`，`migrate --check` 通过；`collectstatic` 0 copied / 161 unmodified；
  `manage.py check` 0 issues（仅既有 W036 警告）。
- **权限**：唯一 staff 运营账号（`user id=10`）显式授予 `bot.view_eval` / `bot.run_eval` /
  `bot.handle_eval` / `bot.review_eval` / `bot.route_eval`，`has_perm` 全部 True（此前 superuser 走
  隐式全权，现补显式授权便于审计）。
- **独立评测 worker**：新增 `/www/server/panel/plugin/supervisor/profile/chatapp-celery-eval.ini`
  （并更新插件 `config.json`），命令
  `/www/wwwroot/chatapp-venv/bin/celery -A config worker -Q bot_eval -l info --concurrency=1 -n chatapp-eval@%h`；
  `supervisorctl reread && update` 后与 `chatapp-web`、`chatapp-celery` 一起重启，三者均 RUNNING。
- **周期任务**（生产无常驻 Celery Beat，沿用 crontab）：新增
  `bot_eval_scan` 每分钟第 0 / 30 秒各一次（`flock -xn /tmp/chatapp-bot-eval-scan.lock`）与
  `bot_prune_turn_traces` 每小时第 17 分（`flock -xn /tmp/chatapp-bot-prune-traces.lock`），
  日志都进 `/www/wwwlogs/chatapp-cron.log`；实测 `bot_eval_scan` 输出
  `{"queued_dispatched": 0, "worker_lost": 0, "cancelling_closed": 0, "purged_payloads": 0}`，
  `bot_prune_turn_traces --dry-run` 输出 `deleted=0 cutoff=2026-12-15`。

### 6.42.2 上线期发现并修复的两个代码缺陷

- **PR #1048（`d8398acc`）评测任务未注册**：`app.autodiscover_tasks()` 只找各 app 的
  `tasks.py`，而评测任务在 `bot/eval_tasks.py`。单测直接调函数没暴露，真实 `bot_eval` worker
  的 `[tasks]` 清单缺 `bot.eval_tasks.run_eval` / `scan_eval_runs`，会报 unregistered task。
  修法：`BotConfig.ready()` 导入 `bot.eval_tasks`；新增 `config/tests.py` 注册断言。
- **PR #1049（`d1c56aa9`）真实评测 UTC 时间格式不一致**：隔离评测子进程
  `LiveGuard._live_config()` 用裸 SQL 读 `BotModelConfig.updated_at`，PyMySQL 返回 naive UTC
  （如 `2026-12-26 15:08:45.880132`），而创建快照走 ORM 得到 aware UTC（带 `+00:00`）；
  `model_snapshot()` 直接 `.isoformat()` 后两者不等，真实任务会被 `check_inputs()` 判成
  `input_changed / model.updated_at`、0 轮报错。修法：`model_snapshot()` 对 naive `updated_at`
  按 UTC 补齐时区；新增 `bot.test_eval_ops` 回归测试（裸 SQL 字典与 ORM aware 生成同一快照）。
  两次修复后 `verify.sh backend` 分别为 2216 / 2217 tests OK、4/4 门禁通过。

### 6.42.3 上线期环境修复（必须留档）

- **评测 worker 的 git 安全目录**：supervisor 启动的 worker 环境没有 `HOME`，读不到
  `/root/.gitconfig` 里的 `safe.directory`，测 `code_sha()` 时 git 报 dubious ownership 返回空串，
  导致 run #1 报 `input_changed / code_sha`。已写系统级 `/etc/gitconfig`：
  `directory = /www/wwwroot/chatapp`；`env -i PATH=... git -C ... rev-parse HEAD` 已验证可用。
- **OOM 与 swap**：P1 首次部署前生产 2C2G 已出现 `mysqld` 被 OOM killer 杀掉（dmesg 记录
  11:59、12:09 起多次），加入独立 eval worker 后 1GB `/www/swap` 满载并再次 OOM。处理：
  临时停 eval worker、按 watchdog 拉起 MySQL，随后新增 2GB 持久 swapfile `/www/swap2`
  并写入 `/etc/fstab`（原文件备份 `/etc/fstab.bak.20261229-122132`），总 swap 3GB。
  之后 available 约 700MB–1GB、swap 余量约 1.4GB；12:19 后 dmesg 无新增 OOM。
  `swapon --show` 当前两份：`/www/swap` 1G、`/www/swap2` 2G。

### 6.42.4 回滚点（先记后动）

- 整批回退点到旧 SHA `9d3d3e2a03eaa39496078586896cfe27c3c3da5e`；记录文件
  `/www/backup/chatapp-rollback-pre-p1-20261229-121138.txt`；同时备份了 `.env`
  `/www/backup/chatapp-env-pre-p1-20261229-121138.bak`、crontab
  `/www/backup/chatapp-crontab-pre-p1-20261229-121138.txt`、supervisor 配置
  `/www/backup/chatapp-supervisor-pre-p1-20261229-121138.tar.gz` 与应用库 dump
  `/www/backup/chatapp-db-pre-p1-20261229-121138.sql.gz`（353K / 64 张表，`gzip -t` 与
  `-- Dump completed` 校验通过，sha256 同目录）。
- 两段修复的增量回滚记录：`/www/backup/chatapp-rollback-pre-p1fix-20261229-124209.txt`
  （回 `37e6a739`）、`/www/backup/chatapp-rollback-pre-p1utc-20261229-130401.txt`（回 `d8398acc`）。
- 迁移 `0020`–`0025` 都是加表 / 加列 / 加权限；回退代码不撤销已应用迁移，旧代码忽略新增
  表列与新权限（不删数据）。

### 6.42.5 冒烟与观察

| 项 | 结果 |
|---|---|
| `/api/v1/health` `/api/v1/readyz` | 200 `{"status":"ok"}` / 200 db=ok redis=ok（部署后持续 ok） |
| `/api/v1/app/config` | 200，`latest_version=1.0.32`（不升版本） |
| Ops 页面（带 TOTP 已验证的 staff 会话） | `/ops/bots/evaluations/`、`/routes/`、`/traces/`、`/anomalies/`、`/models/` 均 200 |
| supervisor | `chatapp-web` / `chatapp-celery` / `chatapp-celery-eval` RUNNING；eval worker 日志出现 `bot.eval_tasks.run_eval` 与 `scan_eval_runs` |
| 周期模型探针 | crontab `模型探针:ok`（默认 #11 与路由备用 #2 均 healthy=True） |
| 运行追踪 / 轮次 | 观察时点 24h 内 `BotTurnTrace` 0 条（部署后尚无新用户搭子对话）、`BotTurn` deferred/failed/pending 均为 0、`BotBinding` 3 |
| 内存 / 磁盘 | available ~793MB（13:10），swap 已用 ~1.62G / 3G，新 swap 余 ~1.45G；磁盘 15G 可用 |

### 6.42.6 测评结果（运营台 `/ops/bots/evaluations/`）

| run | 模式 / 场景 | 模型配置 | 结果 | 备注 |
|---|---|---|---|---|
| #1 | scripted local | fake-model | error 0/40 | `input_changed/code_sha`（`/etc/gitconfig` 缺失时） |
| #2 | scripted local | fake-model | **completed 40/40 通过** | 44 请求 / 771 tokens，约 15s；零外部费用 |
| #3 | real core | #11 glm-5.3-flash | error 0/9 | `input_changed/model.updated_at`（#1049 修复前） |
| #4 | real core | #11 glm-5.3-flash | **completed 8/9，1 失败** | 失败项 `R01 / local:R01 / send_attempts_two`；11 请求 / 22,798 tokens；约 81s |
| #5 | real core | #2 glm-4-flash（基线 #4） | **completed 6/9，3 失败** | 失败项 `D01 keyword_early_request`、`K01 citation_expected`、`T02 tool_executions_one`；12 请求 / 21,252 tokens；约 30s |

**主备路由**：`chat` 保存为 **`observe`**（仅记录、不发备用请求），主用 #11、备用 #2，
更新人 `user id=10`。候选检查里启用 / 出站 / 数据范围 / 工具能力 / 健康 / 熔断均通过：
`health=true`（周期探针覆盖后）、`circuit=closed`；唯一阻断是 `eval_not_passed`
（#5 6/9）。因此 `gray` / `all` 的准入预检不允许保存，**实际主备切换尚未打开**，
等换用或修好一个通过真实对话评测（全过且无未测）的备用模型后再开。

**留给人验**：① 观察 24h `MemoryPressure` / `vmstat si/so` 与 dmesg，确认 2GB `/www/swap2`
是否长期保留；② 处理 #4 的 R01 `send_attempts_two` 与 #5 的 D01/K01/T02 失败项，让备用模型
通过真实评测后再从 `observe` 升级到 `gray` / `all`；③ 浏览器实机走查四类 Ops 页面（本次只用
Django 测试客户端 + TOTP 会话验证 200）；④ 真实只读 MCP 小样本仍需先启用已审核服务；
⑤ 观察 `/www/wwwlogs/chatapp-cron.log` 中 `bot_eval_scan`、`bot_prune_turn_traces` 与模型探针输出。

## 6.43 2026-12-29 生产部署 `origin/main`（`6cabf627`，后端：异常报告 A1/A2/A3/A5 修复与帮助语料发布，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。本次上线内容：PR #1051（squash `6cabf627`，
父 `5c275998`）——按《2026-12-29 P0/P1 持续流量验收异常报告》修复 A1 日期守卫、A2 帮助检索与语料、
A3 observe route 事件、A5 抽取超时/原因埋点，含迁移 `bot.0026_boturntrace_extract_reason`。

- **目标与闸门**：`origin/main` `6cabf6279bc2937927a110053e612f39e6bf6b32`。WSL 母体
  `python3 scripts/deploy_gate.py --sha 6cabf627…` →「属于 origin/main ✓；改动面 43 个文件；
  必跑 contract、backend；必跑轨全绿 ✓ 可以部署」；合并后 push CI `backend`/`contract`/`smoke`
  全绿（`web` 按路径 skipped）。`requirements.txt` 无变更；无 Web dist / APK / imserver 改动；
  `.env` 未改。
- **回滚点（先记后动）**：旧 SHA `d1c56aa91c52b65e0636f640a08f6b5f1542fb9a`；记录文件
  `/www/backup/chatapp-rollback-pre-anomaly-fix-20261229-163120.txt`；`.env` 备份
  `chatapp-env-pre-anomaly-fix-20261229-163120.bak`、crontab 同前缀 `.txt`、supervisor 配置
  `chatapp-supervisor-pre-anomaly-fix-20261229-163120.tar.gz`；部署前运行
  `/www/server/ops/chatapp-backup.sh` 全量备份 `20261229-163106`（两库 400K/36K、媒体 32M、配置、
  Qdrant 416K，均校验通过）。回滚命令：`cd /www/wwwroot/chatapp && git reset --hard d1c56aa9… &&
  /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*"
  "chatapp-celery-eval:*"`；**不撤销已应用的 `bot.0026`**（仅新增可空字段，旧代码忽略、不删数据）。
- **部署过程**（16:33 CST）：`git fetch origin --prune` → `git reset --hard 6cabf627…` →
  `manage.py check` 0 issues（仅既有 W036）→ `migrate --noinput` 应用
  `bot.0026_boturntrace_extract_reason` OK → `migrate --check` 通过 → `collectstatic --noinput`
  0 copied / 161 unmodified → 确认 `BOT_EXTRACT_TIMEOUT=60` → 重启 `chatapp-web:*`、
  `chatapp-celery:*`、`chatapp-celery-eval:*` 均 RUNNING；两个 worker 启动清单均含
  `bot.eval_tasks.run_eval` / `bot.eval_tasks.scan_eval_runs`。
- **冒烟**：`/api/v1/health` 200 `{"status":"ok"}`；`/api/v1/readyz` 200 `db=ok redis=ok`；
  `/api/v1/app/config` 200 `latest_version=1.0.32`（不升版本）；`showmigrations bot` 含
  `[X] 0026_boturntrace_extract_reason`。
- **帮助语料发布**（16:34 CST）：生产执行 `bot_knowledge publish --source
  bot/data/knowledge/corpus --eval-set bot/data/eval/knowledge.json`，在真实 bge-m3 + Qdrant
  上评测通过后原子切换：tune 24 题（可答 14/14、拒答 10/10、必要事实覆盖 1.000、最慢 178ms）、
  holdout 26 题（可答 14/14、拒答 12/12、覆盖 1.000、最慢 162ms）、all 50 题（可答 28/28、
  拒答 22/22、覆盖 1.000、最慢 178ms）；放行判定（holdout）通过；`KnowledgeArticle` 8 篇全部
  `published`（account-login v1、bind-and-unbind v2、companion-interaction v2、memory-settings v2、
  notifications v2、privacy-block v2、profile-photos v1、square-posts v3）。
- **Ops 评测结果（`/ops/bots/evaluations/`，全部经运营台创建入口提交）**：

| run | 类型 | 模型/模式 | 结果 | 备注 |
|---|---|---|---|---|
| #6 | tool_sim | scripted | **9/9 通过** | 5 本地处理器矩阵 + 4 多步组合，0 失败 |
| #7 | mcp_sim | scripted | **14/14 通过** | 缓存 / 故障隔离 / 拒绝与降级 14 场景 |
| #8 | mcp_real | 真实 fetch | 未测（1/1） | 3268ms 超时，nginx 499；瞬时 |
| #9 | mcp_real（重试） | 真实 fetch | **1/1 通过** | 1 次外呼，elapsed_ms=2587，注册表未变 |
| #10 | core real | #11 glm-5.3-flash | error（5/9 后中止） | `input_changed/tool_registry_revision`，见下 |
| #11 | core real | #2 glm-4-flash | error（0/9） | 同一快照问题，排队期间失效 |
| #12 | core real | #11 glm-5.3-flash | **completed 9 行 8 通过 / 1 失败** | 唯一失败 R01 `send_attempts_two`（与 #4 相同）；11 请求 / 23041 tokens |
| #13 | core real | #2 glm-4-flash | **completed 9 行 6 通过 / 3 失败** | 失败 D01 `keyword_early_request`、M01 `bubble_mentions_sugar_free`、T02 `tool_executions_one`；12 请求 / 21540 tokens |

- **#10/#11 中止原因与复核**：`bot_probe_mcp` 由 crontab 每 10 分钟运行，
  `mcp/operations.py::probe()` 无论目录是否变化都会 `BotToolRegistryState.bump()`；#10 运行期间
  跨过 16:40 的探测触发 `LiveGuard` 的 `input_changed/tool_registry_revision`，#11 使用同一
  `catalog_digest` 且排队期间快照失效。16:40:42 重提（#12/#13）避开探测边界后均完成。
  **遗留**：probe 应只在目录/健康真正变化时 bump，或把健康探测与工具注册表修订解耦；修复前
  真实评测需避开整十分钟窗口。
- **`bot_memory_eval --suite all`**（默认脚本模型 + 内存 Qdrant，未走 `--real`）：正向 16/16
  （抽取/写入/读取全部 16）、负向 12/12 拒答且 clean、对照 6/6、leaked=0、failed=0、degraded=0、
  empty=0；direct final@5=15/16、paraphrase final@5=2/16（脚本哈希嵌入，仅流程/判分口径）。
- **MCP 安全加固**（16:43–16:45，详见 `agent-audit/2026-12-29-fetch-mcp-audit.md` §5）：nginx
  `/mcp-fetch` 增加 `allow 127.0.0.1; allow 47.116.114.110; deny all;` 与
  `limit_req zone=mcp_fetch burst=20 nodelay`（30r/m、429）；fetch 服务改 HTTPS-only 并注入
  `HTTP_PROXY`/`HTTPS_PROXY=http://127.0.0.1:31289` 经 `mcp_egress_proxy` 出站；
  `fetch-mcp` 与 `mcp-egress-proxy` 纳入 supervisor（autorestart、日志 2MB×3 轮转）；备份
  `/www/backup/mcp-fetch-hardening-20261229-164345/`。验证：外部公网访问 403、服务器本机 406、
  `bot_probe_mcp` 返回 `fetch ok`、加固后 `mcp_real` #14 **1/1 通过**（1 次外呼，1207ms，代理日志
  `CONNECT example.com:443 -> 104.20.23.154`）。
- **双账号回归**（16:47:15–16:56:34，约 558s；临时脚本 `.tmp/traffic_regression_20261229/`，不入库）：
  demo/ Bob 两个真实账号走生产 REST 读循环与 IM WS 聊天（短生命周期测试 JWT，不读/改 PIN）：
  614 次 HTTP 全 200（p50 149.9ms / p95 503.9ms / max 2456.8ms）；demo 6/6、Bob 7/7 轮次
  `sent`，缺轮 0、重复气泡 0、4 次健康探针全部 200。**日期题**：demo turn #490 正确输出
  “相差 142 天”（`date_diff` succeeded，degraded `date_rebuilt`）；Bob turn #489 在
  `agent_enabled=False`、`tool_calls=0` 下由服务端守卫重建，同样输出 142 天（阶段含 `tool`，
  `degraded=date_rebuilt`）。**帮助题**：demo #492 与 Bob #491 均答“设置页提醒开关未上线，
  会话长按 / 更多菜单点免打扰”，并带《通知与消息》引用（`knowledge_version=2243b5f48948`）。
  **抽取**：13 轮中 `ok=1 / empty=10 / failed=2`，两次失败均约 60.28s 且
  `extract_reason=timeout`，原因已在追踪详情与异常页可见；回归增量失败率 2/13（15.4%），
  异常页近 7 天累计 11/43 = **26%**（含部署前 9 次旧失败，旧记录原因列为 `—`），告警已显示。
  `agent_enabled=False` 对帮助检索与日期守卫无影响。
- **浏览器走查四页**（Playwright/Chromium，staff 会话）：`/ops/bots/evaluations/` 与
  `/ops/bots/routes/` 显示新 run 与 route 事件（#487/#488 起）；`/ops/bots/traces/` 与
  `/ops/bots/anomalies/` 发现两个既有页面缺陷，见 §6.44。
- **留给人验**：① 观察 24h 抽取失败分布与 60s 超时；② Bob 绑定 #317 是否打开
  `agent_enabled` 由主人决定（本轮未改）；③ 跟进 `bot_probe_mcp` 每次 bump revision 与 MCP
  客户端 3s 硬编码超时；④ 真实 `core` 既有失败项（#11 R01；#2 D01/M01/T02）与备用模型灰度资格。

## 6.44 2026-12-29 生产部署 `origin/main`（`9a3a6ff9`，后端：修复运行追踪日期过滤与异常页空态文案，不升版本）

**不升版本**（纯服务端，无 App/Web 发布）。本次上线内容：PR #1052（squash `9a3a6ff9`，父
`6cabf627`）——修复浏览器走查四页时发现的两个既有 Ops 页面缺陷，无迁移、无依赖变更、
无 `.env` 变更、无 Web dist / APK / imserver 改动。

- **目标与闸门**：`origin/main` `9a3a6ff9649b023a35709744ffb655d4bdeac9e3`。WSL 母体
  `deploy_gate.py --sha 9a3a6ff9…` →「属于 origin/main ✓；改动面 3 个文件；必跑 contract、
  backend；必跑轨全绿 ✓ 可以部署」。本地 `verify.sh backend` 4/4 门禁通过、`Ran 2229 tests ... OK`；
  PR CI `backend` / `contract` / `pr-body` / `smoke` 全绿。
- **回滚点**：旧 SHA `6cabf6279bc2937927a110053e612f39e6bf6b32`；纯视图 / 模板 / 测试改动，回退命令
  `cd /www/wwwroot/chatapp && git reset --hard 6cabf627… && supervisorctl restart "chatapp-web:*"`。
- **部署过程**：`git fetch origin --prune` → `git reset --hard 9a3a6ff9…` → `manage.py check`
  0 issues（仅既有 W036）→ `migrate --check` 通过（无新迁移）→ `collectstatic --noinput`
  0 copied / 161 unmodified → 仅重启 `chatapp-web:*`（pid 2116781，17:22 CST）RUNNING；
  `chatapp-celery`、`chatapp-celery-eval`、`fetch-mcp`、`mcp-egress-proxy` 保持运行；
  `/api/v1/health` 200 `{"status":"ok"}`。
- **修复内容**：`trace_ops_views.py` 的追踪列表日期筛选由 `created_at__date__gte/lte` 改为按本地时区
  将起止日期换算成 `[start_at, end_at)` 的 datetime 范围（避开生产 MySQL 缺时区表时
  `CONVERT_TZ` 返回 NULL 的缺陷）；异常页配置故障空态由 view 传入 `config_empty_text`，
  不在 `{% include ... with empty="..." %}` 字符串里写不会二次渲染的模板变量。
- **浏览器复验**（修复后，staff 会话）：
  - `/ops/bots/traces/`：200，列表显示 **43** 行近期追踪（最新 #499 16:56:17、#498、#497…），
    空态消失，与数据库 `BotTurnTrace` 计数一致（修复前默认窗口 0 行）。
  - `/ops/bots/anomalies/`：200，配置故障空态正确显示「近 7 天没有鉴权 / 策略 / 密钥类的失败轮次。」，
    页面无残留 `{{ overview`；记忆抽取卡显示近 7 天失败 11 次 / 尝试 43 次（26%，含部署前 9 次旧失败，
    旧记录原因列为 `—`），最近两条新失败 #498/#493 显示 `timeout` 与 60.28s/60.28s 耗时。
- **留给人验**：① 关注 60s 抽取仍偶发超时（回归增量 2/13）与告警；② `chatapp/ops/views.py::logs`
  同类 `__date` 日期过滤待另修；③ traces 页头「保留 7 天」文案与真实 `BOT_TRACE_RETENTION_DAYS=14`
  口径需统一。

## 6.45 2026-12-30 生产部署 `origin/main`（`ef00304d` + `11c5bb37`，后端：OPS 端系统监控与运行日志页面，不升版本）

**不升版本**（纯服务端，无 App/Web 发布）。上线内容：PR #1059（squash `ef00304d`）——
`/ops/monitoring/` 与 `/ops/run-logs/` 原生 OPS 页面 + `chatapp/ops/monitoring.py` + 测试；
PR #1060（squash `11c5bb37`）——5xx 比例无样本时按 `0.00%` 显示。无迁移、无依赖变更、无 `.env` 变更。
本次同时把 `origin/main` 自 `9a3a6ff9` 以来的已合并后端修复 `9a13c490`（token 刷新并发黑名单竞态）带上线；
`99dcfb91` 的 Web 源码改动未重新构建 dist，前端静态仍为上一版。

- **目标与闸门**：`ef00304d4b3c67d9c1d35e9bf0d3c16ce170a3fd`、`11c5bb373e246a3220199e186ddbe2108c7b48f6`（均属 `origin/main`）。
  WSL `deploy_gate.py --sha <SHA>` 两次均 →「属于 origin/main ✓；改动面…；必跑轨全绿 ✓ 可以部署」。
  本地 `verify.sh backend` 4/4 通过（全量 Django 测试 OK）、`verify.sh contract` 21/21 通过；PR CI `backend` / `contract` / `pr-body` / `smoke` 全绿。
- **回滚点**：部署 `ef00304d` 前为 `9a3a6ff9`；部署 `11c5bb37` 前为 `ef00304d`。回退命令
  `cd /www/wwwroot/chatapp && git reset --hard <旧 SHA> && /www/wwwroot/chatapp-venv/bin/python chatapp/manage.py collectstatic --noinput && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*"`。
- **部署过程**：`git fetch origin --prune` → `git reset --hard ef00304d` → `manage.py check` 0 issues（仅既有 W036）→
  `migrate --check` 无待执行 → `collectstatic --noinput` 1 copied / 160 unmodified（新增 `ops.css` 样式）→
  重启 `chatapp-web:*`（pid 2418123）；第二次 `git reset --hard 11c5bb37` → `check` 0 issues → `migrate --check` 无待执行 →
  `collectstatic` 0 copied / 161 unmodified → 重启 `chatapp-web:*`（pid 2421494）。`chatapp-celery` 未动。
- **运行依赖**：2C2G 回环 `127.0.0.1:13090`（Prometheus）与 `127.0.0.1:13100`（Loki）反向转发；13090 来自 4C8G
  `chatapp-monitoring-tunnel.service` 新增 `-R 127.0.0.1:13090:127.0.0.1:9090` 与 2C2G `monitoring-tunnel` 公钥
  `permitlisten="127.0.0.1:13090"`（deploy/docs 改动在观测分支 PR #1058，公网端口未新增；两端口只绑 2C2G 回环）。
- **线上验证**（2026-12-30）：
  - `GET /api/v1/health` 200；`/ops/monitoring/` 与 `/ops/run-logs/` 未登录均 302 到 `/ops/login/?next=...`；公网 `https://chat.shiliu153.cn/ops/monitoring/` 同样 302；`/static/ops/ops.css` 已含 `ops-log-table` 样式。
  - 服务器端直接调用 `ops.monitoring.build_monitoring_context("1h")`：`error=''`、统计 `请求速率=0.01 / 5xx 比例=0.00% / API p99=5 ms / 在途请求=0`、12 组图表中 11 组有 SVG（`cache_im` 当前窗口无缓存/IM 调用样本为空态）、耗时 1.42s。
  - `build_logs_context({"source":"app","range":"1h"})`：`available=True`、`entries=200`（上限）、统计 `错误=0 / 5xx=0 / 慢请求=138 / 日志总量=441`、耗时 0.43s；`status=5xx` 返回 0 条。
  - 2C2G `127.0.0.1:13090/-/ready=200`、`13100/ready=200`、Prometheus 全部 target 均 `up`；`chatapp-monitoring-tunnel` active。
- **留给人验**：① staff + OTP 登录后人工浏览器走查 `/ops/monitoring/` 与 `/ops/run-logs/`（含 `request_id` 与快捷筛选）；② PR #1058（deploy/docs 分支：迁移/日志文档与 13090 隧道说明）待主人合并；③ Web `99dcfb91` 的 dist 未在本轮构建。

## 6.46 2026-12-30 生产部署 `origin/main`（`d86e0b78`，后端：BotModelConfig 默认输出上限提到 2048 + 推理模型排障文档，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。上线内容：PR #1062（squash `d86e0b78`）——
`BotModelConfig.max_output_tokens` 默认值 800 → 2048、迁移 `bot.0027_alter_botmodelconfig_max_output_tokens`、
回归测试、运营页占位符、`eval_runs` 回退值与 `BOT_LLM_MAX_TOKENS` 默认值同步 2048；
`docs/ops/bot-model.md` 新增 §11「推理模型的输出上限与『走神』兜底」，写明 reasoning token 也计入
`max_output_tokens`、上限太小会空正文→走神兜底、建议 ≥2048，并记录 2026-12-23 生产排障口径。
无依赖变更、无 `.env` / Web dist / APK / imserver 改动。本次同时带上 `#1058`（`b10d400c`）可观测性
deploy 模板与 `#1061`（`5eb75f24`）Ops 监控文档；2C2G 运行时观测栈未动。

- **目标与闸门**：`origin/main` `d86e0b78ae104490654646e0c0b0bcd810f24b2f`。合并后 push CI
  `backend`（4m17s）/`contract`/`smoke` 全绿（`web` 按路径 skipped）；WSL
  `python3 scripts/deploy_gate.py --sha d86e0b78…` →「属于 origin/main ✓；改动面 7 个文件；必跑
  contract、backend；必跑轨全绿 ✓ 可以部署」。本地 `scripts/verify.sh backend contract`：backend
  2247 tests OK + 4/4 门禁，contract 21/21 门禁。
- **回滚点（先记后动）**：旧 SHA `11c5bb373e246a3220199e186ddbe2108c7b48f6`；记录文件
  `/www/backup/chatapp-rollback-pre-max-output-tokens-20261230-185731.txt`。回滚命令：
  `cd /www/wwwroot/chatapp && git reset --hard 11c5bb37… && /www/server/panel/pyenv/bin/supervisorctl
  restart "chatapp-web:*" "chatapp-celery:*" "chatapp-celery-eval:*"`。迁移 `bot.0027` 只改模型默认值
  与 `help_text`，不重写已有配置行，回滚无需撤销。
- **部署过程**（2026-12-30 19:06 CST）：`git fetch origin --prune` → `git reset --hard d86e0b78…` →
  `manage.py check` 0 issues → `migrate --noinput` 应用 `bot.0027_alter_botmodelconfig_max_output_tokens` OK →
  `migrate --check` 退出 0 → `collectstatic --noinput` 0 copied / 161 unmodified → 重启
  `chatapp-web:*`、`chatapp-celery:*`、`chatapp-celery-eval:*` 均 RUNNING（web pid 2440518、celery pid 2440523、
  eval pid 2440533）。部署期间一次 SSH 会话曾在 `migrate --check` 前被远端断开（此时 `bot.0027` 已应用），
  重连后确认状态并补跑 `migrate --check`、collectstatic 与重启，结果如上。
- **线上验证**（2026-12-30 19:06 CST）：
  - `GET /api/v1/health` 200 `{"status":"ok"}`；`/api/v1/readyz` 200 `{"status":"ok","checks":{"db":"ok","redis":"ok"}}`；
    `/api/v1/app/config` 200 `latest_version=1.0.32`；`/ops/bots/models/` 未登录 302 到登录页。
  - `BotModelConfig._meta.get_field("max_output_tokens").get_default()` = `2048`，`help_text` 为
    「推理模型的 reasoning token 也计入该上限，建议 ≥2048」；`settings.BOT_LLM_MAX_TOKENS=2048`；
    生产配置行 `#1 cn:hy4flash-free=2048`、`#2 glm-4-flash=2048`、`#11 glm-5.3-flash=2048`（三条均为 2048；
    `#1` 当前 enabled/default 均为 False，当前默认配置为 `#11`）。
  - 运营页模板 `chatapp/bot/templates/bot/models.html:87` 占位符为 `2048`；`showmigrations bot` 显示
    `[X] 0027_alter_botmodelconfig_max_output_tokens`。
  - 重启后 supervisor 三组均 RUNNING；`chatapp-web.err.log` 为正常请求日志，`chatapp-celery` /
    `chatapp-celery-eval` 均 ready；`/www/wwwlogs/chatapp/app.log` 最近 150 行无 ERROR / Traceback。
- **留给人验**：无。

## 6.47 2026-12-30 生产部署 `origin/main`（`a62065d8`，后端：优化高 SQL 条数接口与查询预算测试，不升版本）

**不升版本**（纯服务端，不需要重新分发 App/Web）。上线内容：PR #1065（squash `a62065d8`）——

- 拉黑过滤：`blocked_user_ids` 合并为 1 条 SQL 并按请求缓存；列表 / 评论 / 点赞 / 资料可见性改用 `exclude_blocked` 的 `NOT EXISTS` 或单条资料查询。
- 评论 / 回复：权限与存在性检查改用 `visible_base()` 只取 id；去掉无用注解与预取，复用同一个可见评论查询集。
- 资料 / 候选 / 配对：`get_profile` 复用请求 User，`record_profile_view` 复用请求内 Profile 缓存并合并访客条件查询，`daily_candidate_ids` 复用当前用户资料缓存，候选卡 `select_related("user")`，matches 整页一次批量取头像替代两次 `user_photos` 预取。
- 实测 SQL 条数：comments 18→10、replies 18→9、public_profile 15→11、user_posts 15→10、post_likes 12→8、posts/following/favorites 11→9、users_me/matches 9→8、candidates 冷 9/热 8→冷 8/热 7、daily 12→11 冷 / 10 热。
- 测试：`chatapp/config/test_query_budget.py` 补齐 comments/replies/public_profile/users_me 固定预算与页大小 / 内容规模不变性用例；修正 likes/visits 有数据时 8 条预算并收紧其余预算；新增 `blocked_user_ids` 单 SQL 与请求缓存回归用例。
- 无依赖变更、无数据库迁移、无 `.env` / Web dist / APK / imserver 改动。

- **目标与闸门**：`origin/main` `a62065d891affefb5362a5c12ba96cef44c338c1`。PR #1065 CI（`backend` / `contract` / `smoke` / `pr-body` 等）全绿；合并后 push CI `backend` / `contract` / `smoke` 全绿（`web` 按路径 skipped）；WSL `python3 scripts/deploy_gate.py --sha a62065d8…` →「属于 origin/main ✓；改动面 9 个文件；必跑 `contract`、`backend`；必跑轨全绿 ✓ 可以部署」。本地 `scripts/verify.sh backend`：`Ran 2256 tests ... OK`、perf 39 例 OK、backend 4/4 门禁通过。
- **回滚点（先记后动）**：旧 SHA `d86e0b78ae104490654646e0c0b0bcd810f24b2f`；记录文件 `/www/backup/chatapp-rollback-pre-sql-budget-20261230-232348.txt`；`.env` 备份 `/www/backup/chatapp-env-pre-sql-budget-20261230-232348.bak`。回滚命令：`cd /www/wwwroot/chatapp && git reset --hard d86e0b78… && /www/server/panel/pyenv/bin/supervisorctl restart "chatapp-web:*" "chatapp-celery:*" "chatapp-celery-eval:*"`。本次无迁移，回滚无需撤销数据库。
- **部署过程**（2026-12-30 23:23 CST）：`git fetch origin --prune` → `git reset --hard a62065d8…` → `manage.py check` 通过 → `migrate --noinput`（No migrations to apply）→ `migrate --check` 退出 0 → `collectstatic --noinput`（0 copied / 161 unmodified）→ 重启 `chatapp-web:*`、`chatapp-celery:*`、`chatapp-celery-eval:*` 均 RUNNING（web pid 2497097、celery pid 2497108、eval pid 2497114）。
- **线上验证（2026-12-30 23:24 CST）**：`git rev-parse HEAD` = `a62065d8…`；`/api/v1/health` 200 `{"status":"ok"}`；`/api/v1/readyz` 200 `{"status":"ok","checks":{"db":"ok","redis":"ok"}}`；`/api/v1/app/config` 200（`latest_version=1.0.32`，未升版本）；重启后 `/www/wwwlogs/chatapp/app.log` 最近 200 行无 ERROR / Traceback。生产只读 shell 冒烟：`blocked_user_ids` 首次 1 条 SQL、二次 0 条 SQL；`visible_base(user).filter(pk=post_id).exists()` 1 条 SQL。
- **留给人验**：无。

## 6.48 2027-01-01 生产部署 `origin/main`（`2ddf7f40`，后端：语音通话 TURN 临时凭证接口上线，不升版本）

**不升版本**（纯服务端，无 App/Web 可见变化）。上线内容：PR #1071（squash `2ddf7f40`）—— `POST /api/v1/im/call/turn_credentials` 本地 HMAC 签发 coturn REST 临时凭证（`urls` / `username` / `credential` / `ttl`，缺配置 503 + `50303`，60 次/小时/账号）；同时带上已合并 PR #1067（squash `fb3a589d`，批次 1 协议与 imserver 源码、文档；imserver 镜像与 Web `dist` 另按发布顺序部署）。无数据库迁移、无依赖变更、无 collectstatic 变更。

- **生产 `.env` 配置（2027-01-01 19:37 CST）**：在服务器 `/www/wwwroot/chatapp/chatapp/.env` 新增 `TURN_URLS`（3 条：UDP/TCP 3478 + TLS 5349）、`TURN_SHARED_SECRET`（取自 `/etc/coturn/turn_shared_secret` 并校验与 `turnserver.conf` 的 `static-auth-secret` 一致，64 位十六进制）、`TURN_CREDENTIAL_TTL_SECONDS=7200`；备份 `/www/backup/chatapp-env-20270101-193755.bak`（0600），原属主/权限保持 `www:www` 644。操作过程不打印密钥/credential。
- **目标与闸门**：`origin/main` `2ddf7f40270b12aad9238f2701aea8eae429def6`（属 `origin/main`；PR #1071 CI `backend` / `contract` / `web` / `smoke` / `pr-body` 全绿）。WSL `scripts/deploy_gate.py` →「改动面 13 个文件；必跑 contract、backend、web；必跑轨全绿 ✓ 可以部署」。本地 `scripts/verify.sh backend` 2265 tests OK、`verify.sh contract` 21/21 通过。
- **回滚点（先记后动）**：旧后端 SHA `a62065d891affefb5362a5c12ba96cef44c338c1`；`.env` 备份 `/www/backup/chatapp-env-20270101-193755.bak`。回滚命令：`cd /www/wwwroot/chatapp && git reset --hard a62065d8 && /www/server/panel/pyenv/bin/supervisorctl -c /etc/supervisor/supervisord.conf restart chatapp-web:chatapp-web_00`；回滚 `.env` TURN 配置前先向主人确认（缺失时接口按设计回 503/50303）。本次无迁移，回滚无需撤销数据库。
- **部署过程（19:38–19:39 CST）**：`git fetch origin main` → `git reset --hard 2ddf7f40` → `/www/wwwroot/chatapp-venv/bin/python3.11 manage.py check` 通过 → 重启 `chatapp-web:chatapp-web_00`（pid 74158，RUNNING；本次仅 web 使用 TURN 配置，未重启 celery/eval）。
- **线上验证**：`/api/v1/health` 200；`/readyz` 200；`/` 200；匿名 `POST /api/v1/im/call/turn_credentials` → 401（`code=401`）；服务器侧用现签 JWT 调用 → 200，`urls` 3 条与配置一致、`ttl=7200`、`username` 格式 `<now+7200>:u<id>`、`credential` 长度 28 且与服务器侧独立 HMAC 计算一致（过程未输出密钥/credential/token）。
- **留给人验**：生产 `.env` 的 TURN 密钥轮换/精简 `TURN_URLS` 按手册 §5/§9 仍需主人确认；真机通话与强制 relay 验收随批次 3/4 客户端上线执行。

## 6.49 2027-01-01 生产部署 `origin/main`（`ab3cb33e`，imserver 新镜像 + Web dist 上线，不升版本）

**不升版本**（无 App 可见变化；APK 仍为 1.0.32，下载地址不变）。上线内容：把已合并的批次 1（PR #1067，`fb3a589d`）与批次 2（PR #1071，`2ddf7f40`）服务端栈全部上线——

- **imserver**：新镜像 `imserver:ab3cb33e`（批次 1 通话 `call_*` 帧路由 + `CallManager` 内存状态机 + 指标；`IM_MAX_FRAME` 默认 65536）；生产 `/www/server/imserver/imserver.env` 的旧 `IM_MAX_FRAME=8192` 改为 `65536`；`IM_CALL_RING_TIMEOUT_MS=30000` / `IM_CALL_SIGNAL_MAX_BYTES=16384` / `IM_CALL_INVITE_PER_MINUTE=5` 使用默认值。
- **Web**：由 `ab3cb33e` 重新构建 `dist`（批次 1 Web 协议层 + 批次 2 schema；无通话 UI，UI 属批次 3）并覆盖 `/www/wwwroot/chatapp-web`；入口 `assets/index-BkHEY2Ls.js`，`index.html` sha256 `264e0863af1035a977a597c3e51f98b9f75b183c48350ba4322ebc042d06407a` 与本地一致；APK `chatapp-1.0.32.apk`（79,330,825 字节）保留。
- **后端**：生产检出同步到 `ab3cb33e`（相对 `2ddf7f40` 仅 docs 变更）；补跑标准检查与重启。

- **目标与闸门**：`origin/main` 代码 `2ddf7f40270b12aad9238f2701aea8eae429def6`（PR #1071，`deploy_gate.py`：改动面 13 文件，必跑 contract/backend/web 全绿）+ 文档同步 `ab3cb33e52afcefb98d963f9adf71fa9e3c19634`（PR #1072，contract/pr-body 全绿）。本地 imserver `docker build --build-arg APT_MIRROR=mirrors.aliyun.com -t imserver:ab3cb33e imserver` 成功；Web `npm run build`（Node 22，vue-tsc + vite）成功；`scripts/verify.sh backend` 2265 tests OK、`verify.sh contract` 21/21 通过。
- **回滚点（先记后动）**：imserver 旧镜像 `imserver:2221082a`，配置备份 `/www/server/imserver/.env.bak.20270101-195228`、`/www/server/imserver/imserver.env.bak.20270101-195228`（均 0600）；回滚改回 `IMSERVER_IMAGE=imserver:2221082a` 与 `IM_MAX_FRAME=8192` 后 `docker compose up -d`（迁移向前兼容，无需回滚 schema）。Web 旧静态备份 `/www/backup/chatapp-web-dist-20270101-195255-pre-voicecall.tar.gz`（旧 `index.html` / `assets` / `fonts` / `illustrations` / `stickers` / favicon；旧目录按 `.old.20270101-195255` 保留在站点根）；APK 未动。后端回滚仍见 §6.48（旧 SHA `a62065d8`）；本次无迁移、无依赖变更、无 collectstatic 变更。
- **部署过程（19:50–19:55 CST）**：imserver：`gzip -dc imserver-image-ab3cb33e.tar.gz | docker load` → `docker tag imserver:ab3cb33e imserver:latest` → 备份并改 `.env` 的 `IMSERVER_IMAGE` 与 `imserver.env` 的 `IM_MAX_FRAME=65536` → `docker compose up -d`；启动日志迁移 1–10 `skipped`、`startup`、`push_notifier_enabled`、`sensitive_words_loaded`（26）。Web：备份旧静态 tar.gz → 旧 `assets/fonts/illustrations/stickers/index.html/favicon.*` 改名 `.old.20270101-195255` → 解压新 `dist` 覆盖站点根。后端：`git reset --hard ab3cb33e` → `manage.py check` 0 issues → `migrate --noinput` No migrations to apply → `migrate --check` 退出 0 → `collectstatic --noinput` 0 copied / 161 unmodified → 重启 `chatapp-web:*` / `chatapp-celery:*` / `chatapp-celery-eval:*` 均 RUNNING（web pid 77401 / celery pid 77411 / eval pid 77414）。
- **线上验证（2027-01-01 19:55 CST）**：`git rev-parse --short HEAD` = `ab3cb33e`；`docker inspect imserver` 镜像 `imserver:ab3cb33e`、running；imserver `/internal/healthz` 200、`/internal/readyz` 200，`/metrics` 已出现 `im_call_events_total` / `im_call_ended_total`；站点 `/` 200、新入口 `/assets/index-BkHEY2Ls.js` 200、`/api/v1/app/config` 200（`latest_version=1.0.32`）；`/api/v1/health` 200、`/readyz` 200；`POST /api/v1/im/call/turn_credentials` 匿名 401、现签 JWT 200（`urls` 3 条 / `ttl=7200` / `credential` 与独立 HMAC 计算一致）。
- **留给人验**：批次 3（Web 通话 UI/store/WebRTC）、批次 4（App 媒体引擎/控制器/UI 与 APK 发布）尚未实现；真实 App↔Web/Web↔Web 强制 relay 通话与 4G/5G 真机复验仍按计划待做；本次 Web 仅协议层，无通话界面变化。

## 7. 为什么这条约束值得存在

版本号、tag、Release 是**同一件事的三个面**:版本号给客户端判升级,tag 给 git 定位「这个包是哪份代码」,
Release 给人(以及未来的自己)看「这版改了什么、包在哪」。只做前两件时,半年后要回答
「线上那个 1.0.4 到底对应哪次改动、当时为什么升」就只能翻 `docs/milestones.md` 猜。
三者对齐后,`docs/milestones.md` 只留里程碑级叙事,发版级事实由 Release 承担。
