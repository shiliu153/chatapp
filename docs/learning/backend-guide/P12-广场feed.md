---
状态: 生效中
复核: 每批读完一批后
---

# P12 · 广场 feed（约 2000 行）

> 上一批：[P11 合规与封禁两级](P11-合规与封禁两级.md) · 下一批：[P13 运维台 ops](P13-运维台ops.md)
> 预计 2.5 小时 · 本批是全书**查询优化最密集**的地方：一次查询里同时算点赞数、评论数、"我是否已赞/已收藏"

---

## §1 本批目标

1. 说出 `visible_posts` 的可见性规则与四个注解（`like_count` / `comment_count` / `liked_by_me` / `is_favorited`）；
2. 解释什么是 N+1，以及本项目用了哪三种手段规避；
3. 说出发布动态的校验（内容非空 / 数量 / 大小 / 真是图片）；
4. 说出"删除动态"为什么要先关闭待处理举报；
5. 说出点赞/收藏/评论/回复/关注/关注流分别落在哪些接口与表，以及为什么列表改用游标分页。

---

## §2 读前必建概念

### 1）N+1 问题

假设要列 20 条动态，每条都要显示作者昵称与头像：
- 1 次查询取 20 条动态
- 每条再查一次作者（20 次）、再查一次头像（20 次）……

总计 1+N 次（甚至更多）。**表现是"数据量一大就变慢"，而不是"出错"**，所以最容易被忽略。项目里有 `config/test_query_budget.py` 这类门禁会拦 N+1。

### 2）三种武器

| 手段 | 解决什么 | 本项目例子 |
|---|---|---|
| `select_related` | 多对一/一对一 → **一次 JOIN 取回** | `.select_related("author__profile")` |
| `prefetch_related` | 一对多/多对多 → **额外一条 IN 查询再拼接** | `.prefetch_related("author__photos", "images")` |
| `annotate` + `Count`/`Exists` | **把统计下推到数据库**，不要 Python 里循环 | `like_count=Count("likes", distinct=True)`、`liked_by_me=Exists(...)` |

### 3）`distinct=True` 为什么必须加

当一条 SQL 同时 JOIN 多张"一对多"表（likes、comments）时，行数会**相乘**，`Count` 会重复计数。`Count("likes", distinct=True)` 让数据库按主键去重后再数。

### 4）`annotate` 会丢掉 `Meta.ordering`

一旦 `annotate` 引入聚合（`GROUP BY`），Django 会丢弃模型 `Meta.ordering`（因为排序字段可能不在 GROUP BY 里）。所以 `feed/services.py` 第 109–110 行**必须显式 `order_by("-created_at", "-id")`**，注释也写明了这一点。

### 5）`SerializerMethodField` 与 `context`

需要"按 request 拼绝对 URL"或"做条件过滤"的字段，用 `SerializerMethodField` 手写；它通过 `self.context["request"]` 拿请求。**代价**：这类字段是 Python 里算的，如果内部触发查询就会引入 N+1——所以必须配合 `prefetch_related`。

### 6）重封禁作者用子查询排除，不用 JOIN

`visible_base`（第 50–75 行）用 `author_id__in=Profile.objects.filter(status=BANNED_HEAVY).values("user_id")` 而不是 `author__profile__status=...`：后者会生成 LEFT JOIN，MySQL 优化器因此放弃 `created_at` 索引（注释里有 10 万条动态的实测对比）。拉黑排除用 `blocked_user_ids`（P11）。

### 7）游标分页

`feed` 的列表接口（广场、我的动态、关注流、收藏、评论等）改用 `config/cursor.py` 的游标分页：
- 请求 `?limit=20&before=<不透明游标>`；响应 `{"count", "next_cursor", "has_more", "results"}`；
- 旧客户端带 `offset` 且不带 `before` 时仍走 offset 兼容路径（`cursor.py` 第 124–142 行）；
- 原因：offset 翻页在列表顶部插入新行时会重复/漏行，深翻页还慢。排序必须完全确定（`-created_at, -id`）。

---

## §3 精读清单

### 1. `feed/models.py`（311 行）——六张表

| 行 | 内容 | 要抓的点 |
|---|---|---|
| 21–51 | `Post` | 第 26 行 `text` 允许为空：**允许只有图片没有文字**；第 29 行 `ordering = ["-created_at", "-id"]`（加 `-id` 是为了同一秒内也有稳定顺序） |
| 53–81 | `PostImage` | `upload_to="posts/%Y/%m/"`；第 59 行 `bytes`（存储配额）；`order` 保证排序（与 P06 的 `Photo` 同一套做法） |
| 83–112 | `PostLike` | `UniqueConstraint(["post","user"])` → 一人一赞；`related_name="likes"` |
| 114–157 | `PostFavorite` | 收藏（批次 U）：同样一人一收藏；`related_name="favorites"` |
| 159–197 | `PostComment` | 第 170 行 `parent` 指向自身（楼中楼）、第 172 行 `reply_to` 指向被回复用户；按时间正序 |
| 199–311 | `PostReport` | **第 209 行 `post` 用 `SET_NULL`**：动态删除后举报行留档（运营对账）——这是与 `Report`（P11）的关键差别；第 221 行 `dedupe_key` 做待处理举报去重 |

### 2. `feed/services.py`（504 行）——**可见性、分页与副作用**

| 行 | 在干什么 | 要抓的点 |
|---|---|---|
| 50–75 | `visible_base(viewer)` | 只带可见性过滤：排除双向拉黑（`blocked_user_ids`，P11）+ 重封禁作者（子查询，不用 JOIN）；不注解、不预取 |
| 77–110 | `visible_posts(viewer, base=None)` | 在 base 上 `select_related("author__profile")`、`prefetch_related("author__photos","images")`；**四个注解**：`like_count` / `comment_count`（`Count(..., distinct=True)`）、`liked_by_me` / `is_favorited`（`Exists` 子查询）；第 109–110 行显式 `order_by` |
| 113–133 | `following_base(viewer)` | 关注流：只含我关注的人、**不含自己**；可见性复用 `visible_base` |
| 136–184 | `page_visible_posts(viewer, limit, before=..., base=...)` | 游标分页取一页（`FeedPage` NamedTuple 第 34 行），返回 `rows/total/has_more/next_cursor` |
| 186–215 | `visible_likers(post, viewer)` | 点赞列表：排除拉黑/重封禁，带预取 |
| 217–263 | `page_favorite_posts(viewer, ...)` | 我的收藏列表（游标分页） |
| 266–292 | `delete_post(post)` | **第 283–289 行**：先把该动态全部**待处理**举报标成 `handled`、写 `handled_note="动态已删除"`、补 `handled_at`，并调 `notify_report_handled`；第 290–291 行连磁盘图片一起删（`file.delete(save=False)`）；第 292 行删动态。**作者自删与运营删除共用这一个函数** |
| 295–335 | `notify_comment_created(comment)` | 顶级评论通知动态作者；回复通知被回复者；自己评自己/自己回复自己不入队；站内通知与 IM 灰条并存（`on_commit` + `dedupe_key`） |
| 337–363 | `visible_comments(post, viewer)` | 评论与回复的可见性（排除拉黑/重封禁） |
| 365–391 | `create_comment(post, author, text, parent=None)` | 建评论/回复（校验父评论属于同一条动态等） |
| 393–409 | `delete_comment(comment)` | 删除评论（及回复的处理） |
| 411–430 | `follow(follower, followee)` | 关注（幂等） |
| 432–449 | `unfollow(follower, followee)` | 取消关注 |
| 451–504 | `follow_state_for_profiles(profiles, viewer)` | 批量算关注状态与计数（避免 N+1） |

### 3. `feed/serializers.py`（335 行）

| 行 | 内容 | 要抓的点 |
|---|---|---|
| 41–66 | `author_brief(user, request)` | 普通函数（不是 serializer）：返回 `{user_id, nickname, avatar_url}`；**遍历 `user.photos.all()` 找第一张过审**——这里**依赖 `prefetch_related`**，否则每条动态都会多一次查询 |
| 68–121 | `PostSerializer` | `author`/`images` 用 `SerializerMethodField`；`like_count`/`comment_count`/`liked_by_me`/`is_favorited` 声明为只读字段（值来自注解）；`get_images` 拼绝对 URL |
| 123–245 | `PostCommentSerializer` | 评论与楼中楼：`_visible_replies`（第 159 行）、`get_reply_to`（第 184 行）、`get_reply_count`（第 205 行）、`get_replies`（第 225 行）——**回复的可见性过滤与 N+1 预取都在这里** |
| 247–300 | `PostCreateSerializer` | 第 252 行 `validate_text`（敏感词）；第 272 行对象级校验：从 `context["request"].FILES.getlist("images")` 拿文件 → 文字与图片不能都空 → 最多 9 张 → 单张 ≤5MB → 用 `ImageField` 校验器验证"这真是图片"（PIL 解析失败即 400） |
| 302–329 | `PostCommentCreateSerializer` | 敏感词 + 去空白后不能为空 |
| 331–335 | `PostReportCreateSerializer` | 复用 `moderation.models` 的 `ReportType`/`ReportStatus`（**跨 app 复用枚举**） |

### 4. `feed/views.py`（638 行）

| 行 | 内容 | 要抓的点 |
|---|---|---|
| 71–97 | `_page_response(...)` | 手工分页 + 序列化的助手（P08 的 `match_list` 是同一手法） |
| 99–121 | `posts`（GET 列表 / POST 发布） | 一个视图两个方法，按 `request.method` 分发；列表走 `_page_visible_posts`（123 行） |
| 150–176 | `_legacy_page_visible_posts` | 旧客户端 `offset` 兼容路径 |
| 178–223 | `_create_post` | `with transaction.atomic():` 动态与图片要么都建、要么都不建；`enumerate(request.FILES.getlist("images"))` 给 `order` 编号；图片经 `config/images.py` 归一化 + `storage.ensure_quota`（超配额 41301）；**第 44 行那种"发布后用 `visible_posts` 回读一次"** 才能返回 `like_count` 等字段 |
| 226–258 | `my_posts` | 与 `visible_posts` 结构相同**但不做可见性过滤**（只看自己的）；同样游标分页 |
| 261–288 | `post_detail` | DELETE：`get_object_or_404(Post, pk=..., author=request.user)` → **非作者 404**（不是 403，同 P07 的越权思路）；GET：走 `visible_posts` |
| 292–326 | `post_like` | POST：`get_or_create` → 幂等，`201 if created else 200`；DELETE：直接删（不存在也 204） |
| 330–367 | `post_likes` | 点赞列表（`visible_likers`） |
| 371–403 | `post_favorite` | 收藏/取消收藏（同样幂等） |
| 407–446 | `post_comments` | POST：建评论 + `notify_comment_created`；GET：`visible_comments`（排除拉黑/重封禁）并 `select_related`/`prefetch_related` |
| 450–474 | `post_comment_replies` | 楼中楼回复列表（`comment_id`） |
| 477–502 | `post_comment_detail` | 删除自己的评论 |
| 506–541 | `post_report` | 不能举报自己 → `dedupe_key` + `get_or_create(status=PENDING)` 幂等 → 只返回 `{id, status}` |
| 545–571 | `following_posts` | 关注流（`following_base` + 游标分页） |
| 575–601 | `favorite_posts` | 我的收藏（`page_favorite_posts`） |
| 605–638 | `follow_user` | `POST/DELETE /users/<id>/follow`（挂载在 `users/urls.py`，实现在 feed） |

### 5. `feed/throttles.py`（192 行）

限流器：`FollowThrottle`（15）、`PostLikeThrottle`（21）、`PostCreateThrottle`（27）、`PostCommentThrottle`（73）、`PostReportThrottle`（119）、`FollowingReadThrottle`（145）、`CommentRepliesThrottle`（155）、`PostLikesReadThrottle`（165）、`PostFavoriteThrottle`（175）、`FavoritesReadThrottle`（185）。全部按用户。

**注意 `PostCreateThrottle` 与 `PostCommentThrottle` 的 `allow_request`**（第 51、97 行）：
```python
def allow_request(self, request, view):
    if request.method != "POST":
        return True
    return super().allow_request(request, view)
```
**为什么需要它？** 因为 `posts` 视图同时处理 GET 与 POST，而 `@throttle_classes` 作用于整个视图。若不拦，**看列表也会消耗发布额度**。

### 6. `feed/urls.py`（29 行）

`posts` / `posts/mine` / `posts/<int:post_id>` / `.../like` / `.../likes` / `.../favorite` / `.../comments` / `.../comments/<int:comment_id>/replies` / `.../comments/<int:comment_id>` / `.../report` / `feed/following` / `feed/favorites`。**顺序论证**（P07 练过）：`posts/mine` 与 `posts/<int:post_id>` 不冲突，因为 `mine` 不是整数。

---

## §4 动手实验

> 前置：`$H` = 你的 access；建议先 `seed_fake_users --count 20` 让广场有内容（P08 实验 1）。

### 实验 1 · 发布动态的四层校验

```powershell
# a) 纯文字
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/posts -Headers $H `
  -ContentType 'application/json' -Body (@{ text = "第一条动态" } | ConvertTo-Json) | ConvertTo-Json -Depth 5
# 预期 201 + {id, author:{...}, images:[], like_count:0, comment_count:0, liked_by_me:false, is_favorited:false, created_at}
```
```powershell
# b) 啥都不给 → 400 "写点文字或选张图片吧"
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/posts -Headers $H -ContentType 'application/json' -Body '{}'
# c) 敏感词 → 400 "内容包含违规内容,请修改"
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/posts -Headers $H -ContentType 'application/json' -Body (@{ text = "刷单兼职" } | ConvertTo-Json)
# d) 带 10 张图 → 400 "最多 9 张图片"（先造图，见 P07 实验 1）
python -c "from PIL import Image; Image.new('RGB',(40,40),(0,120,255)).save('t.png')"
curl.exe -s -X POST http://127.0.0.1:8000/api/v1/posts -H "Authorization: Bearer $($login.access)" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png" -F "images=@t.png"
# e) 假图片（把 txt 改名成 png）→ 400（PIL 校验挡下）
Set-Content fake.png "not an image"
curl.exe -s -X POST http://127.0.0.1:8000/api/v1/posts -H "Authorization: Bearer $($login.access)" -F "images=@fake.png"
```
> 多图上传的字段名是 **`images`**（复数，可重复），与用户头像的 `file`（单数）不同——`request.FILES.getlist("images")`。

### 实验 2 · 点赞/收藏的幂等与计数

```powershell
$pid = (Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/posts?limit=1" -Headers $H).results[0].id
# 连点两次
1..2 | ForEach-Object { curl.exe -i -s -X POST "http://127.0.0.1:8000/api/v1/posts/$pid/like" -H "Authorization: Bearer $($login.access)" | Select-String 'HTTP/' }
# 看计数与"我是否已赞/已收藏"
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/posts/$pid" -Headers $H | Select-Object id, like_count, liked_by_me, is_favorited
# 收藏 / 取消收藏
curl.exe -i -s -X POST "http://127.0.0.1:8000/api/v1/posts/$pid/favorite" -H "Authorization: Bearer $($login.access)" | Select-String 'HTTP/'
curl.exe -i -s -X DELETE "http://127.0.0.1:8000/api/v1/posts/$pid/favorite" -H "Authorization: Bearer $($login.access)" | Select-String 'HTTP/'
# 取消点赞（可重复）
curl.exe -i -s -X DELETE "http://127.0.0.1:8000/api/v1/posts/$pid/like" -H "Authorization: Bearer $($login.access)" | Select-String 'HTTP/'
```
**预期**：第一次 201、第二次 200（幂等）；`like_count` 为 1（不会变成 2）；`liked_by_me` 为 true。

### 实验 3 · 亲手量一次"注解 + 预取"省了多少查询（**本批最有价值**）

```powershell
python manage.py shell
```
```python
from django.db import connection, reset_queries
from users.models import Profile
from feed.services import visible_posts

# 至少保证有 5 条动态(先跑实验 1)
me = Profile.objects.first().user
from django.conf import settings
settings.DEBUG = True

reset_queries(); list(visible_posts(me)); print("可见性+注解查询数:", len(connection.queries))
for q in connection.queries: print(q["sql"][:110])
```
**观察点**：查询条数是个**很小的常数**（拉黑集合、主查询、预取照片/图片……），**与动态条数无关**。
把它和"朴素写法"对比（**别在生产代码里这么写，只是实验**）：
```python
from feed.models import Post
from feed.serializers import PostSerializer
from rest_framework.test import APIRequestFactory
req = APIRequestFactory().get("/")
reset_queries(); [PostSerializer(p, context={"request": req}).data for p in Post.objects.all()]
print("朴素写法查询数:", len(connection.queries))
```
> 把两个数字记进笔记——**亲身量过一次 N+1，比记住概念有用十倍**。

### 实验 4 · 评论/回复通知（自己评自己不打扰）

```powershell
# 起 worker（P10 实验 1），然后评论自己的动态
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/posts/$pid/comments -Headers $H -ContentType 'application/json' -Body (@{ text = "自评" } | ConvertTo-Json)
# 预期：worker 里【不会】出现 post_commented 任务（services 第 315–317 行拦掉了）
# 换另一个账号（$B）评论你的动态 → worker 里出现 post_commented 任务
# 回复某条评论 → 走 post_replied
```
读 `feed/services.py` 第 295–335 行与 `im/tasks.py` 第 442–505 行验证任务体的细节（延迟导入、自评跳过、昵称降级）。

### 实验 5 · 删除动态会关闭待处理举报

```powershell
# 1) 用 $B 举报你的动态
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/posts/$pid/report" -Headers $B -ContentType 'application/json' -Body (@{ type = "other" } | ConvertTo-Json)
# 2) 你删除这条动态
Invoke-RestMethod -Method Delete -Uri "http://127.0.0.1:8000/api/v1/posts/$pid" -Headers $H
```
```python
# python manage.py shell —— 查举报行是否被关闭
from feed.models import PostReport
list(PostReport.objects.values("id", "status", "handled_note", "post_id"))
# 预期 status='handled', handled_note='动态已删除'；且 report_handled 通知已入队
```
**再验证留档特性**：`PostReport.post` 是 `SET_NULL`，所以动态删了，举报行仍在（`post_id` 变 None）——这与 `Report`（用户举报）不同。

### 实验 6 · 可见性：拉黑与重封禁

```powershell
# 拉起黑（P11 实验 2 的做法），确认广场里刷不到对方动态
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/posts?limit=20" -Headers $H |
  Select-Object -ExpandProperty results | Select-Object -ExpandProperty author | Select-Object -ExpandProperty user_id -Unique
```
```python
# 把某人设为 banned_heavy，确认其动态从广场消失
from users.models import Profile, ProfileStatus
Profile.objects.filter(user_id=8).update(status=ProfileStatus.BANNED_HEAVY)
```
（记得还原：`Profile.objects.filter(user_id=8).update(status=ProfileStatus.COMPLETE)`。）

### 实验 7 · 关注与关注流

```powershell
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/users/8/follow -Headers $H
Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/feed/following?limit=5" -Headers $H | ConvertTo-Json -Depth 4
# 预期 {count, next_cursor, has_more, results}；自己的动态不在关注流里（只看我关注的人）
```

### 实验 8 · 读测试

```powershell
python manage.py test feed --noinput
```
重点找：图片数量/大小/真实性的用例、点赞/收藏幂等、删除关闭举报、可见性过滤、`my_posts` 与广场的差异、关注流与楼中楼。

---

## §5 自查题

**Q1. 什么是 N+1？本项目用了哪三种手段规避？**

**参考答案**：取 N 条主记录后又为每条各查一次关联（1+N 次往返），数据量增大就变慢。本项目：①`select_related`（多对一/一对一 JOIN）②`prefetch_related`（一对多/多对多额外一条 IN 查询）③`annotate` + `Count`/`Exists`（把统计下推到数据库，不在 Python 循环里算）。`feed/services.py` 第 77–110 行三件套齐全。

**Q2. `Count("likes", distinct=True)` 里的 `distinct=True` 能不能省？**

**参考答案**：不能。同时 JOIN `likes` 与 `comments` 两张一对多表会让结果行**笛卡尔式相乘**，不 distinct 会把点赞数与评论数都放大。加 `distinct=True` 让数据库按去重后计数。

**Q3. 为什么 `visible_posts` 里必须显式 `order_by`？**

**参考答案**：`annotate` 引入聚合会让 Django 丢弃模型 `Meta.ordering`（`GROUP BY` 与默认排序冲突）。若不显式排序，分页顺序不稳定（可能重复或漏项）。`services.py` 第 109–110 行注释写明了这一点。

**Q4. `PostSerializer` 里那四个计数字段为什么要有 `default=0/False`？**

**参考答案**：`post_detail`（单条 GET）与发布后的回读走的是**没有注解**的查询路径（`Post.objects.get`），此时对象上没有 `like_count` 等属性；给默认值避免序列化报错。注意发布接口仍特意用 `visible_posts(...)` 回读一次，所以正常路径拿到的是真实计数。

**Q5. 为什么 `PostCreateThrottle` 要覆写 `allow_request`？**

**参考答案**：`posts` 视图同时服务 GET（看列表）与 POST（发布），而 `@throttle_classes` 对两者都生效。不覆写的话，刷列表会消耗发布额度（20/天），正常浏览几下就被限。覆写后只对 POST 计数。

**Q6. 删除动态为什么要先关闭待处理举报？**

**参考答案**：否则动态被作者删掉后，运营队列里那条举报会**悬空**（点进去发现对象不存在，无法处理也无法关闭）。`delete_post` 先把待处理举报标成 `handled` 并写 `handled_note="动态已删除"`，同时通知举报者（`services.py` 第 283–289 行）。**作者自删与运营删除共用同一函数**，保证两条入口行为一致。

**Q7. `PostReport.post` 为什么用 `SET_NULL` 而不是 `CASCADE`？**

**参考答案**：动态删除后举报记录要**留档对账**（第 209 行 docstring）。`CASCADE` 会把举报一起删掉，运营就失去了"这条动态曾被举报过"的证据。

**Q8. 用户举报（`moderation.Report`）与动态举报（`feed.PostReport`）为什么不合成一张表？**

**参考答案**：被举报对象的生命周期与外键策略不同（用户不会被删就走 `CASCADE`；动态删除后要留档走 `SET_NULL`），且处理入口不同（用户举报会触发封禁流程，动态举报只处理内容）。**同一概念在不同上下文里可以有不同实现**——读代码时要接受这种"看起来重复"的合理性。

**Q9. 为什么广场列表从 offset 分页改成游标分页？**

**参考答案**：offset 分页在列表顶部插入新行时会重复/漏行，深翻页还要跳读前 N 行。游标用 `(created_at, id)` 定位上一页末尾；`config/cursor.py` 保留 `offset` 兼容路径给旧客户端（`wants_legacy_offset`，第 124–142 行）。

**Q10. 为什么排除重封禁作者要用子查询而不是 `author__profile__status`？**

**参考答案**：后者生成 LEFT JOIN，MySQL 优化器会放弃 `created_at` 索引（`services.py` 第 63–65 行注释：10 万条动态从 ~1ms 变 214ms）。子查询 `author_id__in=(banned ids)` 能走索引。

---

## §6 卡住时查哪里

| 需要 | 去处 |
|---|---|
| 广场接口契约（分页、字段、四态） | [../../api/feed.md](../../api/feed.md) |
| 广场设计意图 | [../../superpowers/archive/specs/2026-09-12-square-feed-design.md](../../superpowers/archive/specs/2026-09-12-square-feed-design.md) |
| 图片上传相关坑 | [../../pitfalls/frontend.md](../../pitfalls/frontend.md)（前端视角）、[../../pitfalls/backend.md](../../pitfalls/backend.md) |
| 游标分页 | `config/cursor.py`、`docs/api/conventions.md` |
| ORM 聚合语义 | Django `annotate` / `aggregation` 文档（只查这两处） |

---

## §7 验收

1. 能默写 `visible_posts` 的可见性规则与四个注解；
2. 实验 3 亲手量过两种写法的查询数差异，并把数字写进笔记；
3. 实验 5 里确认过"动态删除 → 举报被关闭 + 留档（post_id 变 None）"；
4. 能解释 `PostCreateThrottle.allow_request` 的存在理由；
5. 能说出点赞/收藏/关注/楼中楼各落在哪些表与接口；
6. 笔记 `docs/learning/backend-notes/P12-广场feed.md`，勾掉总纲 P12。
