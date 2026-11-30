# 空态插画(Web,W-5.2 起用)

[unDraw](https://undraw.co) 插画,服务发现页(W-5.2 page spec §3.3 / §5)、回声页(W-5.3 page spec §3.4 / §5)
与对话页(W-5.4 page spec §3.3 / §5)、「我」/ 资料页(W-5.5a page spec §5)的空 / 错误态。

这批文件是**从 App 侧同一批导出物原样复制的**(字节相同):
源头在 `app/assets/illustrations/`,配色与导出口径见那里的 `README.md`。
两端用同一张图、同一套配色,是为了「同一个空态在 App 与 Web 长得一样」——
重新导出只会让配色慢慢漂移。

| 文件 | unDraw 原名 | 用在哪 |
|---|---|---|
| `discovery_empty_light/dark.png` | [No data](https://undraw.co/illustration/no-data_ig65) | 发现页候选耗尽(「附近的卡都滑完了」/「这个范围里暂时没人」) |
| `discovery_load_failed_light/dark.png` | [Connection lost](https://undraw.co/illustration/connection-lost_am29) | 发现页拉取失败 |
| `square_empty_light/dark.png` | [Online posts](https://undraw.co/illustration/online-posts_avfn) | 回声页推荐流 / 关注流为空(W-5.3) |
| `square_error_light/dark.png` | [Connection lost](https://undraw.co/illustration/connection-lost_am29) | 回声页列表拉取失败(W-5.3) |
| `chat_empty_light/dark.png` | [Chatting](https://undraw.co/illustration/chatting_29rn) | 会话列表为空(「还没有聊天」,W-5.4a) |
| `chat_error_light/dark.png` | [Connection lost](https://undraw.co/illustration/connection-lost_am29) | 会话列表拉取失败(W-5.4a) / 「我」·资料页加载失败(W-5.5a,同一张图两处复用) |

## 为什么明暗各一份

unDraw 的默认着色是「浅色纸 + 深墨 + 紫色强调」,深色版的原样深墨落在 `surface.page`
的深色档上对比度约 1.6:1,整张图会消失。所以每张图导出两套,角色不变、取值按 Ember 语义档翻转:

| 角色 | 浅色 | 深色 |
|---|---|---|
| 强调色 | `brand.default` 浅色档 | `brand.default` 深色档 |
| 墨色 | 原图墨色(不动) | 接近 `text.secondary` 深色档 |
| 浅灰面 | 原图灰面(不动) | 接近 `border.strong` 深色档 |

具体的十六进制取值与替换对照表**只维护一份**,在 `app/assets/illustrations/README.md`:
那边是导出物的事实来源,这边是同一批文件的副本 —— 在本目录再抄一遍只会多一处会漂移的副本。

## 页面怎么选图

`EmberEmpty` 同时渲染两份 `<img>`(浅 / 深),由 CSS 按**两条路径**切换,与
`src/styles/tokens.generated.css` 的主题口径同构:

1. 显式 `[data-theme='dark']`(**用户手动选了深色,系统偏好不参与**);
2. 未显式指定时的系统偏好 `@media (prefers-color-scheme: dark)`,
   且已被 `[data-theme='light']` 排除。

不在 JS 里挑图的原因:主题状态已经落在 `<html data-theme>` 上,再用 JS 算一遍就会出现
「CSS 已经切了、JS 还慢一拍」的闪烁;两份 `<img>` 各自 6–9 KB,代价可以忽略。

## 许可

unDraw 的插画为**免署名**授权(<https://undraw.co/license>):可免费用于商业或个人项目,
无需注明来源。本目录保留出处只为可追溯 —— 重新导出或换图时按 `app/assets/illustrations/README.md`
的「导出口径」做,不要在页面里做滤镜着色(那样等于把配色写进代码)。
