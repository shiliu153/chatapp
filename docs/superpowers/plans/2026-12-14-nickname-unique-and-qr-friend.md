# 昵称唯一与二维码互加好友 — 实施计划

> **给实现者(worker):** 本计划按「一单一条栈」拆成 **4 张工单**,顺序固定
> `B1 → B2 → (A1 ∥ W1)`。每张工单只碰自己的栈,跨栈的契约联动列在对应 Task 里,
> 必须同一次做完,否则 `scripts/verify.sh` 会红。

**Spec:** [2026-12-14-nickname-unique-and-qr-friend-design.md](../specs/2026-12-14-nickname-unique-and-qr-friend-design.md)

**Goal:** 昵称全站唯一并能实时预检(布隆过滤器承担快速判定),每个用户有可扫码的邀请二维码,扫码后走好友申请、对方同意即成为可聊天的配对。

**Architecture:** 唯一性真源是 MySQL 8 表达式唯一索引(`NULLIF(nickname,'')`),布隆过滤器只回答「一定没被占用」;好友申请落在 `discovery` app(与 `Match` 同处),同意后复用现有 `notify_match` 建 IM 配对与灰条。

**Tech Stack:** Django 5.2 + DRF + MySQL 8 + Redis(django_redis)/ Celery / Flutter(Riverpod + go_router)/ Vue 3 + PrimeVue + Tailwind(Ember token)。

## Global Constraints

- 一单一条栈:`backend`(B1/B2)、`app`(A1)、`web`(W1)。**跨栈需求回报主人拆单。**
- 推之前跑对应 `scripts/verify.sh <栈>` 并全绿,把末尾输出贴进 PR 描述(`/mnt/*` 路径会被拒,必须在 Linux/WSL 文件系统里跑)。
- 错误响应一律 `{"code","message","request_id"}`;业务码 = HTTP 前 3 位 + 2 位序号,新增码必须先在 `chatapp/config/error_codes.py` 查重。
- 新增/改 `/api/v1` 接口 → 同一次改动内改 `docs/api/` 分册;对外字段变化 → 重生成 `docs/api/openapi.yml`(**禁止手改**)→ `python scripts/gen_web_schema.py`。
- 新增 `.py` 必须有模块与函数 docstring,公开函数带参数必须写 `参数说明:`(`docs/standards/python.md`)。
- 正文里不许裸写「接口数 / 业务码数 / 文档份数」等 A 类统计数字,改完跑 `python scripts/facts.py --write`。
- 响应路径禁止任何第三方网络调用;跨系统副作用(IM)只走 `im/tasks.py`。
- 数值/颜色/字号/间距/圆角一律用 Ember token 与 `design/tokens/*.json`,**禁止裸 hex 与裸字号**。
- 碰 `app/` UI 的 PR:开成 **draft**,正文写「等待模拟器验收」,不得声称 ready。

## 工单切分与派单

| 工单 | 栈 | Task | 依赖 | 验收命令 |
|---|---|---|---|---|
| **B1** 昵称唯一 + 布隆预检 | backend | Task 1–5 | 无 | `scripts/verify.sh backend` |
| **B2** 二维码邀请 + 好友申请 | backend | Task 6–10 | B1 合并后(共用 `error_codes.py` / `docs/api/users.md` / `settings.py`) | `scripts/verify.sh backend` |
| **A1** App 实时预检 + 二维码/扫码/申请页 | app | Task 11–15 | B2 合并后(需要契约) | `scripts/verify.sh app` |
| **W1** Web 实时预检 + 二维码展示 + 申请收件箱 | web | Task 16–17 | B2 合并后(需要契约) | `scripts/verify.sh web` |

**为什么 B1、B2 不并行:** 两者都要改 `chatapp/config/error_codes.py`、`chatapp/config/settings.py`、`docs/api/errors.md`、`docs/api/users.md` 与 `docs/api/openapi.yml`(生成物)。两条工单同时改同一批文件 → 后合并的那条必冲突,且 OpenAPI 会互相覆盖。串行是这里唯一安全的选择。

**派单口径:** 每张工单先在 GitHub 开 issue,正文按 `.github/ISSUE_TEMPLATE/agent-task.yml` 写「背景 / 验收口径(可执行可判断)/ 影响面(哪条栈)/ 禁止事项 / 该跑哪条栈 / 是否碰 app」,然后评论 `@shiliu655`。**「合并后才发生」的事(CI 某条轨被触发、模拟器验收、生产 Redis 冷启动)不写进验收口径,写进「留给人验」。**

---

## Task 1: 昵称唯一约束 + 迁移内清洗存量重名

**Files:**
- Create: `chatapp/users/nickname_dedupe.py`
- Create: `chatapp/users/migrations/0011_profile_nickname_unique.py`(序号接现有最后一号,开工前 `ls chatapp/users/migrations`)
- Test: `chatapp/users/test_nickname_unique.py`

**Interfaces:**
- Produces:
  - `chatapp.users.nickname_dedupe.plan_renames() -> list[tuple[str, str]]`:返回 `[(旧昵称, 新昵称), ...]`(不含保留者)。
  - `chatapp.users.nickname_dedupe.apply_renames() -> list[tuple[str, str]]`:按计划改名并返回实际改动清单,**幂等**(第二次跑返回空表)。
  - 数据库约束名 `uniq_profile_nickname`。

- [ ] **Step 1: 写失败用例(三件事:唯一生效、空串不冲突、重名被清洗)**

```python
"""昵称唯一约束与存量清洗的用例。

覆盖三件事:非空昵称严格唯一、空昵称可以多行、迁移会把存量重名改成 -2/-3 后缀。
"""

from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.models import User
from users.models import Profile
from users.nickname_dedupe import apply_renames, plan_renames


def make_user(phone: str) -> User:
    """建一个最小账号。

    参数说明:
        phone: 手机号,同库内唯一。

    返回参数:
        新建的 ``User``。
    """
    return User.objects.create_user(phone=phone)


class NicknameUniqueTests(TestCase):
    """唯一索引本身的行为。"""

    def test_same_nickname_rejected(self):
        """两个不同账号不能拥有同一个昵称。"""
        a, b = make_user("13900000001"), make_user("13900000002")
        Profile.objects.create(user=a, nickname="小明")
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                Profile.objects.create(user=b, nickname="小明")

    def test_empty_nickname_allowed_many(self):
        """空昵称映射成 NULL,允许多行(资料没填完的账号)。"""
        for phone in ("13900000011", "13900000012", "13900000013"):
            user = make_user(phone)
            Profile.objects.create(user=user, nickname="")

    def test_case_and_width_are_distinct(self):
        """原样严格唯一:大小写与全半角视为不同昵称。"""
        a, b = make_user("13900000021"), make_user("13900000022")
        Profile.objects.create(user=a, nickname="ｍing")
        Profile.objects.create(user=b, nickname="Ming")


class NicknameDedupeTests(TestCase):
    """存量重名清洗规则。"""

    def setUp(self):
        """造三个同昵称账号(id 升序即注册先后)。"""
        self.first = make_user("13900000031")
        self.second = make_user("13900000032")
        self.third = make_user("13900000033")
        for user in (self.first, self.second, self.third):
            Profile.objects.create(user=user, nickname="小明")

    def test_plan_keeps_oldest(self):
        """计划保留 id 最小的那个,其余加 -2 / -3。"""
        self.assertEqual(plan_renames(), [("小明", "小明-2"), ("小明", "小明-3")])

    def test_apply_renames_and_idempotent(self):
        """执行后昵称互不相同,再跑一次不再改动。"""
        apply_renames()
        names = list(Profile.objects.values_list("nickname", flat=True).order_by("user_id"))
        self.assertEqual(names, ["小明", "小明-2", "小明-3"])
        self.assertEqual(apply_renames(), [])
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test users.test_nickname_unique -v 2
```
Expected: FAIL —— `ModuleNotFoundError: users.nickname_dedupe`。

- [ ] **Step 3: 实现清洗模块**

```python
"""把存量重名昵称改成「原名-2」「原名-3」…,让唯一约束能加上去。

真源说明:昵称唯一的最终裁判是数据库索引(见 ``users/migrations`` 里的
``uniq_profile_nickname``)。本模块只负责在**加约束之前**把已有的重名清干净,
规则由设计文档拍板:保留 ``id`` 最小(注册最早)的那个,其余依次加数字后缀。
"""

from django.db import transaction

from .models import Profile

MAX_NICKNAME_LENGTH = 20
MAX_SUFFIX_TRIES = 100


def _suffixed(nickname: str, suffix: str) -> str:
    """把后缀拼到昵称后面,总长不超 20(超了先截原名)。

    参数说明:
        nickname: 原昵称。
        suffix: 形如 ``-2`` 的后缀。

    返回参数:
        拼接后不超过 20 字的新昵称。

    使用示例:
        ``_suffixed("这是一个特别特别特别长的昵称", "-2")``
    """
    keep = MAX_NICKNAME_LENGTH - len(suffix)
    return f"{nickname[:keep]}{suffix}"


def plan_renames() -> list[tuple[str, str]]:
    """算出需要改名的``(旧昵称, 新昵称)``清单,不写库。

    参数说明:
        无。

    返回参数:
        重名组里除保留者以外的改名计划,按 ``user_id`` 升序。

    使用示例:
        ``python manage.py nickname_dedupe --dry-run`` 打印的就是这份清单。

    备注信息:
        只处理非空昵称;空串在唯一索引里映射 ``NULL``,本身不会冲突。
        新昵称若已被占用(例如库内已有人真的叫 ``小明-2``)就继续递增。
    """
    taken = set(Profile.objects.exclude(nickname="").values_list("nickname", flat=True))
    plan: list[tuple[str, str]] = []
    seen: set[str] = set()
    rows = (Profile.objects.exclude(nickname="")
            .order_by("nickname", "user_id").values_list("id", "nickname"))
    for profile_id, nickname in rows:
        if nickname not in seen:
            seen.add(nickname)
            continue
        for index in range(2, MAX_SUFFIX_TRIES + 1):
            candidate = _suffixed(nickname, f"-{index}")
            if candidate not in taken:
                break
        else:
            candidate = _suffixed(nickname, f"-u{profile_id}")
        taken.add(candidate)
        plan.append((nickname, candidate))
    return plan


def apply_renames() -> list[tuple[str, str]]:
    """按 :func:`plan_renames` 的规则真正改名。

    参数说明:
        无。

    返回参数:
        实际生效的``(旧昵称, 新昵称)``清单;已无重名时返回空表(幂等)。

    使用示例:
        ``apply_renames()``(见 ``users/migrations/0011_profile_nickname_unique.py``)

    备注信息:
        并发安全由迁移的部署时机保证(迁移窗口内没有写昵称的流量)。
        逐行 ``save(update_fields=["nickname"])``:不触发
        ``Profile.save`` 的其它副作用,也不需要绕开唯一索引。
    """
    plan = plan_renames()
    if not plan:
        return []
    applied: list[tuple[str, str]] = []
    with transaction.atomic():
        for old, new in plan:
            profile = (Profile.objects.filter(nickname=old).order_by("user_id").last())
            if profile is None:
                continue
            profile.nickname = new
            profile.save(update_fields=["nickname"])
            applied.append((old, new))
    return applied
```

> 注意 `plan_renames` 的配对:它按 `(nickname, user_id)` 排序遍历,每组第一个进入 `seen` 保留,
> 其后每个都生成一个新名;`apply_renames` 用「取该旧昵称下 `user_id` 最大的行」去改 ——
> 因为规划顺序是升序,改成最大那个等价于「从后往前改」,不会把保留者改掉。

- [ ] **Step 4: 写迁移(先清洗、再建约束)**

```python
"""昵称唯一:`NULLIF(nickname,'')` 上的唯一索引 + 存量重名清洗。

为什么是函数索引:MySQL 不支持部分唯一索引(``UNIQUE ... WHERE ...``),
而 ``Profile.nickname`` 允许空串,普通 ``UNIQUE(nickname)`` 会让第二个空昵称账号插入失败。
``NULLIF(nickname,'')`` 把空串变成 ``NULL``,``NULL`` 在唯一索引里可以重复。

为什么 ``atomic = False``:MySQL 的 DDL 不可回滚,``AddConstraint`` 会隐式提交;
把清洗与建约束放进同一个事务只会得到一个「看起来能回滚但实际不会」的假象。
"""

from django.db import migrations, models
from django.db.models import F, Value
from django.db.models.functions import NullIf

from users.nickname_dedupe import apply_renames


def clean_duplicates(apps, schema_editor):
    """加约束之前把存量重名清干净。

    参数说明:
        apps: 迁移期的 app registry(未使用,清洗走真实模型以保证代码只有一份)。
        schema_editor: 数据库连接包装(未使用)。

    返回参数:
        无返回值。

    使用示例:
        ``migrations.RunPython(clean_duplicates, migrations.RunPython.noop)``
    """
    apply_renames()


class Migration(migrations.Migration):
    """破坏性迁移:会改掉存量重名账号的昵称(见设计文档 §3.5)。"""

    atomic = False

    dependencies = [("users", "0010_profilevoice_pending_token")]

    operations = [
        migrations.RunPython(clean_duplicates, migrations.RunPython.noop),
        migrations.AddConstraint(
            model_name="profile",
            constraint=models.UniqueConstraint(
                expressions=[NullIf(F("nickname"), Value(""))],
                name="uniq_profile_nickname",
            ),
        ),
    ]
```

同时把约束写进模型,让 schema 与代码一致(`chatapp/users/models.py` 的 `Profile.Meta` 加)
—— 注意 **Django 里表达式的 `UniqueConstraint` 放在 `Meta.constraints`**:

```python
    class Meta:
        constraints = [
            # 昵称严格唯一;空串映射 NULL(否则第二个没填昵称的账号插不进去)。
            # MySQL 不支持部分唯一索引,所以用函数索引而不是 condition=(见设计文档 §3.1)。
            models.UniqueConstraint(
                expressions=[NullIf(F("nickname"), Value(""))],
                name="uniq_profile_nickname",
            ),
        ]
```

- [ ] **Step 5: 跑用例确认绿**

```bash
cd chatapp && python manage.py test users.test_nickname_unique -v 2
```
Expected: 5 个用例全 PASS。

- [ ] **Step 6: 方案 B 备用(仅当 Step 4 在 MySQL 8 上抛 `NotSupportedError`)**

若 `migrate` 报「MySQL does not support expression indexes / 不合法的索引表达式」,改用影子列:

```python
class Migration(migrations.Migration):
    """方案 B:用可空唯一影子列表达「非空昵称唯一」。"""

    dependencies = [("users", "0010_profilevoice_pending_token")]

    operations = [
        migrations.AddField(
            model_name="profile",
            field=models.CharField(max_length=20, null=True, blank=True,
                                   unique=True, verbose_name="昵称唯一键"),
        ),
        migrations.RunPython(clean_duplicates, migrations.RunPython.noop),
        migrations.RunSQL(
            "UPDATE users_profile SET nickname_key = NULLIF(nickname, '')",
            migrations.RunSQL.noop,
        ),
    ]
```

并在 `Profile.save()` 里维护 `nickname_key = self.nickname or None`,所有改昵称的路径
都必须走 `save()`(不得用 `queryset.update(nickname=...)`,现在也没有)。**选 B 时在 PR
正文写明原因与 Plan A 失败的那条报错原文。**

- [ ] **Step 7: 提交**

```bash
git add chatapp/users/nickname_dedupe.py chatapp/users/test_nickname_unique.py \
        chatapp/users/models.py chatapp/users/migrations/0011_*.py
git commit -m "feat(users): 昵称加唯一索引并在迁移内清洗存量重名"
```

---

## Task 2: `nickname_dedupe` 管理命令(给人先看清单)

**Files:**
- Create: `chatapp/users/management/commands/nickname_dedupe.py`
- Test: `chatapp/users/test_nickname_unique.py`(追加一个用例)

**Interfaces:**
- Consumes: `users.nickname_dedupe.plan_renames` / `apply_renames`(Task 1)。
- Produces: `python manage.py nickname_dedupe [--dry-run] [--apply]`。

- [ ] **Step 1: 追写失败用例**

```python
class NicknameDedupeCommandTests(TestCase):
    """管理命令:默认只打印清单,``--apply`` 才真的改。"""

    def test_dry_run_does_not_write(self):
        """不带 --apply 时不改库。"""
        from django.core.management import call_command
        from io import StringIO
        for index, phone in enumerate(("13900000041", "13900000042")):
            Profile.objects.create(user=make_user(phone), nickname="小红")
        out = StringIO()
        call_command("nickname_dedupe", "--dry-run", stdout=out)
        self.assertEqual(sorted(Profile.objects.values_list("nickname", flat=True)),
                         ["小红", "小红"])
        self.assertIn("小红-2", out.getvalue())
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test users.test_nickname_unique.NicknameDedupeCommandTests -v 2
```
Expected: FAIL(`Unknown command: 'nickname_dedupe'`)。

- [ ] **Step 3: 实现命令**

```python
"""``python manage.py nickname_dedupe [--dry-run|--apply]``

迁移(``0011_profile_nickname_unique``)已经会自动清洗,这个命令的作用是**让人在执行
迁移前先看到清单**——存量用户昵称会变,这种事不该只出现在迁移日志里。
"""

from django.core.management.base import BaseCommand

from users.nickname_dedupe import apply_renames, plan_renames


class Command(BaseCommand):
    """打印或执行存量重名昵称的改名计划。"""

    help = "列出(或执行)存量重名昵称的改名计划"

    def add_arguments(self, parser):
        """注册命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py nickname_dedupe --dry-run``

        备注信息:
            默认 ``--dry-run``;两个开关互斥,同时给会以 ``--apply`` 为准。
        """
        parser.add_argument("--dry-run", action="store_true", help="只打印计划(默认)")
        parser.add_argument("--apply", action="store_true", help="真的改库")

    def handle(self, *args, **options):
        """执行或打印改名计划。

        参数说明:
            *args: 位置参数,未使用。
            **options: 已解析参数;``apply`` 为真才写库。

        返回参数:
            无返回值;清单写到标准输出。

        使用示例:
            ``python manage.py nickname_dedupe --apply``(见设计文档 §3.5)
        """
        plan = plan_renames()
        for old, new in plan:
            self.stdout.write(f"{old} -> {new}")
        if not options["apply"]:
            self.stdout.write(self.style.WARNING(f"dry-run:待改名 {len(plan)} 条"))
            return
        applied = apply_renames()
        self.stdout.write(self.style.SUCCESS(f"已改名 {len(applied)} 条"))
```

- [ ] **Step 4: 跑用例确认绿 + 提交**

```bash
cd chatapp && python manage.py test users.test_nickname_unique -v 2
git add chatapp/users/management/commands/nickname_dedupe.py chatapp/users/test_nickname_unique.py
git commit -m "feat(users): 新增 nickname_dedupe 命令,迁移前可先看改名清单"
```

---

## Task 3: 布隆过滤器模块

**Files:**
- Create: `chatapp/users/nickname_bloom.py`
- Test: `chatapp/users/test_nickname_bloom.py`

**Interfaces:**
- Produces:
  - `add(nickname: str) -> None`
  - `add_many(nicknames: Iterable[str]) -> int`(返回写入条数)
  - `exists(nickname: str) -> bool`
  - `is_ready() -> bool` / `mark_ready() -> None` / `clear() -> None`
  - `shape() -> tuple[int, int]`(位数组长度 m、哈希个数 k,给测试与排障用)

**设计红线(写错就是正确性 bug):**
1. 过滤器**只允许**用来否定(「一定不存在」),任何调用方都不许把 `exists()=True` 当结论。
2. 每次昵称写入成功后必须 `add()`,否则会出现**假阴性**(= 告诉用户「可用」但提交撞 409)。

- [ ] **Step 1: 写失败用例(四条:写入后可查到、没写过的不命中、参数合理、重建覆盖全量)**

```python
"""昵称布隆过滤器的单元测试。

用例不需要 MySQL,只用 Redis(测试环境落在 DB 15,见 ``config/settings.py``)。
每个用例自己 ``clear()``,避免相互污染。
"""

import math

from django.test import TestCase

from users import nickname_bloom


class NicknameBloomTests(TestCase):
    """过滤器的最小行为契约。"""

    def setUp(self):
        """每个用例前清空过滤器(含就绪哨兵)。"""
        nickname_bloom.clear()

    def test_added_nickname_is_hit(self):
        """写进去的昵称一定要命中(命中不等于占用,只代表要回查 DB)。"""
        nickname_bloom.add("小明")
        self.assertTrue(nickname_bloom.exists("小明"))

    def test_missing_nickname_is_negative(self):
        """没写过的一定不命中 —— 这是「可用」判定的唯一依据。"""
        nickname_bloom.add("小明")
        self.assertFalse(nickname_bloom.exists("小红"))

    def test_shape_matches_design(self):
        """位数组与哈希个数按 容量 200k / 误判率 1e-4 计算,量级要对得上。"""
        bits, hashes = nickname_bloom.shape()
        self.assertGreater(bits, 3_000_000)
        self.assertLess(bits, 5_000_000)
        self.assertEqual(hashes, 13)

    def test_rebuild_sets_ready_and_covers_all(self):
        """重建后哨兵存在,且全量昵称都能命中。"""
        self.assertFalse(nickname_bloom.is_ready())
        written = nickname_bloom.rebuild(["小明", "小红", "小刚"])
        self.assertEqual(written, 3)
        self.assertTrue(nickname_bloom.is_ready())
        for name in ("小明", "小红", "小刚"):
            self.assertTrue(nickname_bloom.exists(name))
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test users.test_nickname_bloom -v 2
```
Expected: FAIL(`No module named 'users.nickname_bloom'`)。

- [ ] **Step 3: 实现模块**

```python
"""昵称布隆过滤器:注册页「这个昵称能不能用」的快速预检。

定位(别写反):**它不是真源**。真源是 ``users_profile`` 上 ``NULLIF(nickname,'')``
的唯一索引。本模块只回答一个问题——「这个昵称**一定**没被占用吗」:

- 返回 ``False``:一定没被占用(前提是写入路径每次都 ``add`` 过,见设计文档 §3.2 第 1 条);
- 返回 ``True``:可能被占用 —— 调用方**必须**回查数据库才能下结论。

为什么允许「残留」:布隆过滤器不能删除元素,用户改名后旧昵称会永远留在里面。这就是
设计文档里说的假阳性,代价只是一次多余的 DB 查询,不会误判「可用」。
"""

from __future__ import annotations

import hashlib
import logging
import math
from collections.abc import Iterable

from django.conf import settings
from django_redis import get_redis_connection

logger = logging.getLogger(__name__)

KEY = "users:nickname:bloom:v1"
READY_KEY = f"{KEY}:ready"
COUNT_KEY = f"{KEY}:count"

CAPACITY = int(getattr(settings, "NICKNAME_BLOOM_CAPACITY", 200_000))
ERROR_RATE = 1e-4
BATCH = 500


def shape() -> tuple[int, int]:
    """按容量与误判率算出位数组长度与哈希个数。

    参数说明:
        无(参数来自模块常量与 settings)。

    返回参数:
        ``(m, k)``:``m`` 是位数组长度(bit),``k`` 是哈希函数个数。

    使用示例:
        ``bits, hashes = shape()``(见 ``users/test_nickname_bloom.py``)

    备注信息:
        标准最优公式 ``m = -n·ln p / (ln2)²``、``k = (m/n)·ln2``;
        ``n`` 取 ``NICKNAME_BLOOM_CAPACITY``,``p`` 固定 1e-4(≈0.46 MB / 13 次哈希)。
    """
    m = int(-(CAPACITY * math.log(ERROR_RATE)) / (math.log(2) ** 2))
    k = max(1, int(round((m / CAPACITY) * math.log(2))))
    return m, k


def _indexes(nickname: str, m: int, k: int) -> list[int]:
    """算出昵称的 ``k`` 个位下标(双哈希)。

    参数说明:
        nickname: 昵称原文(调用方已 strip)。
        m: 位数组长度。
        k: 哈希个数。

    返回参数:
        长度 ``k`` 的下标列表。

    使用示例:
        ``_indexes("小明", 3831261, 13)``

    备注信息:
        双哈希 ``h1 + i·h2`` 是 Kirsch-Mitzenmacher 的经典做法,一次计算得到 k 个独立哈希,
        比调 k 次 ``hashlib`` 便宜;``h2`` 强制为奇数,避免步长与 m 有公因子时下标退化。
    """
    raw = nickname.encode("utf-8")
    h1 = int.from_bytes(hashlib.blake2b(raw, digest_size=8, person=b"nick-1").digest(), "big")
    h2 = int.from_bytes(hashlib.blake2b(raw, digest_size=8, person=b"nick-2").digest(), "big") | 1
    return [(h1 + i * h2) % m for i in range(k)]


def _client():
    """拿原始 Redis 连接(``SETBIT``/``GETBIT`` 不走 Django cache 的序列化)。

    参数说明:
        无。

    返回参数:
        ``redis.Redis`` 连接对象(由 ``django_redis`` 按 ``settings.CACHES`` 复用连接池)。
    """
    return get_redis_connection("default")


def add(nickname: str) -> None:
    """把一个昵称写入过滤器(必须在昵称真实落库之后调用)。

    参数说明:
        nickname: 昵称原文;空串直接忽略(空昵称映射 NULL,不参与唯一性)。

    返回参数:
        无返回值。

    使用示例:
        ``transaction.on_commit(lambda: nickname_bloom.add(profile.nickname), robust=True)``

    备注信息:
        **每次昵称写入成功都必须调它**,漏一次就产生假阴性;写失败只记日志,
        由 ``nickname_bloom_rebuild`` 自愈,绝不能让 Redis 抖动拖垮改名接口。
    """
    nickname = (nickname or "").strip()
    if not nickname:
        return
    m, k = shape()
    client = _client()
    pipe = client.pipeline(transaction=False)
    for index in _indexes(nickname, m, k):
        pipe.setbit(KEY, index, 1)
    pipe.incr(COUNT_KEY)
    pipe.execute()


def add_many(nicknames: Iterable[str]) -> int:
    """批量写入,返回实际写入条数。

    参数说明:
        nicknames: 昵称可迭代对象。

    返回参数:
        写入条数(空串被跳过,不计入)。

    使用示例:
        ``add_many(Profile.objects.exclude(nickname="").values_list("nickname", flat=True))``
    """
    written = 0
    for nickname in nicknames:
        add(nickname)
        written += 1
    return written


def exists(nickname: str) -> bool:
    """问「这个昵称可能被占用吗」。

    参数说明:
        nickname: 昵称原文;空串一律返回 ``False``。

    返回参数:
        ``False`` = **一定没有**人用;``True`` = 可能存在,调用方必须回查数据库。

    使用示例:
        ``if not nickname_bloom.exists(value): return available``

    备注信息:
        全 1 才算命中;任一 bit 为 0 即可断定「没写过」。
    """
    nickname = (nickname or "").strip()
    if not nickname:
        return False
    m, k = shape()
    pipe = _client().pipeline(transaction=False)
    for index in _indexes(nickname, m, k):
        pipe.getbit(KEY, index)
    return all(bool(value) for value in pipe.execute())


def is_ready() -> bool:
    """过滤器是否已建好(哨兵键存在)。

    参数说明:
        无。

    返回参数:
        ``True`` 表示可信;``False`` 表示调用方应改走数据库兜底。

    使用示例:
        ``if not nickname_bloom.is_ready(): return degraded_path()``

    备注信息:
        新环境 / 重建期间哨兵不存在,此时 ``exists()`` 全返回 ``False`` —— 看起来像
        「全都能用」,这正是必须靠哨兵拦住的原因。
    """
    return bool(_client().exists(READY_KEY))


def clear() -> None:
    """清空过滤器与哨兵(测试与重建前用)。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``nickname_bloom.clear()``(见 ``users/test_nickname_bloom.py`` 的 ``setUp``)
    """
    _client().delete(KEY, READY_KEY, COUNT_KEY)


def mark_ready() -> None:
    """置就绪哨兵。

    参数说明:
        无。

    返回参数:
        无返回值。

    使用示例:
        ``nickname_bloom.mark_ready()``(见本文件 ``rebuild``)
    """
    _client().set(READY_KEY, 1)


def rebuild(nicknames: Iterable[str]) -> int:
    """清空后按给定昵称全量重建,并置就绪哨兵。

    参数说明:
        nicknames: 全量昵称(通常是 ``Profile.objects.exclude(nickname="")``)。

    返回参数:
        重建后写入的昵称条数。

    使用示例:
        ``python manage.py nickname_bloom_rebuild``(见 ``docs/ops/runbook.md``)

    备注信息:
        先写临时键再 ``RENAME``:重建过程中进来的查询会看到「旧键仍在」而不是半成品,
        ``RENAME`` 是原子的,切换瞬间完成。
    """
    m, k = shape()
    tmp_key = f"{KEY}:rebuild"
    client = _client()
    client.delete(tmp_key)
    written = 0
    pipe = client.pipeline(transaction=False)
    pending = 0
    for nickname in nicknames:
        nickname = (nickname or "").strip()
        if not nickname:
            continue
        for index in _indexes(nickname, m, k):
            pipe.setbit(tmp_key, index, 1)
        pending += 1
        written += 1
        if pending >= BATCH:
            pipe.execute()
            pipe = client.pipeline(transaction=False)
            pending = 0
    if pending:
        pipe.execute()
    client.rename(tmp_key, KEY)
    client.set(COUNT_KEY, written)
    mark_ready()
    logger.info("昵称布隆过滤器重建完成:nicknames=%s", written)
    return written
```

- [ ] **Step 4: 加重建命令 + 跑用例**

```python
"""``python manage.py nickname_bloom_rebuild``:按库内全量昵称重建布隆过滤器。"""

from django.core.management.base import BaseCommand

from users import nickname_bloom
from users.models import Profile


class Command(BaseCommand):
    """全量重建昵称布隆过滤器(幂等)。"""

    help = "按库内全量昵称重建昵称布隆过滤器"

    def handle(self, *args, **options):
        """执行重建并输出条数。

        参数说明:
            *args: 位置参数,未使用。
            **options: 已解析参数,未使用。

        返回参数:
            无返回值;条数写到标准输出。

        使用示例:
            ``python manage.py nickname_bloom_rebuild``(见设计文档 §3.3)

        备注信息:
            上线/迁移后**必须跑一次**:否则过滤器为空,所有查询都退化成 DB 兜底
            (结果仍然正确,只是慢,并且接口会一直带 ``degraded=true``)。
        """
        names = Profile.objects.exclude(nickname="").values_list("nickname", flat=True)
        written = nickname_bloom.rebuild(names)
        self.stdout.write(self.style.SUCCESS(f"重建完成:{written} 条"))
```

```bash
cd chatapp && python manage.py test users.test_nickname_bloom -v 2
```
Expected: 4 个用例全 PASS。

- [ ] **Step 5: 提交**

```bash
git add chatapp/users/nickname_bloom.py chatapp/users/test_nickname_bloom.py \
        chatapp/users/management/commands/nickname_bloom_rebuild.py
git commit -m "feat(users): 昵称布隆过滤器与重建命令"
```

---

## Task 4: 昵称可用性判定服务 + 接口

**Files:**
- Create: `chatapp/users/nicknames.py`
- Modify: `chatapp/users/throttles.py`(加 `NicknameCheckThrottle`)
- Modify: `chatapp/config/settings.py`(`DEFAULT_THROTTLE_RATES` 加 `nickname_check`)
- Modify: `chatapp/config/error_codes.py`(加 `NICKNAME_TAKEN = 40902`)
- Modify: `chatapp/users/views.py`(加 `nickname_available`)
- Modify: `chatapp/users/urls.py`(加路由)
- Test: `chatapp/users/test_nickname_available.py`

**Interfaces:**
- Produces:
  - `users.nicknames.nickname_problem(value: str) -> str | None`:返回 `blocked_word` / `too_short` / `too_long` / `invalid_char` / `None`。
  - `users.nicknames.availability(nickname: str, *, viewer) -> dict`:返回 `{"nickname","available","reason","degraded"}`。
- Consumes: `users.nickname_bloom`(Task 3)。

- [ ] **Step 1: 写失败用例**

```python
"""``GET /api/v1/users/nickname/available`` 的接口测试。"""

from rest_framework.test import APITestCase

from accounts.models import User
from users import nickname_bloom
from users.models import Profile


class NicknameAvailableApiTests(APITestCase):
    """输入框预检接口的契约。"""

    url = "/api/v1/users/nickname/available"

    def setUp(self):
        """建两个账号;过滤器按库内现状重建,保证「正常态」。"""
        self.me = User.objects.create_user(phone="13900000101")
        self.other = User.objects.create_user(phone="13900000102")
        Profile.objects.create(user=self.other, nickname="小明")
        nickname_bloom.rebuild(["小明"])
        self.client.force_authenticate(self.me)

    def test_taken_nickname_reported_unavailable(self):
        """别人在用的昵称:available=false + reason=taken。"""
        resp = self.client.get(self.url, {"nickname": "小明"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["available"], False)
        self.assertEqual(resp.json()["reason"], "taken")
        self.assertEqual(resp.json()["degraded"], False)

    def test_free_nickname_available_without_db_hit(self):
        """没人用的昵称:available=true,且不走降级。"""
        resp = self.client.get(self.url, {"nickname": "小红"})
        self.assertEqual(resp.json()["available"], True)
        self.assertIsNone(resp.json()["reason"])

    def test_own_nickname_counts_as_available(self):
        """编辑资料时,自己当前昵称不算被占用。"""
        Profile.objects.create(user=self.me, nickname="小明")
        nickname_bloom.rebuild(["小明"])
        self.assertEqual(self.client.get(self.url, {"nickname": "小明"}).json()["available"], True)

    def test_degraded_when_filter_not_ready(self):
        """过滤器没建好:走 DB 兜底并标 degraded。"""
        nickname_bloom.clear()
        data = self.client.get(self.url, {"nickname": "小明"}).json()
        self.assertEqual(data["available"], False)
        self.assertEqual(data["degraded"], True)

    def test_blocked_word_reported(self):
        """违禁词就地返回,不抛 4xx(输入框要逐字提示)。"""
        data = self.client.get(self.url, {"nickname": "代开发票找我"}).json()
        self.assertEqual(data["available"], False)
        self.assertEqual(data["reason"], "blocked_word")

    def test_too_long_reported(self):
        """21 个字超长。"""
        data = self.client.get(self.url, {"nickname": "长" * 21}).json()
        self.assertEqual(data["reason"], "too_long")
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test users.test_nickname_available -v 2
```
Expected: FAIL(404,路由不存在)。

- [ ] **Step 3: 实现判定服务**

```python
"""昵称可用性判定:格式校验 + 布隆预检 + 数据库兜底。

三层顺序不能换:
1. 格式(`nickname_problem`)——纯内存,最便宜;
2. 布隆过滤器 —— 一次 Redis 往返,能回答「一定没人用」;
3. 数据库 —— 只有前两层都不能下结论时才查,且**唯一的真源**。
"""

from moderation.text_check import find_blocked_word

from .models import Profile
from . import nickname_bloom

MAX_LENGTH = 20


def nickname_problem(value: str) -> str | None:
    """检查昵称格式,返回原因码。

    参数说明:
        value: 已 strip 的昵称。

    返回参数:
        ``too_short`` / ``too_long`` / ``invalid_char`` / ``blocked_word`` / ``None``。

    使用示例:
        ``nickname_problem("小明") is None``(见 ``users/nicknames.py::availability``)

    备注信息:
        只做「格式」判断,不查库;违禁词表来自 ``moderation.text_check``,
        与 ``ProfileUpdateSerializer.validate_nickname`` 共用同一份。
    """
    if not value:
        return "too_short"
    if len(value) > MAX_LENGTH:
        return "too_long"
    if any(ord(ch) < 32 for ch in value):
        return "invalid_char"
    if find_blocked_word(value):
        return "blocked_word"
    return None


def availability(nickname: str, *, viewer) -> dict:
    """判定一个昵称对 ``viewer`` 是否可用。

    参数说明:
        nickname: 用户输入的昵称(可能带首尾空白)。
        viewer: 当前登录用户;自己的当前昵称不算被占用。

    返回参数:
        ``{"nickname", "available", "reason", "degraded"}``,字段口径见
        ``docs/api/users.md`` 的昵称可用性一节。

    使用示例:
        ``availability("小明", viewer=request.user)``(见 ``users/views.py`` 的
        ``nickname_available``)

    备注信息:
        ``degraded=True`` 表示布隆过滤器不可信、结果来自数据库直查 —— 结果仍然正确,
        但客户端不应展示「可用」绿勾(降级期不做乐观暗示)。
    """
    value = (nickname or "").strip()
    problem = nickname_problem(value)
    if problem is not None:
        return {"nickname": value, "available": False, "reason": problem, "degraded": False}

    occupancy = Profile.objects.filter(nickname=value).exclude(user=viewer)

    if not nickname_bloom.is_ready():
        taken = occupancy.exists()
        return {"nickname": value, "available": not taken,
                "reason": "taken" if taken else None, "degraded": True}

    if not nickname_bloom.exists(value):
        # 无假阴性 ⇒ 一定没人用,连 DB 都不用查
        return {"nickname": value, "available": True, "reason": None, "degraded": False}

    taken = occupancy.exists()
    return {"nickname": value, "available": not taken,
            "reason": "taken" if taken else None, "degraded": False}
```

- [ ] **Step 4: 加限流、业务码、视图、路由**

`chatapp/config/error_codes.py`:

```python
# 昵称唯一(2026-12-14):提交态撞唯一索引。**一码一义**:不复用 40901(上传幂等中),
# 也不复用 42201(参数取值不合法)—— 这一条对客户端的意思是「这个名字刚被别人占了」。
NICKNAME_TAKEN = 40902
```

`chatapp/config/settings.py` 的 `DEFAULT_THROTTLE_RATES` 里加一行(放在 `"probe"` 附近):

```python
        # 昵称预检是输入框逐字触发的接口:一次打字 20 个字符、debounce 400ms,
        # 正常用户 60/min 够够的;脚本刷接口会被这条挡住。
        "nickname_check": os.getenv("NICKNAME_CHECK_RATE", "60/min"),
```

`chatapp/users/throttles.py`:

```python
class NicknameCheckThrottle(UserScopedThrottle):
    """按用户限流昵称可用性预检;额度见 ``settings.DEFAULT_THROTTLE_RATES["nickname_check"]``。"""

    scope = "nickname_check"
```

`chatapp/users/views.py`(注意 docstring 五小节,公开函数带 `参数说明:`):

```python
@extend_schema(parameters=[OpenApiParameter(
    name="nickname", location="query", required=True,
    description="待检查的昵称(会 strip)")],
    responses={200: inline_serializer("NicknameAvailable", fields={
        "nickname": serializers.CharField(),
        "available": serializers.BooleanField(),
        "reason": serializers.CharField(required=False, allow_null=True),
        "degraded": serializers.BooleanField(),
    })})
@api_view(["GET"])
@throttle_classes([NicknameCheckThrottle])
def nickname_available(request):
    """检查昵称是否可用(GET /api/v1/users/nickname/available)。

    参数说明:
        request: DRF 请求对象,query 里带 ``nickname``。

    返回参数:
        ``{nickname, available, reason, degraded}``;输入不合法也返回 200,
        用 ``available=false`` + ``reason`` 表达(输入框要逐字提示,不弹错误页)。

    使用示例:
        ``client.get("/api/v1/users/nickname/available", {"nickname": "小明"})``

    备注信息:
        判定链条见 ``users.nicknames.availability``:格式 → 布隆过滤器 → 数据库。
        本接口**只做提示**,硬拦截在 ``PATCH /users/me``(撞唯一索引回 409 + ``40902``)。
    """
    data = nicknames.availability(request.query_params.get("nickname", ""),
                                  viewer=request.user)
    return Response(data)
```

`chatapp/users/urls.py` 里加(放在 `path("me", ...)` 之前都行,它是字面量路径):

```python
    path("nickname/available", views.nickname_available),
```

- [ ] **Step 5: 跑用例确认绿**

```bash
cd chatapp && python manage.py test users.test_nickname_available -v 2
```
Expected: 6 个用例全 PASS。

- [ ] **Step 6: 提交**

```bash
git add chatapp/users/nicknames.py chatapp/users/test_nickname_available.py \
        chatapp/users/throttles.py chatapp/users/views.py chatapp/users/urls.py \
        chatapp/config/settings.py chatapp/config/error_codes.py
git commit -m "feat(users): 昵称可用性预检接口(布隆过滤器 + DB 兜底)"
```

---

## Task 5: 提交态硬拦截 + 契约文档(B1 收口)

**Files:**
- Modify: `chatapp/users/views.py`(`me` 的 PATCH 分支)
- Modify: `chatapp/users/serializers.py`(`validate_nickname` 加长度/字符校验)
- Modify: `docs/api/users.md`(新增「昵称可用性」一节)
- Modify: `docs/api/errors.md`(补 `40902`)
- Regenerate: `docs/api/openapi.yml`、`web/src/api/schema.d.ts`
- Test: `chatapp/users/test_nickname_unique.py`(追加提交态用例)

**Interfaces:**
- Consumes: `users.nicknames.nickname_problem`(Task 4)、`config.error_codes.NICKNAME_TAKEN`。
- Produces: `PATCH /api/v1/users/me` 在昵称被占用时返回 `409 + 40902`。

- [ ] **Step 1: 写失败用例(应用层预检 + 并发兜底)**

```python
class NicknamePatchConflictTests(APITestCase):
    """通过 ``PATCH /users/me`` 提交昵称时的两种冲突路径。"""

    def setUp(self):
        """两个账号 + 过滤器就绪。"""
        self.me = User.objects.create_user(phone="13900000201")
        self.other = User.objects.create_user(phone="13900000202")
        Profile.objects.create(user=self.other, nickname="小明")
        nickname_bloom.rebuild(["小明"])
        self.client.force_authenticate(self.me)

    def test_patch_taken_nickname_returns_409(self):
        """先查后写:命中已占用 → 409 + 40902,且自己的资料没被改。"""
        resp = self.client.patch("/api/v1/users/me", {"nickname": "小明"}, format="json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40902)
        self.assertNotEqual(getattr(self.me.profile, "nickname", ""), "小明")

    def test_patch_race_conflict_returns_409(self):
        """并发兜底:应用层检查通过、写入撞唯一索引时同样回 409 + 40902。"""
        from unittest.mock import patch
        from django.db import IntegrityError
        with patch("users.views._nickname_taken", return_value=False), \
             patch.object(Profile, "save", side_effect=IntegrityError("dup")):
            resp = self.client.patch("/api/v1/users/me", {"nickname": "小红"}, format="json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40902)

    def test_successful_patch_updates_bloom(self):
        """改成功的昵称立刻进过滤器(否则新用户会看到假阴性)。"""
        self.client.patch("/api/v1/users/me", {"nickname": "小红"}, format="json")
        self.assertTrue(nickname_bloom.exists("小红"))
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test users.test_nickname_unique.NicknamePatchConflictTests -v 2
```
Expected: FAIL(返回 200 而不是 409)。

- [ ] **Step 3: 实现**

`chatapp/users/views.py` 顶部加一个私有助手(模块内函数也要 docstring):

```python
def _nickname_taken(nickname: str, *, viewer) -> bool:
    """昵称是否已被别人占用。

    参数说明:
        nickname: 已 strip 的昵称。
        viewer: 当前用户;自己的当前昵称不算占用。

    返回参数:
        ``True`` 表示被占用。

    使用示例:
        ``if _nickname_taken(payload["nickname"], viewer=request.user): ...``

    备注信息:
        只用数据库判定(写入前必须精确),不走布隆过滤器 —— 过滤器会假阳性,
        拿它当「拒绝理由」会误伤用户。过滤器只服务「实时提示」那条链路。
    """
    return Profile.objects.filter(nickname=nickname).exclude(user=viewer).exists()
```

`me` 视图的 PATCH 分支里,在 `serializer.validated_data` 拿到之后、写库之前插入:

```python
    new_nickname = serializer.validated_data.get("nickname")
    if new_nickname:
        if _nickname_taken(new_nickname, viewer=request.user):
            raise NicknameTaken("这个昵称已经被使用了,换一个吧")
        if profile.nickname != new_nickname:
            # 写入成功后把新昵称放进过滤器(无假阴性靠这一步);
            # 失败只记日志,由 nickname_bloom_rebuild 自愈。
            transaction.on_commit(
                lambda value=new_nickname: nickname_bloom.add(value), robust=True)
```

并在写入处包一层并发兜底:

```python
    try:
        with transaction.atomic():
            ...既有写入逻辑...
    except IntegrityError:
        # 并发:两个请求同时通过上面的检查,数据库唯一索引只放行一个
        raise NicknameTaken("这个昵称已经被使用了,换一个吧")
```

`NicknameTaken` 是一个 `APIException` 子类(放在 `chatapp/users/views.py` 文件内或
`chatapp/config/exceptions.py`,与项目现有异常风格一致):

```python
class NicknameTaken(APIException):
    """昵称被占用(409 + 40902)。

    参数说明:
        detail: 面向用户的中文提示。

    返回参数:
        无(构造即异常)。

    使用示例:
        ``raise NicknameTaken("这个昵称已经被使用了,换一个吧")``

    备注信息:
        ``code`` 直接取 ``error_codes.NICKNAME_TAKEN``,与 ``docs/api/errors.md`` 同源。
    """

    status_code = 409
    default_code = error_codes.NICKNAME_TAKEN
```

> 具体实现以项目现成的业务异常写法为准(`chatapp/accounts/exceptions.py` 是最接近的样板:
> 覆写 `status_code` / `default_code` 并在 `__init__` 里把 `code` 塞进响应体)。**照那份抄,不要另立风格。**

`chatapp/users/serializers.py::validate_nickname` 补长度与不可打印字符:

```python
    def validate_nickname(self, value):
        """校验昵称:违禁词 + 长度 + 不可打印字符 + strip。

        ... (保留原有小节)

        备注信息:
            唯一性**不在这里**判:这里是字段级校验,查库会拖慢序列化并被并发绕过;
            唯一性由 ``users/views.py::me`` 的提交检查 + 数据库唯一索引兜底。
        """
        from .nicknames import nickname_problem
        cleaned = (value or "").strip()
        problem = nickname_problem(cleaned)
        if problem == "blocked_word":
            raise serializers.ValidationError("昵称包含违规内容,请修改")
        if problem == "too_short":
            raise serializers.ValidationError("昵称不能为空")
        if problem == "too_long":
            raise serializers.ValidationError("昵称最多 20 个字")
        if problem == "invalid_char":
            raise serializers.ValidationError("昵称包含不可见字符")
        return cleaned
```

- [ ] **Step 4: 生成契约与文档**

```bash
cd chatapp && python manage.py spectacular --file ../docs/api/openapi.yml --validate
cd .. && python scripts/gen_web_schema.py
python scripts/facts.py --write
```

`docs/api/users.md` 按现有分册体例追加一节(编号接着现有最后一节),内容必须包含:
接口、鉴权、限流、接口描述、**请求参数表**、**响应参数表**、请求示例、响应示例、错误码表
—— 字段名与 `openapi.yml` 逐字一致(`config/test_schema_contract.py` 会双向比对)。

`docs/api/errors.md` 按现有表格体例补 `40902`,说明「客户端应换一个昵称,不要重试」。

- [ ] **Step 5: 全量后端验证**

```bash
scripts/verify.sh backend
```
Expected: 全绿(含 `CommentCoverageTests`、`ApiDocsCoverageTests`、`OpenApiSchemaTests`、生成物校验)。把末尾输出留进 PR 描述。

- [ ] **Step 6: 提交**

```bash
git add -A
git commit -m "feat(users): 昵称提交态硬拦截 409/40902 并补齐契约文档"
```

---

## Task 6: `FriendRequest` 模型 + 通知类型

**Files:**
- Modify: `chatapp/discovery/models.py`(新增 `FriendRequestStatus` / `FriendRequest`)
- Create: `chatapp/discovery/migrations/0004_friendrequest.py`
- Modify: `chatapp/notifications/models.py`(`NotificationKind` 加 `FRIEND_REQUEST`)
- Modify: `chatapp/notifications/services.py`(`PREFERENCE_BY_KIND` 加一行)
- Test: `chatapp/discovery/test_friend_request_model.py`

**Interfaces:**
- Produces:
  - `discovery.models.FriendRequestStatus`(`PENDING` / `ACCEPTED` / `REJECTED` / `CANCELLED`)
  - `discovery.models.FriendRequest` 字段:`from_user` / `to_user` / `status` / `message` / `pending_key` / `created_at` / `handled_at`
  - `FriendRequest.mark(status, *, now=None) -> None`:唯一的状态迁移入口(维护 `pending_key` 与 `handled_at`)

- [ ] **Step 1: 写失败用例**

```python
"""``FriendRequest`` 的模型级契约:唯一待处理、不能加自己、状态迁移维护 pending_key。"""

from django.db import IntegrityError, transaction
from django.test import TestCase

from accounts.models import User
from discovery.models import FriendRequest, FriendRequestStatus


class FriendRequestModelTests(TestCase):
    """模型不变量。"""

    def setUp(self):
        """两个账号。"""
        self.a = User.objects.create_user(phone="13900000301")
        self.b = User.objects.create_user(phone="13900000302")

    def test_pending_key_blocks_second_pending(self):
        """同一对只能有一条待处理申请(MySQL 没有部分唯一索引,靠可空唯一列)。"""
        FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FriendRequest.objects.create(from_user=self.a, to_user=self.b)

    def test_handled_request_frees_the_slot(self):
        """处理掉之后可以再申请(唯一键被置空)。"""
        first = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        first.mark(FriendRequestStatus.REJECTED)
        second = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        self.assertEqual(second.status, FriendRequestStatus.PENDING)

    def test_cannot_request_self(self):
        """不能加自己。"""
        with self.assertRaises(IntegrityError):
            with transaction.atomic():
                FriendRequest.objects.create(from_user=self.a, to_user=self.a)

    def test_mark_sets_handled_at(self):
        """处理时间落在 mark 里。"""
        request = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        request.mark(FriendRequestStatus.ACCEPTED)
        request.refresh_from_db()
        self.assertIsNotNone(request.handled_at)
        self.assertIsNone(request.pending_key)
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test discovery.test_friend_request_model -v 2
```
Expected: FAIL(`ImportError: cannot import name 'FriendRequest'`)。

- [ ] **Step 3: 实现模型**

```python
class FriendRequestStatus(models.TextChoices):
    """好友申请的状态。

    状态迁移只走 ``FriendRequest.mark()``:它同时维护 ``pending_key`` 与 ``handled_at``,
    绕过它就等于让「同一对只能有一条待处理」失效。
    """

    PENDING = "pending", "待处理"
    ACCEPTED = "accepted", "已同意"
    REJECTED = "rejected", "已拒绝"
    CANCELLED = "cancelled", "已撤回"


class FriendRequest(models.Model):
    """扫码发起的好友申请(对方同意后才建配对)。

    Attributes:
        from_user: 申请人。
        to_user: 被申请人。
        status: 见 ``FriendRequestStatus``。
        message: 申请附言(≤100 字,过违禁词)。
        pending_key: ``"{from_id}:{to_id}"``,仅 ``pending`` 时有值;
            用可空唯一列表达「同一对只有一条待处理」——MySQL 不支持部分唯一索引。
        handled_at: 同意/拒绝/撤回的时间。
    """

    from_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                  related_name="friend_requests_sent")
    to_user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE,
                                related_name="friend_requests_received")
    status = models.CharField("状态", max_length=10, choices=FriendRequestStatus.choices,
                              default=FriendRequestStatus.PENDING)
    message = models.CharField("申请附言", max_length=100, blank=True)
    pending_key = models.CharField("待处理唯一键", max_length=40, null=True, blank=True,
                                   unique=True)
    created_at = models.DateTimeField(auto_now_add=True)
    handled_at = models.DateTimeField("处理时间", null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(condition=~Q(from_user=F("to_user")),
                                   name="friend_request_no_self"),
        ]
        indexes = [
            models.Index(fields=["to_user", "status"], name="idx_friend_req_inbox"),
            models.Index(fields=["from_user", "status"], name="idx_friend_req_outbox"),
        ]

    def save(self, *args, **kwargs):
        """写库前把状态同步到 ``pending_key``。

        参数说明:
            *args: 透传给 ``Model.save``。
            **kwargs: 透传(如 ``update_fields``)。

        返回参数:
            无返回值。

        使用示例:
            ``FriendRequest.objects.create(from_user=a, to_user=b)``

        备注信息:
            维护点**只此一处**;任何地方直接 ``queryset.update(status=...)`` 都会让
            ``pending_key`` 过期,必须改用 :meth:`mark`。
        """
        self.pending_key = (
            f"{self.from_user_id}:{self.to_user_id}"
            if self.status == FriendRequestStatus.PENDING else None)
        super().save(*args, **kwargs)

    def mark(self, status: str, *, now=None) -> None:
        """把申请迁移到终态并落库。

        参数说明:
            status: 目标状态(``accepted`` / ``rejected`` / ``cancelled``)。
            now: 处理时间;缺省取 ``timezone.now()``,测试可注入。

        返回参数:
            无返回值。

        使用示例:
            ``request.mark(FriendRequestStatus.ACCEPTED)``(见 ``discovery/friend_views.py``)

        备注信息:
            不做状态前置校验(调用方已用 ``select_for_update`` 锁行并过滤 ``pending``);
            这里只负责把 ``handled_at`` 与 ``pending_key`` 写对。
        """
        self.status = status
        self.handled_at = now or timezone.now()
        self.save(update_fields=["status", "handled_at", "pending_key"])
```

- [ ] **Step 4: 通知类型**

`chatapp/notifications/models.py` 的 `NotificationKind` 加:

```python
    FRIEND_REQUEST = "friend_request", "好友申请"
```

`chatapp/notifications/services.py` 的 `PREFERENCE_BY_KIND` 加:

```python
    NotificationKind.FRIEND_REQUEST: "social",
```

- [ ] **Step 5: 生成迁移并跑用例**

```bash
cd chatapp && python manage.py makemigrations discovery notifications
python manage.py test discovery.test_friend_request_model -v 2
```
Expected: 迁移生成成功,4 个用例全 PASS。

- [ ] **Step 6: 提交**

```bash
git add chatapp/discovery/models.py chatapp/discovery/migrations/*_friendrequest.py \
        chatapp/notifications/models.py chatapp/notifications/services.py \
        chatapp/notifications/migrations/* chatapp/discovery/test_friend_request_model.py
git commit -m "feat(discovery): 好友申请模型与 friend_request 通知类型"
```

---

## Task 7: 邀请码签发 + `GET /users/me/qr`

**Files:**
- Create: `chatapp/users/qr_invite.py`
- Modify: `chatapp/config/settings.py`(`QR_INVITE_TTL` / `QR_INVITE_SECRET` / 限流额度)
- Modify: `chatapp/users/views.py`(`my_qr`)、`chatapp/users/urls.py`
- Test: `chatapp/users/test_qr_invite.py`

**Interfaces:**
- Produces:
  - `users.qr_invite.issue(user_id: int, *, now=None) -> dict`:`{"payload","expires_at","ttl"}`
  - `users.qr_invite.parse(payload: str, *, now=None) -> int | None`:`user_id` 或 `None`
- Consumes: 无。

- [ ] **Step 1: 写失败用例**

```python
"""邀请码签名与 ``GET /users/me/qr`` 的用例。"""

from django.test import TestCase, override_settings
from rest_framework.test import APITestCase

from accounts.models import User
from users import qr_invite


class QrInviteSignTests(TestCase):
    """签名本身:自洽、过期、被篡改、乱码。"""

    def test_roundtrip(self):
        """签发后解析回同一个 user_id。"""
        payload = qr_invite.issue(42)["payload"]
        self.assertEqual(qr_invite.parse(payload), 42)

    def test_expired_rejected(self):
        """过期后解析为 None。"""
        issued = qr_invite.issue(42)
        self.assertIsNone(qr_invite.parse(issued["payload"], now=issued["expires_at"] + 1))

    def test_tampered_user_id_rejected(self):
        """改 user_id 但沿用旧签名 → 无效。"""
        payload = qr_invite.issue(42)["payload"]
        self.assertIsNone(qr_invite.parse(payload.replace("/u/42", "/u/43")))

    def test_garbage_rejected(self):
        """乱码不抛异常,只返回 None。"""
        for bad in ("", "hello", "chatapp://add/u/x?e=1&k=2", "chatapp://other/u/1?e=9&k=1"):
            self.assertIsNone(qr_invite.parse(bad))


@override_settings(QR_INVITE_TTL=600)
class MyQrApiTests(APITestCase):
    """``GET /api/v1/users/me/qr`` 的契约。"""

    def setUp(self):
        """登录一个用户。"""
        self.me = User.objects.create_user(phone="13900000401")
        self.client.force_authenticate(self.me)

    def test_returns_payload_with_ttl(self):
        """返回 payload / expires_at / ttl,并且可以被自己的解析器解回。"""
        data = self.client.get("/api/v1/users/me/qr").json()
        self.assertEqual(data["ttl"], 600)
        self.assertEqual(qr_invite.parse(data["payload"]), self.me.id)
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test users.test_qr_invite -v 2
```
Expected: FAIL(`No module named 'users.qr_invite'`)。

- [ ] **Step 3: 实现签名模块**

```python
"""好友邀请二维码的内容:签名 + 过期时间。

格式:``chatapp://add/u/<user_id>?e=<过期时间戳>&k=<签名前 32 位 hex>``
签名:``HMAC-SHA256(secret, f"{user_id}|{e}")`` 的前 32 位。

为什么签名而不加密:``user_id`` 本来就不是秘密(``GET /users/<id>`` 就是公开资料卡),
签名要解决的是「不能伪造一张指向任意账号的有效码」和「不能把 id 改大改小去试探」。
为什么 TTL 只有 10 分钟:二维码会被截图外泄,短 TTL 把窗口压到可接受范围;
刷新对用户是零成本的(打开页面就换一张)。
"""

import hashlib
import hmac
import logging
import time
from urllib.parse import parse_qs, urlparse

from django.conf import settings

logger = logging.getLogger(__name__)

PREFIX = "chatapp://add"
SIG_LEN = 32


def _secret() -> bytes:
    """取签名密钥。

    参数说明:
        无。

    返回参数:
        密钥字节串(``QR_INVITE_SECRET`` 优先,未配置回落 ``SECRET_KEY``)。

    使用示例:
        ``hmac.new(_secret(), msg, hashlib.sha256)``

    备注信息:
        不新增「缺失即拒绝启动」的硬检查:二维码是非核心路径,不值得为它增加一次
        部署事故面。轮换 ``SECRET_KEY`` 会让在途二维码全部失效,这是可接受的。
    """
    return (getattr(settings, "QR_INVITE_SECRET", "") or settings.SECRET_KEY).encode()


def _sign(user_id: int, expires_at: int) -> str:
    """算签名。

    参数说明:
        user_id: 账号 id。
        expires_at: 过期时间戳(秒)。

    返回参数:
        32 位十六进制签名片段。

    使用示例:
        ``_sign(42, 1765000000)``
    """
    message = f"{user_id}|{expires_at}".encode()
    return hmac.new(_secret(), message, hashlib.sha256).hexdigest()[:SIG_LEN]


def issue(user_id: int, *, now: int | None = None) -> dict:
    """签发一张邀请码。

    参数说明:
        user_id: 账号 id。
        now: 当前时间戳(秒),测试可注入。

    返回参数:
        ``{"payload", "expires_at", "ttl"}``。

    使用示例:
        ``payload = issue(request.user.id)["payload"]``(见 ``users/views.py::my_qr``)

    备注信息:
        TTL 取 ``settings.QR_INVITE_TTL``(默认 600 秒)。每次调用都重新签名,
        所以同一用户短时间内多次请求会得到不同 payload —— 客户端只需用最新那张。
    """
    ttl = int(getattr(settings, "QR_INVITE_TTL", 600))
    current = int(now if now is not None else time.time())
    expires_at = current + ttl
    payload = f"{PREFIX}/u/{user_id}?e={expires_at}&k={_sign(user_id, expires_at)}"
    return {"payload": payload, "expires_at": expires_at, "ttl": ttl}


def parse(payload: str, *, now: int | None = None) -> int | None:
    """解析并校验邀请码。

    参数说明:
        payload: 二维码内容。
        now: 当前时间戳(秒),测试可注入。

    返回参数:
        有效时返回被邀请人的 ``user_id``;格式不认识、签名不符、已过期的统一返回 ``None``。

    使用示例:
        ``target_id = parse(body["payload"])``(见 ``discovery/friend_views.py``)

    备注信息:
        **三种失败不区分**:调用方一律回 ``400 + 40007``,否则等于告诉扫描方
        「这个 user_id 是真的,只是签名错了」。
    """
    try:
        parsed = urlparse((payload or "").strip())
        if f"{parsed.scheme}://{parsed.netloc}" != PREFIX:
            return None
        segments = [part for part in parsed.path.split("/") if part]
        if len(segments) != 2 or segments[0] != "u":
            return None
        user_id = int(segments[1])
        query = parse_qs(parsed.query)
        expires_at = int(query["e"][0])
        signature = query["k"][0]
    except (ValueError, KeyError, IndexError):
        return None
    current = int(now if now is not None else time.time())
    if expires_at <= current:
        return None
    if not hmac.compare_digest(signature, _sign(user_id, expires_at)):
        return None
    return user_id
```

`chatapp/config/settings.py` 加(放在准入配置附近,注释写清为什么):

```python
# 二维码好友邀请(2026-12-14):TTL 默认 10 分钟 —— 二维码会被截图外泄,
# 短 TTL 把窗口压到可接受范围,而刷新对用户零成本(打开页面就换一张)。
QR_INVITE_TTL = int(os.getenv("QR_INVITE_TTL", "600"))
# 密钥优先用独立 env;未配置时回落 SECRET_KEY(轮换 SECRET_KEY 会让在途二维码失效,可接受)。
QR_INVITE_SECRET = os.getenv("QR_INVITE_SECRET", "")
```

`DEFAULT_THROTTLE_RATES` 再加两条:

```python
        "qr_invite": os.getenv("QR_INVITE_RATE", "60/hour"),
        "friend_request_write": os.getenv("FRIEND_REQUEST_WRITE_RATE", "60/hour"),
        "friend_request_read": os.getenv("FRIEND_REQUEST_READ_RATE", "480/hour"),
```

- [ ] **Step 4: 加接口与路由**

```python
@extend_schema(responses={200: inline_serializer("MyQrPayload", fields={
    "payload": serializers.CharField(),
    "expires_at": serializers.IntegerField(),
    "ttl": serializers.IntegerField(),
})})
@api_view(["GET"])
@throttle_classes([QrInviteThrottle])
def my_qr(request):
    """签发我的好友邀请二维码内容(GET /api/v1/users/me/qr)。

    参数说明:
        request: DRF 请求对象;用户取自令牌。

    返回参数:
        ``{payload, expires_at, ttl}``;``payload`` 由客户端本地渲染成二维码图片
        (**服务端不生成图片**:App/Web 各自用原生库画,避免给后端加重依赖)。

    使用示例:
        ``client.get("/api/v1/users/me/qr")``

    备注信息:
        短 TTL 是设计的一部分(见 ``users.qr_invite`` 的模块注释);页面应做倒计时,
        到期自动刷新。签名无效/过期的二维码在 ``POST /friends/qr/resolve`` 处被拒。
    """
    return Response(qr_invite.issue(request.user.id))
```

`chatapp/users/throttles.py` 加 `QrInviteThrottle(UserScopedThrottle)`(`scope = "qr_invite"`);
`chatapp/users/urls.py` 加 `path("me/qr", views.my_qr),`(放在 `path("me", ...)` 之后、
`me/photos` 之前都行,Django 按字面量前缀匹配,不冲突)。

- [ ] **Step 5: 跑用例确认绿 + 提交**

```bash
cd chatapp && python manage.py test users.test_qr_invite -v 2
git add chatapp/users/qr_invite.py chatapp/users/test_qr_invite.py \
        chatapp/users/views.py chatapp/users/urls.py chatapp/users/throttles.py \
        chatapp/config/settings.py
git commit -m "feat(users): 好友邀请二维码签发与 /users/me/qr"
```

---

## Task 8: 好友申请写入 / 解析 / 列表

**Files:**
- Create: `chatapp/discovery/friend_services.py`
- Create: `chatapp/discovery/friend_views.py`
- Create: `chatapp/discovery/friend_urls.py`
- Modify: `chatapp/config/api_urls.py`(`path("friends/", include("discovery.friend_urls"))`)
- Modify: `chatapp/config/error_codes.py`(`FRIEND_REQUEST_CONFLICT` / `QR_INVITE_INVALID` /
  `FRIEND_REQUEST_DAILY_LIMIT` / `FRIEND_REQUEST_COOLDOWN`)
- Modify: `chatapp/config/settings.py`(`FRIEND_REQUEST_DAILY_LIMIT` / `FRIEND_REQUEST_COOLDOWN_HOURS`)
- Test: `chatapp/discovery/test_friend_api.py`

**Interfaces:**
- Produces:
  - `discovery.friend_services.relation_of(me, other) -> str`:`none`/`pending_out`/`pending_in`/`matched`/`self`
  - `discovery.friend_services.create_request(*, me, target, message) -> FriendRequest`
  - 接口 2/3/4(§4.6 的 resolve / 创建 / 列表)
- Consumes: `users.qr_invite.parse`(Task 7)、`discovery.models.FriendRequest`(Task 6)。

**口径(必须照抄,不要另创):**
- 头像/昵称摘要直接复用现成口径:`chatapp/feed/serializers.py:49-64`(作者摘要)与
  `chatapp/discovery/views.py::_match_entry`(配对列表里的对方摘要)挑一份来用,不要新写一套取头像逻辑。
- 拉黑判定用 `moderation` 现有查询(与 `discovery/views.py::swipe` 里的一致)。

- [ ] **Step 1: 写失败用例**

```python
"""好友申请接口:解析邀请码、创建申请、列表、各种拒绝路径。"""

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APITestCase

from accounts.models import User
from discovery.models import FriendRequest, Match
from users import qr_invite


class FriendRequestApiTests(APITestCase):
    """端到端(除 IM 外全部真实)。"""

    def setUp(self):
        """申请人 a、被申请人 b,以及 b 的一张有效码。"""
        self.a = User.objects.create_user(phone="13900000501")
        self.b = User.objects.create_user(phone="13900000502")
        self.payload = qr_invite.issue(self.b.id)["payload"]
        self.client.force_authenticate(self.a)

    def test_resolve_returns_profile_and_relation(self):
        """resolve 返回摘要与 none。"""
        data = self.client.post("/api/v1/friends/qr/resolve",
                                {"payload": self.payload}, format="json").json()
        self.assertEqual(data["user_id"], self.b.id)
        self.assertEqual(data["relation"], "none")

    def test_invalid_payload_rejected(self):
        """坏码 → 400 + 40007。"""
        resp = self.client.post("/api/v1/friends/qr/resolve",
                                {"payload": "chatapp://add/u/1?e=1&k=dead"}, format="json")
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(resp.json()["code"], 40007)

    def test_create_request_pending(self):
        """创建申请:201 + pending,收件箱能看到。"""
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload, "message": "你好"}, format="json")
        self.assertEqual(resp.status_code, 201)
        self.assertEqual(resp.json()["status"], "pending")
        self.client.force_authenticate(self.b)
        inbox = self.client.get("/api/v1/friends/requests", {"direction": "in"}).json()
        self.assertEqual(inbox["results"][0]["from_user"]["user_id"], self.a.id)

    def test_duplicate_pending_conflict(self):
        """重复申请 → 409 + 40903。"""
        body = {"payload": self.payload}
        self.client.post("/api/v1/friends/requests", body, format="json")
        resp = self.client.post("/api/v1/friends/requests", body, format="json")
        self.assertEqual(resp.status_code, 409)
        self.assertEqual(resp.json()["code"], 40903)

    def test_cannot_request_self(self):
        """扫自己的码 → 422 + 42201。"""
        mine = qr_invite.issue(self.a.id)["payload"]
        resp = self.client.post("/api/v1/friends/requests", {"payload": mine}, format="json")
        self.assertEqual(resp.status_code, 422)
        self.assertEqual(resp.json()["code"], 42201)

    @override_settings(FRIEND_REQUEST_DAILY_LIMIT=1)
    def test_daily_limit(self):
        """当日额度用尽 → 429 + 42905。"""
        third = User.objects.create_user(phone="13900000503")
        self.client.post("/api/v1/friends/requests",
                         {"payload": qr_invite.issue(third.id)["payload"]}, format="json")
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload}, format="json")
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], 42905)

    def test_cooldown_after_reject(self):
        """被拒 24 小时内再申请 → 429 + 42906。"""
        created = self.client.post("/api/v1/friends/requests",
                                   {"payload": self.payload}, format="json").json()
        self.client.force_authenticate(self.b)
        self.client.post(f"/api/v1/friends/requests/{created['id']}/reject")
        self.client.force_authenticate(self.a)
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload}, format="json")
        self.assertEqual(resp.status_code, 429)
        self.assertEqual(resp.json()["code"], 42906)

    def test_already_matched_conflict(self):
        """已配对 → 409 + 40903。"""
        Match.objects.create(**Match.pair_kwargs(self.a, self.b))
        resp = self.client.post("/api/v1/friends/requests",
                                {"payload": self.payload}, format="json")
        self.assertEqual(resp.status_code, 409)
```

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test discovery.test_friend_api -v 2
```
Expected: FAIL(404)。

- [ ] **Step 3: 实现服务层**

```python
"""好友申请的业务规则:关系判定、额度、冷却、建申请。

视图只负责解析请求与拼响应,判定集中在这里,便于单独测。
"""

import datetime

from django.conf import settings
from django.db.models import Q
from django.utils import timezone

from moderation.models import Block
from users.models import Profile

from .models import FriendRequest, FriendRequestStatus, Match


def relation_of(me, other) -> str:
    """两人现在是什么关系。

    参数说明:
        me: 当前用户。
        other: 对方。

    返回参数:
        ``self`` / ``matched`` / ``pending_out``(我申请过) / ``pending_in``(他申请过我) / ``none``。

    使用示例:
        ``relation_of(request.user, target)``(见 ``discovery/friend_views.py`` 的
        ``qr_resolve``)

    备注信息:
        ``matched`` 只看**有效**配对(``unmatched_at IS NULL``);解除过配对的两人
        重新扫码要走申请流程,所以这里回 ``none``。
    """
    if me.id == other.id:
        return "self"
    if Match.objects.filter(Q(unmatched_at__isnull=True),
                            **Match.pair_kwargs(me, other)).exists():
        return "matched"
    pending = FriendRequest.objects.filter(status=FriendRequestStatus.PENDING)
    if pending.filter(from_user=me, to_user=other).exists():
        return "pending_out"
    if pending.filter(from_user=other, to_user=me).exists():
        return "pending_in"
    return "none"


def blocked_either_way(me, other) -> bool:
    """两人之间是否有任一方拉黑。

    参数说明:
        me: 当前用户。
        other: 对方。

    返回参数:
        ``True`` 表示存在拉黑关系。

    使用示例:
        ``if blocked_either_way(me, target): raise FriendConflict()``

    备注信息:
        与 ``discovery/views.py::swipe`` 的口径一致:双向都查,任一方向命中即视为不可加。
    """
    return Block.objects.filter(
        Q(owner=me, target=other) | Q(owner=other, target=me)).exists()


def _today_start():
    """今天 0 点(用于日额度的窗口起点)。

    参数说明:
        无。

    返回参数:
        带时区的当日零点。

    使用示例:
        ``FriendRequest.objects.filter(created_at__gte=_today_start())``
    """
    now = timezone.localtime()
    return now.replace(hour=0, minute=0, second=0, microsecond=0)


def daily_quota_left(me) -> int:
    """今天我还能发几条申请。

    参数说明:
        me: 当前用户。

    返回参数:
        剩余条数(可能为 0)。

    使用示例:
        ``if daily_quota_left(request.user) <= 0: raise FriendQuota()``

    备注信息:
        按 ``created_at`` 当日起算,不做「滚动 24 小时」——额度语义是「每天能加多少人」,
        与滑卡的 ``swipe_like:{yyyymmdd}`` 同口径。
    """
    limit = int(getattr(settings, "FRIEND_REQUEST_DAILY_LIMIT", 20))
    used = FriendRequest.objects.filter(from_user=me, created_at__gte=_today_start()).count()
    return max(0, limit - used)


def recent_rejection(me, target) -> bool:
    """对方是否在冷却期内拒绝过我。

    参数说明:
        me: 申请人。
        target: 被申请人。

    返回参数:
        ``True`` 表示还在冷却期。

    使用示例:
        ``if recent_rejection(me, target): raise FriendCooldown()``

    备注信息:
        冷却窗口取 ``settings.FRIEND_REQUEST_COOLDOWN_HOURS``(默认 24 小时);
        只拦「同一对」,不影响加别人。
    """
    hours = int(getattr(settings, "FRIEND_REQUEST_COOLDOWN_HOURS", 24))
    since = timezone.now() - datetime.timedelta(hours=hours)
    return FriendRequest.objects.filter(
        from_user=me, to_user=target,
        status=FriendRequestStatus.REJECTED, handled_at__gte=since).exists()
```

- [ ] **Step 4: 实现三个视图 + 路由**

```python
@extend_schema(request=inline_serializer("QrPayload", fields={
    "payload": serializers.CharField()}), responses={200: FriendCardSerializer})
@api_view(["POST"])
@throttle_classes([FriendRequestReadThrottle])
def qr_resolve(request):
    """解析邀请码,返回对方摘要与当前关系(POST /api/v1/friends/qr/resolve)。

    参数说明:
        request: DRF 请求对象,body 带 ``payload``。

    返回参数:
        ``{user_id, nickname, avatar_url, relation}``。

    使用示例:
        ``client.post("/api/v1/friends/qr/resolve", {"payload": p})``

    备注信息:
        坏码统一 ``400 + 40007``(不区分过期 / 签名错 / 格式错,避免信息泄漏)。
        对方账号已注销 → ``404``。
    """
    target_id = qr_invite.parse(request.data.get("payload", ""))
    if target_id is None:
        raise InvalidQrInvite("二维码已失效,请让对方刷新后再扫")
    target = User.objects.filter(id=target_id, is_active=True).first()
    if target is None:
        raise NotFound("这个用户已不存在")
    return Response({**friend_services.card(target, request),
                     "relation": friend_services.relation_of(request.user, target)})
```

创建申请(`POST /friends/requests`):顺序固定 **坏码 → 自己 → 拉黑 → 已配对 → 重复待处理 →
冷却 → 日额度 → 写库**,每一层对应一个业务码。`message` 过违禁词(命中回 `422 + 42201`)。

列表(`GET /friends/requests`):`direction=in|out`(缺省 `in`)、`status=pending|all`(缺省 `pending`),
返回 `{results: [{id, status, message, created_at, user: {...}}]}`。

- [ ] **Step 5: 跑用例确认绿 + 提交**

```bash
cd chatapp && python manage.py test discovery.test_friend_api -v 2
git add chatapp/discovery/friend_services.py chatapp/discovery/friend_views.py \
        chatapp/discovery/friend_urls.py chatapp/discovery/test_friend_api.py \
        chatapp/config/api_urls.py chatapp/config/error_codes.py chatapp/config/settings.py
git commit -m "feat(discovery): 好友申请解析/创建/列表接口"
```

---

## Task 9: 同意 / 拒绝 / 撤回(建配对 + 灰条 + 通知)

**Files:**
- Modify: `chatapp/discovery/friend_services.py`(加 `accept_request` / `reject_request` / `cancel_request`)
- Modify: `chatapp/discovery/friend_views.py`
- Test: `chatapp/discovery/test_friend_api.py`(追加)

**Interfaces:**
- Produces: `discovery.friend_services.accept_request(*, request_id, me) -> Match`
- Consumes: `discovery.services.notify_match`(现有)、`notifications.services.notify_on_commit`(现有)。

**口径(照抄现场,不要另创):**
- 建配对:`Match.objects.get_or_create(**Match.pair_kwargs(a, b))`,与 `discovery/views.py::swipe` 同一写法。
- 通知与 IM:`notify_match(match)` 的调用方式与 `swipe` 里**逐字一致**(包括是否在 `on_commit` 里);
  灰条必须由它发,**不要**在 accept 里自己再发一条。
- IM 一律 mock:测试里 `patch("im.tasks.send_match_notice_one.delay")`。

- [ ] **Step 1: 写失败用例**

```python
class FriendAcceptTests(APITestCase):
    """同意 → 建配对 + 灰条;拒绝/撤回只改状态。"""

    def setUp(self):
        """a 申请 b;并 mock IM。"""
        self.a = User.objects.create_user(phone="13900000601")
        self.b = User.objects.create_user(phone="13900000602")
        self.request = FriendRequest.objects.create(from_user=self.a, to_user=self.b)

    def test_accept_creates_match_and_notice(self):
        """同意后:配对建立 + 双向灰条任务入队 + 双方各一条站内通知。"""
        from unittest.mock import patch
        self.client.force_authenticate(self.b)
        with patch("im.tasks.send_match_notice_one.delay") as notice:
            resp = self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept")
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(Match.objects.filter(**Match.pair_kwargs(self.a, self.b)).exists())
        self.assertEqual(notice.call_count, 2)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, FriendRequestStatus.ACCEPTED)

    def test_accept_revives_unmatched_pair(self):
        """解除过的配对:复活同一行,不新建(唯一约束不允许两行)。"""
        match = Match.objects.create(**Match.pair_kwargs(self.a, self.b))
        match.unmatched_at = timezone.now()
        match.save(update_fields=["unmatched_at"])
        self.client.force_authenticate(self.b)
        with self_client_patch():
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept")
        self.assertEqual(Match.objects.filter(
            **Match.pair_kwargs(self.a, self.b)).count(), 1)
        self.assertIsNone(Match.objects.get(pk=match.pk).unmatched_at)

    def test_accept_also_settles_reverse_pending(self):
        """两人互相申请:同意一条,反向那条自动置 accepted。"""
        reverse = FriendRequest.objects.create(from_user=self.b, to_user=self.a)
        self.client.force_authenticate(self.b)
        with self_client_patch():
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept")
        reverse.refresh_from_db()
        self.assertEqual(reverse.status, FriendRequestStatus.ACCEPTED)

    def test_only_receiver_can_accept(self):
        """非接收者(含申请人自己)→ 404,不泄漏存在性。"""
        self.client.force_authenticate(self.a)
        self.assertEqual(
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/accept").status_code,
            404)

    def test_reject_and_cancel(self):
        """拒绝后状态 correct;申请人可撤回自己的申请。"""
        self.client.force_authenticate(self.b)
        self.assertEqual(
            self.client.post(f"/api/v1/friends/requests/{self.request.id}/reject").status_code,
            204)
        self.request.refresh_from_db()
        self.assertEqual(self.request.status, FriendRequestStatus.REJECTED)

        again = FriendRequest.objects.create(from_user=self.a, to_user=self.b)
        self.client.force_authenticate(self.a)
        self.assertEqual(
            self.client.post(f"/api/v1/friends/requests/{again.id}/cancel").status_code, 204)
```

> `self_client_patch()` 是本测试文件里的一个 `contextmanager` 小助手,内部就是
> `unittest.mock.patch("im.tasks.send_match_notice_one.delay")`;写进文件顶部即可。

- [ ] **Step 2: 跑一遍确认红**

```bash
cd chatapp && python manage.py test discovery.test_friend_api.FriendAcceptTests -v 2
```
Expected: FAIL(404)。

- [ ] **Step 3: 实现服务层**

```python
def accept_request(*, request_id: int, me):
    """同意一条待处理申请,返回配对行。

    参数说明:
        request_id: 申请主键。
        me: 当前用户(必须是 ``to_user``)。

    返回参数:
        建立(或复活)的 ``Match``。

    使用示例:
        ``match = accept_request(request_id=pk, me=request.user)``(见
        ``discovery/friend_views.py`` 的 ``friend_request_accept``)

    备注信息:
        三件事必须一起做:① 锁行 + 置 ``accepted``;② 反向 pending 一并置 ``accepted``
        (两人互相申请的场景,否则申请人会看到一条永远处理不掉的申请);
        ③ 建/复活 ``Match`` 并交给 ``notify_match`` 发灰条与站内通知。
        ``Match`` 行已存在但 ``unmatched_at`` 非空时**复活它**,不新建 —— ``uniq_match_pair``
        不允许第二行。
    """
    with transaction.atomic():
        pending = (FriendRequest.objects.select_for_update()
                   .filter(id=request_id, to_user=me,
                           status=FriendRequestStatus.PENDING).first())
        if pending is None:
            raise NotFound("这条申请不存在或已处理")
        if blocked_either_way(pending.from_user, pending.to_user):
            raise FriendConflict("你们之间现在不能添加好友")
        match, created = Match.objects.get_or_create(
            **Match.pair_kwargs(pending.from_user, pending.to_user))
        if not created and match.unmatched_at is not None:
            match.unmatched_at = None
            match.unmatched_by = None
            match.save(update_fields=["unmatched_at", "unmatched_by"])
        pending.mark(FriendRequestStatus.ACCEPTED)
        reverse = (FriendRequest.objects
                   .filter(from_user=pending.to_user, to_user=pending.from_user,
                           status=FriendRequestStatus.PENDING).first())
        if reverse is not None:
            reverse.mark(FriendRequestStatus.ACCEPTED)
        notify_on_commit(pending.to_user_id, NotificationKind.MATCH,
                         actor_id=pending.from_user_id, target_kind=NotificationTarget.USER,
                         target_id=pending.from_user_id,
                         text="你们已经成为好友,开始聊天吧",
                         dedupe_key=f"friend-accept:{pending.id}")
    transaction.on_commit(lambda: notify_match(match), robust=True)
    return match
```

`reject_request` / `cancel_request`:锁行 → 校验身份(`reject` 只允许 `to_user`、`cancel` 只允许
`from_user`)→ `mark(REJECTED/CANCELLED)`;不建 `Match`、不发灰条。

- [ ] **Step 4: 跑用例确认绿 + 提交**

```bash
cd chatapp && python manage.py test discovery.test_friend_api -v 2
git add chatapp/discovery/friend_services.py chatapp/discovery/friend_views.py \
        chatapp/discovery/test_friend_api.py
git commit -m "feat(discovery): 同意/拒绝/撤回好友申请并建立配对"
```

---

## Task 10: 契约与文档(B2 收口)

**Files:**
- Modify: `docs/api/errors.md`(`40007` / `40903` / `42905` / `42906`)
- Modify: `docs/api/users.md`(「我的二维码」一节)
- Modify: `docs/api/discovery.md`(好友申请 4 条接口)
- Regenerate: `docs/api/openapi.yml`、`web/src/api/schema.d.ts`
- Modify: `docs/ops/runbook.md`(上线步骤:昵称去重 + 布隆重建;B1 已加过就去重,这里补二维码相关)

- [ ] **Step 1: 写文档**(字段名与 `openapi.yml` 逐字一致;每节含请求参数表 / 响应参数表 /
  请求示例 / 响应示例 / 错误码表)

- [ ] **Step 2: 生成契约与派生物**

```bash
cd chatapp && python manage.py spectacular --file ../docs/api/openapi.yml --validate
cd .. && python scripts/gen_web_schema.py && python scripts/facts.py --write \
        && python scripts/docs_index.py --write
```

- [ ] **Step 3: 全量后端验证**

```bash
scripts/verify.sh backend
```
Expected: 全绿。

- [ ] **Step 4: 提交**

```bash
git add -A && git commit -m "docs(api): 好友申请与二维码邀请的接口文档与契约生成物"
```

---

## Task 11: App 依赖 + 昵称实时检测的数据层

**Files:**
- Modify: `app/pubspec.yaml`(`qr_flutter` / `mobile_scanner`)
- Modify: `app/lib/features/profile/profile_repository.dart`(加 `checkNickname`)
- Create: `app/lib/features/profile/nickname_availability.dart`
- Test: `app/test/features/profile/nickname_availability_test.dart`

**Interfaces:**
- Produces:
  - `ProfileRepository.checkNickname(String value) -> Future<NicknameAvailability>`
  - `class NicknameAvailability { final bool available; final String? reason; final bool degraded; }`
  - `class NicknameCheckController extends Notifier<NicknameCheckState>` + `nicknameCheckProvider`
    (状态:`idle` / `checking` / `available` / `taken` / `invalid` / `offline`)

- [ ] **Step 1: 写失败用例(防抖 + 过期响应丢弃)**

```dart
// app/test/features/profile/nickname_availability_test.dart
import 'package:flutter_test/flutter_test.dart';
import 'package:chatapp_app/features/profile/nickname_availability.dart';

void main() {
  test('400ms 内的连续输入只发一次请求', () async {
    final sent = <String>[];
    final controller = NicknameCheckController(
      check: (value) async {
        sent.add(value);
        return const NicknameAvailability(available: true);
      },
      debounce: const Duration(milliseconds: 400),
    );
    controller.onChanged('小');
    controller.onChanged('小明');
    controller.onChanged('小明啊');
    await Future<void>.delayed(const Duration(milliseconds: 600));
    expect(sent, ['小明啊']);
  });

  test('先发的请求晚回来时不覆盖最新结果', () async {
    // 第一次请求慢(available=true),第二次快(available=false)
    // 断言最终状态是「已被使用」而不是「可用」。
  });
}
```

- [ ] **Step 2: 跑一遍确认红**

```bash
FLUTTER_BIN=${FLUTTER_BIN:-$HOME/flutter/bin/flutter}
$FLUTTER_BIN test test/features/profile/nickname_availability_test.dart
```
Expected: FAIL(文件不存在)。

- [ ] **Step 3: 实现**

```dart
/// 昵称可用性:与后端 `GET /users/nickname/available` 一对一的状态对象。
class NicknameAvailability {
  const NicknameAvailability({
    required this.available,
    this.reason,
    this.degraded = false,
  });

  factory NicknameAvailability.fromJson(Map<String, dynamic> json) =>
      NicknameAvailability(
        available: json['available'] as bool,
        reason: json['reason'] as String?,
        degraded: json['degraded'] as bool? ?? false,
      );

  final bool available;

  /// `taken` / `blocked_word` / `too_short` / `too_long` / `invalid_char`。
  final String? reason;

  /// 走了数据库兜底:结果可信,但**不要**展示「可用」绿勾(降级期不做乐观暗示)。
  final bool degraded;
}

/// 昵称输入的实时检测控制器:400ms 防抖 + 丢弃过期响应。
class NicknameCheckController {
  NicknameCheckController({required this.check, this.debounce = const Duration(milliseconds: 400)});

  final Future<NicknameAvailability> Function(String value) check;
  final Duration debounce;

  Timer? _timer;
  int _generation = 0;
  NicknameCheckState _state = const NicknameCheckState.idle();

  NicknameCheckState get state => _state;

  /// 输入变化:重置计时器,只有停手 [debounce] 之后才真正发请求。
  void onChanged(String value) {
    _timer?.cancel();
    final trimmed = value.trim();
    if (trimmed.isEmpty) {
      _generation++;
      _state = const NicknameCheckState.idle();
      return;
    }
    _state = const NicknameCheckState.checking();
    _timer = Timer(debounce, () => _run(trimmed));
  }

  Future<void> _run(String value) async {
    final generation = ++_generation;
    try {
      final result = await check(value);
      // 过期响应直接丢:用户可能已经又改了几个字
      if (generation != _generation) return;
      _state = result.available
          ? NicknameCheckState.available(degraded: result.degraded)
          : NicknameCheckState.unavailable(reason: result.reason);
    } catch (_) {
      if (generation != _generation) return;
      _state = const NicknameCheckState.offline();
    }
  }

  void dispose() {
    _timer?.cancel();
  }
}
```

`ProfileRepository` 加:

```dart
  /// 问后端「这个昵称能不能用」。输入框预检用;提交时的硬拦截在 `update()`。
  ///
  /// 参数说明:
  /// - [value]:用户输入的昵称(服务端会 strip)。
  ///
  /// 返回参数:可用性对象;`degraded=true` 表示服务端走了数据库兜底。
  Future<NicknameAvailability> checkNickname(String value) async {
    final data = await _api.get('/users/nickname/available',
        queryParameters: {'nickname': value}) as Map<String, dynamic>;
    return NicknameAvailability.fromJson(data);
  }
```

- [ ] **Step 4: 跑用例确认绿 + 提交**

```bash
$FLUTTER_BIN analyze && $FLUTTER_BIN test test/features/profile/nickname_availability_test.dart
git add app/pubspec.yaml app/pubspec.lock app/lib/features/profile \
        app/test/features/profile/nickname_availability_test.dart
git commit -m "feat(app): 昵称可用性检测的数据层与防抖控制器"
```

---

## Task 12: 昵称字段接线(注册页 / 资料编辑页)

**Files:**
- Modify: `app/lib/features/onboarding/onboarding_page.dart`
- Modify: `app/lib/features/profile/profile_edit_page.dart`
- Modify: `app/lib/features/profile/widgets/profile_form_fields.dart`(`NicknameField` 支持提示行)
- Test: `app/test/features/onboarding/nickname_check_test.dart`

**Interfaces:**
- Consumes: `NicknameCheckController`(Task 11)。
- Produces: `NicknameField` 新增可选参数 `Widget? helper`(不改既有调用方的默认行为)。

- [ ] **Step 1: 写失败用例**

```dart
// 输入「小明」→ 服务端返回 taken → 出现提示「这个昵称已被使用」→ 保存按钮禁用
testWidgets('昵称被占用时提示并禁用保存', (tester) async {
  final adapter = ScriptedAdapter()
    ..on('GET', '/users/nickname/available', status: 200,
         body: {'nickname': '小明', 'available': false, 'reason': 'taken', 'degraded': false});
  await pumpApp(tester, adapter, prefs: {'auth.refresh': 'r'}, route: '/onboarding');
  await tester.enterText(find.byKey(const Key('nickname-field')), '小明');
  await tester.pump(const Duration(milliseconds: 500));
  expect(find.text('这个昵称已被使用'), findsOneWidget);
  expect(tester.widget<FilledButton>(find.byKey(const Key('onboarding-next'))).onPressed,
      isNull);
});
```

- [ ] **Step 2: 跑用例确认红**,然后实现:
  - `onboarding_page.dart` / `profile_edit_page.dart` 用 `ConsumerStatefulWidget` 或
    `ref.read(nicknameCheckProvider)` 拿控制器;`onChanged` 转发给 `controller.onChanged(value)`,
    并在 `setState` 前判断 `mounted`。
  - 提示文案(统一,不许各处自造):
    | 状态 | 文案 | 颜色 |
    |---|---|---|
    | available(非 degraded) | 「这个昵称还能用」 | `EmberColors.success`(token `color.success`) |
    | available 且 degraded | 不显示提示 | — |
    | unavailable `/ taken` | 「这个昵称已被使用」 | `color.danger` |
    | unavailable `/ blocked_word` | 「昵称包含违规内容」 | `color.danger` |
    | unavailable `/ too_long` | 「昵称最多 20 个字」 | `color.danger` |
    | offline | 「网络不给力,稍后会自动重试」 | `color.text.muted` |
  - 保存按钮:仅当 `idle` / `available` 时可用;`checking` 时显示进度指示但不禁用
    (避免打字时按钮闪烁)。
  - **禁止**裸 hex / 裸字号 / 裸间距:全部走 `EmberColors` / `EmberText` / `EmberSpace`(见 Ember 规范)。

- [ ] **Step 3: 跑 `flutter analyze` + 测试**,提交。

---

## Task 13: 我的二维码页

**Files:**
- Create: `app/lib/features/friends/qr_page.dart`
- Create: `app/lib/features/friends/friends_repository.dart`
- Modify: `app/lib/router.dart`(加 `/friends/qr`)
- Modify: `app/lib/features/profile/my_profile_page.dart`(入口按钮「我的二维码」)
- Test: `app/test/features/friends/qr_page_test.dart`

**Interfaces:**
- Produces: `FriendsRepository.myQr() -> Future<QrPayload>`(`payload` / `expiresAt` / `ttl`)、
  `FriendsRepository.resolveQr(payload)`、`createRequest(payload, message)`、`requests()`、
  `accept(id)` / `reject(id)` / `cancel(id)`。
- `QrPage`:进入即拉一次 `/users/me/qr`,`QrImageView(data: payload)` 渲染,底部倒计时
  (每秒 `Timer.periodic`,到 0 自动重新拉),右上角刷新按钮。

- [ ] **Step 1: 写失败用例**(进入页面 → 显示昵称与二维码 → 倒计时数字在减少)
- [ ] **Step 2: 实现 + `flutter analyze` + 测试**
- [ ] **Step 3: 提交**

**注意:** 二维码图片用 `QrImageView` 默认配色(黑白),**不要**为了好看改前景色为品牌色 ——
朱砂色在低亮度屏上对比度不足会扫不出来;这属于「可用性 > 视觉」的既有口径。

---

## Task 14: 扫码页 + 发送申请页

**Files:**
- Create: `app/lib/features/friends/scan_page.dart`
- Create: `app/lib/features/friends/friend_request_page.dart`
- Modify: `app/lib/router.dart`(`/friends/scan`、`/friends/request`)
- Modify: `app/android/app/src/main/AndroidManifest.xml`(CAMERA 权限)
- Test: `app/test/features/friends/friend_request_page_test.dart`

**Interfaces:**
- `ScanPage`:`MobileScanner(onDetect: ...)` → 命中 `chatapp://add/...` 即 `context.push('/friends/request?payload=...')`;
  扫到别的内容只提示「这不是柳岸的二维码」并继续扫。
- `FriendRequestPage`:进来先 `resolveQr(payload)` 展示对方卡片 + 附言输入(≤100 字) →
  发送 → 成功回列表并 toast。`relation` 非 `none` 时按钮文案随之变化
  (`matched`「你们已经是好友」/`pending_out`「已发送,等待对方同意」/`pending_in`「对方已申请你,去处理」)。
- 相机权限被拒 → 展示「去设置里允许相机权限」+ 重试,不白屏。

- [ ] **Step 1–3:** 同 Task 13 节奏(先红、再实现、再 analyze+test+commit)。

---

## Task 15: 好友申请收件箱

**Files:**
- Create: `app/lib/features/friends/requests_page.dart`
- Modify: `app/lib/router.dart`(`/friends/requests`)
- Modify: `app/lib/features/profile/my_profile_page.dart`(入口「好友申请」)
- Test: `app/test/features/friends/requests_page_test.dart`

- [ ] 列表两段(收到的 / 我发出的),收到的可「同意 / 拒绝」,发出的可「撤回」;
  同意成功后跳 `/chat/<peerId>`(与配对通知的跳转一致)。
- [ ] 空态文案:「还没有人申请加你,把你的二维码发给朋友吧」。
- [ ] 先红 → 实现 → `flutter analyze` → `flutter test` → 提交。

---

## Task 16: Web 昵称实时检测

**Files:**
- Modify: `web/package.json`(无新依赖:用 `fetch` 走既有 `http.ts`)
- Create: `web/src/features/profile/useNicknameCheck.ts`
- Modify: `web/src/features/onboarding/OnboardingPage.vue`、`web/src/features/profile/ProfileEditPage.vue`
- Modify: `web/src/api/users.ts`(加 `checkNickname`)
- Test: `web/tests/unit/nickname-check.spec.ts`(vitest + msw)

**Interfaces:**
- Produces: `useNicknameCheck()` 返回 `{state, message, onInput}`;状态口径与 App 完全一致
  (`idle`/`checking`/`available`/`taken`/`invalid`/`offline`)。

- [ ] **Step 1: 写失败用例**(msw 拦 `/users/nickname/available`,断言 400ms 内只发一次 + 提示文案)
- [ ] **Step 2: 实现**:`400ms` 防抖 + `AbortController` 取消在途请求(等价于 App 的 generation 计数)
- [ ] **Step 3: 跑到绿**

```bash
scripts/verify.sh web
```
Expected: `vue-tsc` 零错误、`eslint --max-warnings 0`、vitest 全绿、`npm run build` 成功。

---

## Task 17: Web 二维码展示 + 好友申请收件箱

**Files:**
- Modify: `web/package.json`(`qrcode` + `@types/qrcode`)
- Create: `web/src/features/friends/MyQrCard.vue`、`web/src/features/friends/FriendRequestsPage.vue`
- Modify: `web/src/api/discovery.ts`(加 friend 系列)、`web/src/router`(加两条路由)、侧栏入口
- Test: `web/tests/unit/friend-requests.spec.ts`

- [ ] `MyQrCard`:调 `/users/me/qr` → `QRCode.toDataURL(payload)` 渲染 `<img>` + 倒计时 + 刷新按钮
  (把 payload 也以等宽字体显示,方便 PC 用户复制发给对方)。
- [ ] `FriendRequestsPage`:收到的 / 发出的两段,同意/拒绝/撤回,同意后跳到 `/chat/<id>`。
- [ ] **不做**摄像头扫码(设计决策 4);页面上放一行说明:「扫码请在 App 里操作」。
- [ ] 先红 → 实现 → `scripts/verify.sh web` 全绿 → 提交。

---

## 收口清单(B1 / B2 / A1 / W1 各自 PR 前自查)

- [ ] `scripts/verify.sh <栈>` 末尾输出贴进 PR 正文
- [ ] PR 正文按 `.github/pull_request_template.md` 四问写,**「关闭的 issue」写 `Closes #N`**
- [ ] 「留给人验」写清:App 需模拟器手测(二维码视觉 / 真机扫码 / 申请→同意→聊天);
      Web 需人工过一遍;生产需跑 `nickname_bloom_rebuild`
- [ ] 「遗留」写清:Web 不扫码、Bloom 容量扩容、二维码截图 600s 窗口、`mobile_scanner`
      的最低 Android 版本要求
- [ ] App 单:PR 开成 **draft**,不声称 ready
