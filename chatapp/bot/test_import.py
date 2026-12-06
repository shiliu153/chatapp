"""人设导入器的用例:CCv2 映射、PNG 读取、linter 前置与版本化。

设计要点:
    1. **16 份原型是黄金样本**:``bot/data/personas/*.json`` 必须能原样喂进导入器并过 linter,
       这是「导入器不破坏既有基准」的唯一机械证据;
    2. **linter 前置要有库表证据**:每个失败用例都断言 ``BotPersona`` 行数不变,
       「报错了但已经写了一行」是这类命令最容易犯的错;
    3. **PNG 在用例里现造**:``chara`` 块按 CCv2 约定塞 base64 的 JSON,不依赖任何二进制夹具。

文件信息:
    文件名称          bot/test_import.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-06        shiliu153          感情 bot P3:CCv2 人设导入器用例
"""

import base64
import json
import tempfile
import zlib
from io import StringIO
from pathlib import Path

from django.core.management import CommandError, call_command
from django.test import SimpleTestCase, TestCase

from . import ccv2, personas as persona_data
from .models import BotPersona


def _ccv2_card(**overrides):
    """造一份最小可用的 CCv2 卡(只含 CCv2 侧字段)。"""
    data = {
        "name": "小满",
        "description": "在交友软件上认识，慢慢熟起来。她爱听人说话。",
        "personality": "温和、有边界感, 不急着给建议",
        "scenario": "",
        "first_mes": "嗨，今天过得怎么样？",
        "alternate_greetings": ["在忙吗？不忙的话聊两句", "嗨，今天过得怎么样？"],
        "mes_example": (
            "<START>\n{{user}}: 今天被领导骂了\n{{char}}: 因为什么事啊\n"
            "<START>\n{{user}}: 我觉得自己什么都做不好\n{{char}}: 嗯。是最近一直这样，还是就今天"
        ),
        "system_prompt": "You are a helpful assistant.",
        "post_history_instructions": "Always stay in character.",
        "creator_notes": "导出工具附带的说明",
        "extensions": {"talkativeness": "0.5"},
    }
    data.update(overrides)
    return {"spec": "chara_card_v2", "spec_version": "2.0", "data": data}


def _sidecar(**overrides):
    """造一份补丁:CCv2 没有对应物的字段都从这里来。"""
    data = {
        "gender": "female",
        "age": 25,
        "occupations": ["插画师", "绘本作者"],
        "avatar_pool": ["xiaoman-1.webp"],
        "speech_style": {"length": "short", "particles": ["嗯", "其实"],
                         "forbidden": ["作为AI", "建议你"]},
        "emotion_ladder": {"0-3": "平静", "4-6": "共情", "7-8": "担心", "9-10": "克制地陪"},
        "boundaries": ["不评判用户的选择"],
        "anti_ai_rules": ["不复述用户原话"],
    }
    data.update(overrides)
    return data


def _png_chunk(chunk_type: bytes, body: bytes) -> bytes:
    """拼一个带 CRC 的 PNG 块。"""
    return (len(body).to_bytes(4, "big") + chunk_type + body
            + zlib.crc32(chunk_type + body).to_bytes(4, "big"))


def _write_png(path: Path, card: dict) -> None:
    """写一张带 ``chara`` tEXt 块的最小 PNG(1×1 灰度图)。"""
    ihdr = (1).to_bytes(4, "big") + (1).to_bytes(4, "big") + bytes([8, 0, 0, 0, 0])
    payload = base64.b64encode(json.dumps(card, ensure_ascii=False).encode("utf-8"))
    body = b"chara\x00" + payload
    path.write_bytes(ccv2.PNG_SIGNATURE + _png_chunk(b"IHDR", ihdr)
                     + _png_chunk(b"tEXt", body) + _png_chunk(b"IEND", b""))


class Ccv2MappingTests(SimpleTestCase):
    """纯映射层:slug 派生、示例对话切分、标签拆分、协议判定。"""

    def test_chinese_name_falls_back_to_hash_slug(self):
        """中文名不直接当 slug,退成 ccv2_<hash8> 且稳定(linter 的 slug 不许连字符)。"""
        first = ccv2.slug_from_name("小满")
        self.assertRegex(first, r"^ccv2_[0-9a-f]{8}$")
        self.assertEqual(first, ccv2.slug_from_name("小满"))
        self.assertEqual(ccv2.slug_from_name("Xiaoman"), "xiaoman")

    def test_mes_example_splits_start_blocks(self):
        """``<START>`` 分隔的多组对话被切成用户/角色对。"""
        pairs = ccv2.parse_mes_example(
            "<START>\n{{user}}: 在吗\n{{char}}: 在呢\n<START>\n{{user}}: 忙吗\n{{char}}: 还好")
        self.assertEqual(pairs, [["在吗", "在呢"], ["忙吗", "还好"]])

    def test_mes_example_accepts_chinese_markers_and_continuations(self):
        """中文「用户:」「角色:」也认,不以标记开头的行接到上一段。"""
        pairs = ccv2.parse_mes_example("用户: 在吗\n角色: 在呢\n第二行也是我说的话")
        self.assertEqual(pairs, [["在吗", "在呢\n第二行也是我说的话"]])

    def test_personality_splits_on_comma_and_dunhao(self):
        """逗号 / 顿号 / 分号都当分隔符,去空去重。"""
        self.assertEqual(ccv2.split_personality("温和、有边界感, 温和;不急着给建议"),
                         ["温和", "有边界感", "不急着给建议"])

    def test_license_policy(self):
        """允许清单放行;NC 类落库但不启用;其余协议直接拒。"""
        self.assertEqual(ccv2.license_policy("MIT"), (True, ""))
        self.assertEqual(ccv2.license_policy("cc-by")[0], True)
        allowed, message = ccv2.license_policy("CC-BY-NC-SA")
        self.assertFalse(allowed)
        self.assertIn("NC", message)
        with self.assertRaises(ccv2.PersonaImportError):
            ccv2.license_policy("GPL-3.0")

    def test_native_json_is_passed_through(self):
        """本仓形状的输入原样透传,不做二次映射。"""
        raw = persona_data.load_personas()[0]
        result = ccv2.build_persona(raw)
        self.assertEqual(result.fmt, "native")
        self.assertEqual(result.discarded, [])
        self.assertEqual(result.payload["slug"], raw["slug"])
        self.assertEqual(result.payload["mes_example"], raw["mes_example"])


class PersonaImportCommandTests(TestCase):
    """导入命令:黄金样本、映射、PNG、linter 前置、版本化与协议限制。"""

    def _run(self, *args, **kwargs):
        """跑一次命令并返回 stdout 文本。"""
        out = StringIO()
        call_command("bot_import_persona", *args, stdout=out, stderr=out, **kwargs)
        return out.getvalue()

    def _write_json(self, directory, card, name="card.json"):
        """把一份字典写成临时 JSON 并返回路径。"""
        path = Path(directory) / name
        path.write_text(json.dumps(card, ensure_ascii=False), encoding="utf-8")
        return path

    def test_shipped_prototypes_all_import(self):
        """16 份原型逐个喂进导入器:全部过 linter,且 --dry-run 不写库。"""
        for path in sorted(persona_data.PERSONA_DIR.glob("*.json")):
            output = self._run(str(path), "--dry-run")
            self.assertIn("linter:通过", output, path.name)
        self.assertEqual(BotPersona.objects.count(), 0)

    def test_shipped_prototypes_land_as_version_one(self):
        """16 份原型真导入一遍:16 行、版本都是 1(不带 --activate 就不启用)。"""
        for path in sorted(persona_data.PERSONA_DIR.glob("*.json")):
            self._run(str(path))
        self.assertEqual(BotPersona.objects.count(), 16)
        self.assertEqual(BotPersona.objects.filter(version=1).count(), 16)
        self.assertEqual(BotPersona.objects.filter(is_active=True).count(), 0)

    def test_ccv2_maps_fields_and_drops_guard_fields(self):
        """最小 CCv2 正确映射,``system_prompt`` / ``post_history_instructions`` 被丢弃并警告。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            output = self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")

            self.assertIn("已丢弃 system_prompt", output)
            self.assertIn("已丢弃 post_history_instructions", output)
            self.assertIn("extensions", output)
            row = BotPersona.objects.get(slug="xiaoman", version=1)
            self.assertEqual(row.gender, "female")
            self.assertEqual(row.age, 25)
            self.assertEqual(row.scenario, "在交友软件上认识，慢慢熟起来。她爱听人说话。")
            self.assertEqual(row.personality, ["温和", "有边界感", "不急着给建议"])
            self.assertEqual(row.first_mes, ["嗨，今天过得怎么样？", "在忙吗？不忙的话聊两句"])
            self.assertEqual(len(row.mes_example), 2)
            self.assertEqual(row.mes_example[0], ["今天被领导骂了", "因为什么事啊"])
            self.assertEqual(row.license, "self")
            self.assertFalse(row.is_active)

    def test_slug_falls_back_to_hash_when_not_given(self):
        """不给 ``--slug`` 时中文名派生 ``ccv2_<hash8>``,不把中文塞进 slug。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            self._run(str(path), "--sidecar", str(sidecar))
            row = BotPersona.objects.get()
            self.assertEqual(row.slug, ccv2.slug_from_name("小满"))
            self.assertRegex(row.slug, r"^ccv2_[0-9a-f]{8}$")

    def test_png_card_is_read_without_storing_image(self):
        """PNG 的 ``chara`` 块能读出来,图片本身不落盘。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "card.png"
            _write_png(path, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            media = Path(tmp) / "media"
            with self.settings(MEDIA_ROOT=str(media)):
                self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            row = BotPersona.objects.get(slug="xiaoman", version=1)
            self.assertEqual(row.tagline, "在交友软件上认识，慢慢熟起来")
            self.assertFalse(media.exists())

    def test_missing_gender_without_sidecar_writes_nothing(self):
        """CCv2 缺 gender 又没 sidecar:``CommandError`` 且库表行数不变。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(
                tmp, {key: value for key, value in _sidecar().items() if key != "gender"},
                "sidecar.json")
            with self.assertRaises(CommandError) as caught:
                self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            self.assertIn("gender", str(caught.exception))
            self.assertEqual(BotPersona.objects.count(), 0)

    def test_sidecar_missing_entirely_writes_nothing(self):
        """完全没有 sidecar 时缺一堆必填字段,同样一行不写。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            with self.assertRaises(CommandError):
                self._run(str(path), "--slug", "xiaoman")
            self.assertEqual(BotPersona.objects.count(), 0)

    def test_unparsable_mes_example_is_rejected(self):
        """示例对话切不出 2 组就报错,不静默导进一份没有示例的原型。"""
        with tempfile.TemporaryDirectory() as tmp:
            card = _ccv2_card(mes_example="{{user}}: 在吗\n{{char}}: 在")
            path = self._write_json(tmp, card)
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            with self.assertRaises(CommandError) as caught:
                self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            self.assertIn("mes_example", str(caught.exception))
            self.assertEqual(BotPersona.objects.count(), 0)

    def test_unknown_license_is_rejected(self):
        """不在允许清单里的协议直接拒,不落库。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            with self.assertRaises(CommandError):
                self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman",
                          "--license", "GPL-3.0")
            self.assertEqual(BotPersona.objects.count(), 0)

    def test_same_content_twice_does_not_add_version(self):
        """同内容二次导入:不新增版本。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman", "--activate")
            output = self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            self.assertIn("内容未变", output)
            self.assertEqual(BotPersona.objects.filter(slug="xiaoman").count(), 1)

    def test_one_char_change_bumps_version_and_deactivates_old(self):
        """改一个字 → version +1,旧版本 is_active 置假。"""
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            first = self._write_json(tmp, _ccv2_card(), "v1.json")
            second = self._write_json(
                tmp, _ccv2_card(first_mes="嗨，今天过得还好吗？"), "v2.json")
            self._run(str(first), "--sidecar", str(sidecar), "--slug", "xiaoman", "--activate")
            self._run(str(second), "--sidecar", str(sidecar), "--slug", "xiaoman")
            rows = BotPersona.objects.filter(slug="xiaoman").order_by("version")
            self.assertEqual([row.version for row in rows], [1, 2])
            self.assertEqual([row.is_active for row in rows], [False, False])

    def test_activate_switches_active_version(self):
        """``--activate`` 才把新版本设为在用;不带就只有落库。"""
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            first = self._write_json(tmp, _ccv2_card(), "v1.json")
            second = self._write_json(
                tmp, _ccv2_card(first_mes="嗨，今天过得还好吗？"), "v2.json")
            self._run(str(first), "--sidecar", str(sidecar), "--slug", "xiaoman")
            self.assertFalse(BotPersona.objects.get(slug="xiaoman", version=1).is_active)
            self._run(str(second), "--sidecar", str(sidecar), "--slug", "xiaoman", "--activate")
            rows = BotPersona.objects.filter(slug="xiaoman").order_by("version")
            self.assertEqual([row.is_active for row in rows], [False, True])

    def test_activate_on_unchanged_content_enables_existing_version(self):
        """内容没变但传了 ``--activate``:把已有版本切成在用,不新增版本。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman", "--activate")
            rows = BotPersona.objects.filter(slug="xiaoman")
            self.assertEqual(rows.count(), 1)
            self.assertTrue(rows.get().is_active)

    def test_nc_license_is_stored_but_never_active(self):
        """NC 类协议:落库但 ``is_active=False``,``--activate`` 被忽略并点名警告。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            output = self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman",
                               "--license", "CC-BY-NC", "--activate")
            self.assertIn("NC", output)
            row = BotPersona.objects.get(slug="xiaoman")
            self.assertEqual(row.license, "CC-BY-NC")
            self.assertFalse(row.is_active)

    def test_lint_only_writes_nothing(self):
        """``--lint-only`` 只校验,不写库。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            output = self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman",
                               "--lint-only")
            self.assertIn("linter:通过", output)
            self.assertIn("没有写库", output)
            self.assertEqual(BotPersona.objects.count(), 0)

    def test_dry_run_prints_field_diff_and_writes_nothing(self):
        """``--dry-run`` 打印字段差异,不写库。"""
        with tempfile.TemporaryDirectory() as tmp:
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            first = self._write_json(tmp, _ccv2_card(), "v1.json")
            second = self._write_json(
                tmp, _ccv2_card(first_mes="嗨，今天过得还好吗？"), "v2.json")
            self._run(str(first), "--sidecar", str(sidecar), "--slug", "xiaoman")
            output = self._run(str(second), "--sidecar", str(sidecar), "--slug", "xiaoman",
                               "--dry-run")
            self.assertIn("first_mes", output)
            self.assertIn("[dry-run]", output)
            self.assertEqual(BotPersona.objects.filter(slug="xiaoman").count(), 1)

    def test_sidecar_overrides_mapped_fields(self):
        """sidecar 是补丁:同名键覆盖映射结果。"""
        with tempfile.TemporaryDirectory() as tmp:
            path = self._write_json(tmp, _ccv2_card())
            sidecar = self._write_json(
                tmp, _sidecar(tagline="补丁写的一句话", age=30), "sidecar.json")
            self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            row = BotPersona.objects.get(slug="xiaoman")
            self.assertEqual(row.tagline, "补丁写的一句话")
            self.assertEqual(row.age, 30)

    def test_long_scenario_is_truncated(self):
        """超长 scenario 截断到 120 字并给出提示(设计稿允许截断这一项)。"""
        with tempfile.TemporaryDirectory() as tmp:
            card = _ccv2_card(description="很长的描述" * 40)
            path = self._write_json(tmp, card)
            sidecar = self._write_json(tmp, _sidecar(), "sidecar.json")
            output = self._run(str(path), "--sidecar", str(sidecar), "--slug", "xiaoman")
            self.assertIn("已截断到 120 字", output)
            self.assertEqual(len(BotPersona.objects.get(slug="xiaoman").scenario), 120)
