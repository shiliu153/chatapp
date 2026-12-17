# 产品更名「好巧 / HeyChance」— 修改方案

> 状态:**已交付并上线**(2026-12-17,v1.0.18,部署 SHA `73662dc1`)。主人决定:① 产品更名「中文好巧 / 英文 HeyChance」;
> ② **APP 图标也全部更换**(源图主人另给);③ 本修改**不走工单、在会话内联执行**。
> §4 的改动清单已按下表落码;执行记录见 §7。

## 1. 现状:仓库里其实有三个名字

| 位置 | 当前值 | 出现处 |
|---|---|---|
| Web 界面与 `<title>` | `心跳` | `web/index.html`、`AppSidebar` 品牌行、登录卡片、协议闸门、强制更新页、反馈页、关于页(`web/src/constants.ts` 的 `APP_NAME` 与 `web/src/features/settings/appInfo.ts` 的同名常量) |
| App 关于页 | `心跳` | `app/lib/core/app_info.dart` 的 `appDisplayName`(关于页的应用名与版权行都读它) |
| App 登录页 / 启动页 / 协议弹窗 / 协议正文 / `MaterialApp.title` | `交友 Chat` | 四处硬编码(`login_page.dart`、`splash_page.dart`、`agreement_dialog.dart`、`legal_texts.dart`、`app.dart`),和关于页的「心跳」不一致 |
| Android / iOS 桌面显示名 | `chatapp_app` / `Chatapp App` | 还是 Flutter 脚手架的默认值,从未设成品牌名 |

⚠️ **仓库里的「心跳」有第二个含义,不能当品牌名一起换。**

「心跳」同时是**已归档的旧 UI 设计语言名**(2026-09-15「心跳」v1.5,2026-11-23 被「余烬 Ember」取代后归档)。
源码注释与文档里大量「心跳期 / 心跳规则 / 心跳渐变 / 心跳脉冲 / 心跳 token」指的都是那套设计体系,
**不是品牌**。所以本次**不做全仓批量替换「心跳」**,只改「用户看得见的品牌字符串」(§4 的清单)。

## 2. 命名口径(建议,待拍板)

1. 中文场合一律写「好巧」;英文场合写「HeyChance」。中文句子里不夹英文名。
2. 桌面显示名(Android `android:label` / iOS `CFBundleDisplayName` / Flutter Web 的 `<title>`):**好巧**。
3. 关于页主标题 + 版权行:「好巧」/「© 2026 好巧」。
4. 标语「认真交友」**本轮不动** —— 这次只换名字,不顺带换 Slogan。
5. **APP 图标全部更换(2026-12-17 主人拍板)**:Android 五档 mipmap、iOS `AppIcon.appiconset`、
   macOS `AppIcon.appiconset`、Flutter Web 的 `app/web` 图标与 favicon、Windows `app_icon.ico`
   全部换成新图标。由 `tools/gen_app_icons.py` 从主人给的**一张正方形源图**一键生成(源图待主人提供)。
   应用内的品牌 mark(`EmberBrandMark`)本轮不动 —— 它是 UI 组件,不是「App 图标」。

**两个小项按建议默认执行(主人未另行否决):**

- 关于页**不加**英文名 `HeyChance`(中文界面不夹英文;英文名只用于英文文档 / 对外英文语境)。
- README 顶部与英文摘要写 HeyChance,中文界面 / 中文文档用「好巧」。

## 3. 明确不改(边界)

| 不改的东西 | 为什么 |
|---|---|
| 仓库名 `chatapp` / GitHub 仓库 / 域名 `chat.shiliu153.cn` | 改了历史链接、部署脚本、监控、书签全断;产品名与域名不要求一致 |
| Flutter 包名 `chatapp_app`、Android `applicationId = com.chatapp.chatapp_app` | 改包名 = 新旧包不能覆盖升级(用户要卸载重装),所有 import 也要动;收益只是名字整齐 |
| 数据库 `chatapp` / `chatapp_im`、容器 / 服务名、发布包文件名 `chatapp-<版本>.apk` | 纯内部标识,用户看不见;动了要改部署配方与备份脚本 |
| `heart_*` / `HeartColors` / `heartTheme` / `HeartRipple` 等旧设计体系代码名 | 是「余烬 Ember」迁移遗留,与品牌无关(§1 的警告) |
| 归档文档 `docs/superpowers/archive/**`、历史 review / `docs/milestones.md`、`docs/releases.yml` 的旧记录 | 写的是当时的事实,不改写历史 |
| 版本号 / tag / Release | 按 `AGENTS.md` §六 由主人走 `docs/ops/release.md` 发版,本方案不含 |
| 测试里的 golden 样例文本(`app/test/core/ui/secondary_components_golden_test.dart` 里的「交友 Chat」) | 不是用户可见品牌文案,改了会牵动 golden 图,不值 |

## 4. 改动清单(按栈)

### 4.1 App(Flutter)— 工单 A

**做法:** 先把所有展示位收口到 `appDisplayName` 这一个常量,再把常量值改成 `'好巧'` ——
以后改名只动一处。

| 文件:行 | 现在 | 改为 |
|---|---|---|
| `app/lib/core/app_info.dart:5` | `const appDisplayName = '心跳';` | `const appDisplayName = '好巧';` |
| `app/lib/app.dart:15` | `title: '交友 Chat',` | `title: appDisplayName,`(加 import) |
| `app/lib/features/auth/login_page.dart:135` | `'交友 Chat',` | `appDisplayName,` |
| `app/lib/features/auth/splash_page.dart:156` | `'交友 Chat',` | `appDisplayName,` |
| `app/lib/features/legal/agreement_dialog.dart:20` | `message: '欢迎使用「交友 Chat」。…'` | 用 `appDisplayName` 插值:`'欢迎使用「$appDisplayName」。…'` |
| `app/lib/features/legal/legal_texts.dart:11` | `欢迎使用「交友 Chat」。…` | `欢迎使用「好巧」。…` |
| `app/lib/features/legal/legal_texts.dart:31` | `本政策说明「交友 Chat」收集…` | `本政策说明「好巧」收集…` |
| `app/lib/features/legal/legal_texts.dart:8` | `const int legalVersion = 5;` | `6`(见 §5:改正文必须升版) |
| `app/android/app/src/main/AndroidManifest.xml:16` | `android:label="chatapp_app"` | `android:label="好巧"` |
| `app/ios/Runner/Info.plist:10` | `<string>Chatapp App</string>` | `<string>好巧</string>`(`CFBundleName` 不动) |
| `app/test/features/settings/about_page_test.dart:81` | `find.text('心跳')` | `find.text(appDisplayName)`(或 `'好巧'`) |

**顺手对齐(可选,非用户可见入口):** `app/web/index.html` 的 `<title>` /
`apple-mobile-web-app-title` 与 `app/web/manifest.json` 的 `name`/`short_name` 也还是
`chatapp_app` —— 这是 Flutter Web 目标的脚手架,当前产品形态用不到;想一次清干净可以一起改。

**验收:**

- `scripts/verify.sh app` 全绿(必须在 WSL / Linux 文件系统上跑,Windows 路径会被拒)。
- 本机安卓模拟器逐页手测:启动页、登录页、关于页、协议弹窗出现「好巧」;桌面图标名是「好巧」;截图留证。
- 碰了 `app/` 的 UI 可见文案 → PR 开成 **draft**,正文写「等待模拟器验收」。

### 4.2 Web(Vue)— 工单 W

**做法:** `web/src/constants.ts` 的 `APP_NAME` 作唯一来源;`appInfo.ts` 改为 re-export;
页面里写死的「心跳」改成读常量(以后改名只动一处)。

| 文件:行 | 现在 | 改为 |
|---|---|---|
| `web/index.html:6` | `<title>心跳</title>` | `<title>好巧</title>` |
| `web/index.html:7` | `content="心跳 —— 认真交友"` | `content="好巧 —— 认真交友"` |
| `web/src/constants.ts:2` | `export const APP_NAME = '心跳'` | `export const APP_NAME = '好巧'` |
| `web/src/features/settings/appInfo.ts:2` | 第二份 `export const APP_NAME = '心跳'` | 删掉,改 `export { APP_NAME } from '@/constants'`(页面的 import 路径保持不变) |
| `web/src/components/AppSidebar.vue:119`(及 116 行注释) | 写死 `心跳` | `{{ APP_NAME }}`(import 常量);注释同步 |
| `web/src/features/app/ForceUpdate.vue:14` | `…重新打开心跳。` | 用 `APP_NAME` 插值(import 常量) |
| `web/src/features/auth/LoginPage.vue:78` | `title="心跳"` | `:title="APP_NAME"`(import 常量) |
| `web/src/features/legal/LegalGate.vue:73` | `欢迎来到心跳` | `欢迎来到{{ APP_NAME }}`(import 常量) |
| `web/src/features/settings/FeedbackPage.vue:90` | `…帮助心跳变得更好。` | 用 `APP_NAME` 插值(import 常量) |
| `web/src/features/legal/agreement.ts:6` | `欢迎使用「交友 Chat」。…` | `欢迎使用「好巧」。…` |
| `web/src/features/legal/privacy.ts:15` | `本政策说明「交友 Chat」收集…` | `本政策说明「好巧」收集…` |
| `web/src/features/legal/agreed.ts:10` | `export const LEGAL_VERSION = 5` | `6`(见 §5) |

**测试同步(断言旧名的都会红,必须同一次改):**

| 文件:行 | 改为 |
|---|---|
| `web/tests/unit/smoke.spec.ts:6` | `expect(APP_NAME).toBe('好巧')` |
| `web/tests/component/about-page.spec.ts:27` | 断言含「好巧」 |
| `web/tests/component/mobile-guard.spec.ts:9` | `手机上请使用「好巧」App` |
| `web/tests/e2e/smoke.spec.ts:5-6` | 注释与 `getByRole('heading', { name: '好巧', exact: true })` |
| `web/tests/e2e/edge-cases.spec.ts:70` | `.legal-gate__title` 文本 `欢迎来到好巧` |

`web/tests/component/ember-form-card.spec.ts` 里的 `title: '心跳'` 只是 props 样例、不是品牌断言,
可改可不改(建议一起换成「好巧」,避免以后 grep 老名字时误伤)。

**验收:** `scripts/verify.sh web`(Node 22)全绿;`web` 的 e2e 冒烟与 `edge-cases` 绿。
手测:浏览器标签页标题、侧栏品牌行、登录卡片标题、协议闸门、强制更新页、意见反馈完成语、关于页。

### 4.3 文档 — 工单 D

| 文件 | 改动 |
|---|---|
| `docs/pitfalls/web.md:83-84` | 第 17 条 Playwright strict mode 的例子里的「心跳」换「好巧」 |
| `README.md` | 顶部说明里补一行产品名(好巧 / HeyChance);英文摘要里的项目名补 HeyChance —— 要不要改由主人定(建议补,不改仓库名) |
| `CLAUDE.md` | 项目概况可写成「交友软件(好巧 / HeyChance)」—— 可选,不改也不影响任何门禁 |
| `docs/superpowers/README.md` | 本方案归档时按 §3 的归档流程处理(先留在工作面) |

归档 / 历史文档里的「心跳」不动(§3)。

**验收:** `scripts/verify.sh contract`。

### 4.4 可选:防两端再次漂移的 contract 门禁 — 工单 F(flow)

是否要单独做,请主人定;不做也不影响本次改名。

- 新增 `scripts/check_brand_consistency.py`,登记进 `scripts/gates.toml`(`contract` 轨):
  1. 读 `app/lib/core/app_info.dart` 的 `appDisplayName` 与 `web/src/constants.ts` 的 `APP_NAME`,
     两者必须相等(现在这类跨栈一致性靠人记,`web/src/constants.ts` 的注释自己也写了「改名要全栈同步」);
  2. `app/lib` 与 `web/src` 里不得再出现旧品牌字面量 `交友 Chat`(防回退)。
- **不对「心跳」设全仓规则**:它是旧设计语言名,误报太多(见 §1)。

## 5. 协议正文必须逐字一致 + legalVersion 升版

- App 的 `app/lib/features/legal/legal_texts.dart` 与 Web 的
  `web/src/features/legal/{agreement,privacy}.ts` 现行约定是**逐字一致**。本次两边都只把
  「交友 Chat」改成「好巧」,其余一字不动。
- `legalVersion`(App)与 `LEGAL_VERSION`(Web)都从 **5 → 6**:正文变了,老用户下次打开会
  重新弹一次协议闸门(这是预期行为,不是 bug)。
- 两张工单分属 `app` / `web` 两条栈(§二 一单一条栈),但改的是同一段文字:**两份 PR 贴同一份
  期望文本、尽量同日合入**;任一端未合入前不要单独发布。

## 6. 工单切分与顺序

> **2026-12-17 主人拍板:本次修改不走工单,在当前会话内联执行**(主人当次明确要求,高于
> 「实现走工单」的默认流程)。
> 下表保留为「改动面拆解 / 验收命令」的对照,不再开 GitHub issue。

| 工单 | 栈 | 内容 | 依赖 | 验收命令 |
|---|---|---|---|---|
| **A** | app | §4.1 | 无 | `scripts/verify.sh app` + 模拟器手测(draft PR) |
| **W** | web | §4.2 | 无 | `scripts/verify.sh web` |
| **D** | docs | §4.3 | 无 | `scripts/verify.sh contract` |
| **F**(可选) | flow | §4.4 | 无 | `scripts/verify.sh contract` |

A / W / D 互不依赖,可并行;唯一的耦合是 §5 的协议正文与版本号(尽量同日合入)。
每张工单在 GitHub 开 issue,按 `.github/ISSUE_TEMPLATE/agent-task.yml` 写验收口径,
评论 `@shiliu655` 派给 worker。

## 7. 执行记录(2026-12-17 内联执行)

- **代码改动已落盘**:§4.1 / §4.2 / §4.3 的清单逐条改完(含 Web 测试断言、`docs/pitfalls/web.md`、
  `README.md`、`CLAUDE.md`);App 的展示位已收口到 `appDisplayName`,Web 的展示位已收口到
  `APP_NAME`(唯一来源 `web/src/constants.ts`,`appInfo.ts` re-export)。
- **协议版本**:App `legalVersion` 与 Web `LEGAL_VERSION` 均已 5 → 6。
- **图标已全部更换**(2026-12-17):源图 `ChatGPT 图像 2026年12月17日 19_06_31.png`(1254×1254 RGB,
  米白底)存到 `.local/app_icon_source.png`(gitignored,不入库),用 `tools/gen_app_icons.py` 一键生成
  并覆盖:Android 五档 mipmap、iOS `AppIcon.appiconset` 全部尺寸、macOS `AppIcon.appiconset`、
  Flutter Web `app/web` 的 4 张 Icon + favicon、Windows `app_icon.ico`(16/24/32/48/64/128/256)。
- **验证(在 WSL 母体 `/root/src/chatapp` 上跑,改动同步自本仓库)**:
  - `scripts/verify.sh contract` —— 21 / 21 全绿;
  - `scripts/verify.sh web` —— 6 / 6 全绿(含 `web-lint` / `web-test-coverage` / `web-type-check` / `web-build`);
  - `scripts/verify.sh app` —— 3 / 3 全绿(`flutter analyze` 零告警、裸值门禁、1200 用例全过)。
  - 模拟器手测(启动页 / 登录页 / 关于页 / 协议弹窗 / 桌面图标与新图标)由主人在真机做(本机 adb 无在线设备)。
- **发版记录**:`v1.0.18`(tag / Release / APK `chatapp-1.0.18.apk`,79,283,672 字节,SHA-1
  `db634cbf399ff4b8e97fad10c4b4252be64c8e5f`)已上线;上线实况见 `docs/ops/release.md` §6.12。
