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
