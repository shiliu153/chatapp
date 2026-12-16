"""把旧位置(``MEDIA_ROOT/tmp/voice``)的语音暂存遗留搬进私有存储根(S5 迁移命令)。

2026-12-11 起异步转码的暂存区改落 ``settings.MEDIA_PRIVATE_ROOT``(审查 S5:``MEDIA_ROOT``
整棵树会被 nginx 按静态文件直出,暂存放那里等于「知道路径就能读到未发表语音」)。升级瞬间
旧位置可能还有没跑完的 ``pending`` 文件,本命令把它们原地搬到私有存储的同一相对路径下:

    1. 相对路径不变(``tmp/voice/<uuid>.<ext>``),所以库里的 ``file`` 列不用改、任务不用重投;
    2. **mtime 一起搬**:``voice_transcode_cleanup`` 按 mtime 判「是否超过 24 小时」,
       搬家顺手刷新时间会让早已该清的残骸又躺满一个周期;
    3. 默认真的搬,``--dry-run`` 只统计;搬完旧目录空了会被删掉(非空则保留并打印)。

幂等:重复执行第二次打印 0 个;私有存储已有同名文件时**跳过并保留旧文件**,不覆盖 ——
这种情况下两边内容不一定相同,交给人工看一眼(正常情况下不该发生:文件名带 uuid)。

关联文档:
    - 设计契约:docs/superpowers/archive/specs/2026-12-11-s5-s6-voice-pipeline-design.md §2
    - 运维命令:docs/standards/dev-commands.md §2

文件信息:
    文件名称          im/management/commands/voice_staging_migrate.py
    项目名称          chat_app / chatapp
    公司名称          个人项目（shiliu153）
    版本信息          查看 app/pubspec.yaml 内 version 字段 版本说明
    开发环境          Python 3.11 + Django 5.2 LTS
    适用平台          Linux x86_64 服务端
    仓库地址          https://github.com/shiliu153/chatapp
    修改记录
    2026-12-11        shiliu153          新建:语音暂存遗留从 MEDIA_ROOT 搬进私有存储根(审查 S5)
"""

import os
from pathlib import Path

from django.conf import settings
from django.core.files import File
from django.core.management.base import BaseCommand

from im import transcode_queue
from im.transcode_queue import TMP_PREFIX


class Command(BaseCommand):
    """把旧位置的语音暂存文件搬进私有存储根(默认搬,``--dry-run`` 只统计)。"""

    help = ("把 MEDIA_ROOT/tmp/voice 下的语音暂存遗留搬进 MEDIA_PRIVATE_ROOT"
            "(--dry-run 只统计不搬;搬完旧目录为空则删掉)")

    def add_arguments(self, parser):
        """注册命令行参数。

        参数说明:
            parser: argparse 解析器。

        返回参数:
            无返回值。

        使用示例:
            ``python manage.py voice_staging_migrate --dry-run``
            (见 ``im/tests.py`` 的 ``VoiceStagingMigrateTests``)

        备注信息:
            只加 ``--dry-run``:搬文件默认执行,因为这是升级后的一次性收尾动作;
            想先看规模就先带 ``--dry-run`` 跑一遍。
        """
        parser.add_argument("--dry-run", action="store_true",
                            help="只统计旧位置的遗留,不搬文件")

    def handle(self, *args, **options):
        """执行一次迁移并打印汇总。

        参数说明:
            *args: 位置参数(未使用)。
            **options: 命令行选项(``dry_run``)。

        返回参数:
            无返回值;搬走 / 跳过 / 失败的条数写到标准输出。

        使用示例:
            ``python manage.py voice_staging_migrate``(生产升级后跑一次)

        备注信息:
            旧位置不存在就是 0 个(命令幂等,可反复跑)。单文件失败只记 stderr、继续搬下一个:
            一个坏文件不该把整批遗留挡在旧位置。
        """
        dry_run = bool(options["dry_run"])
        legacy_root = Path(settings.MEDIA_ROOT) / TMP_PREFIX
        private_root = Path(transcode_queue.private_storage().path(TMP_PREFIX))
        mode = "dry-run" if dry_run else "apply"
        self.stdout.write(f"[voice_staging_migrate] mode={mode}")
        self.stdout.write(f"旧位置:{legacy_root}")
        self.stdout.write(f"私有位置:{private_root}")

        moved = skipped = failed = 0
        for path in sorted(legacy_root.glob("*")) if legacy_root.exists() else []:
            if not path.is_file():
                skipped += 1
                continue
            name = f"{TMP_PREFIX}/{path.name}"
            if (private_root / path.name).exists():
                skipped += 1
                self.stderr.write(f"跳过(私有位置已存在): {name}")
                continue
            moved += 1
            if dry_run:
                continue
            if not self._move(path, name):
                failed += 1
                moved -= 1

        self.stdout.write(f"搬走:{moved} 个;跳过:{skipped} 个;失败:{failed} 个")
        if dry_run:
            self.stdout.write("dry-run:未移动任何文件,确认无误后去掉 --dry-run 再跑")
            return
        self._remove_empty_legacy_root(legacy_root)

    def _move(self, source: Path, name: str) -> bool:
        """把一个遗留文件搬进私有存储(保留 mtime),成功后删掉旧文件。

        参数说明:
            source: 旧位置的文件绝对路径。
            name: 目标存储相对路径(``tmp/voice/<文件名>``)。

        返回参数:
            搬成功返回 ``True``;读写失败返回 ``False``(已写 stderr)。

        使用示例:
            ``if not self._move(path, name): failed += 1``(见本模块 ``handle``)

        备注信息:
            先写进私有存储再删旧文件(顺序反了会丢文件)。``os.utime`` 失败只提示不报错:
            时间戳没保住最多让清理命令多等一轮,文件本身已经安全落地。
        """
        try:
            stat = source.stat()
            with source.open("rb") as handle:
                saved = transcode_queue.private_storage().save(name, File(handle))
            if saved != name:
                self.stderr.write(f"存储层改了文件名: {name} -> {saved}")
            try:
                os.utime(transcode_queue.private_storage().path(saved),
                         ns=(stat.st_atime_ns, stat.st_mtime_ns))
            except (NotImplementedError, OSError):
                self.stderr.write(f"时间戳保留失败: {name}")
            source.unlink()
            return True
        except OSError:
            self.stderr.write(f"搬迁失败: {name}")
            return False

    def _remove_empty_legacy_root(self, legacy_root: Path) -> None:
        """旧目录空了就删掉(不空则保留,避免遮住没搬走的文件)。

        参数说明:
            legacy_root: 旧位置的目录(``MEDIA_ROOT/tmp/voice``)。

        返回参数:
            无返回值。

        使用示例:
            ``self._remove_empty_legacy_root(legacy_root)``(见本模块 ``handle``)

        备注信息:
            只删 ``tmp/voice`` 这一层,不往上删 ``tmp/`` 与 ``MEDIA_ROOT``:别的功能也可能在
            用 ``tmp/``,这边不替它们做主。
        """
        try:
            legacy_root.rmdir()
            self.stdout.write(f"旧目录已空,已删除:{legacy_root}")
        except OSError:
            if legacy_root.exists():
                self.stdout.write(f"旧目录仍有内容,保留:{legacy_root}")
