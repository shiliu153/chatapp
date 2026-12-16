"""资料域的业务异常。

设计要点:
    与 ``accounts/exceptions.py`` 同一套写法:``status_code`` 定 HTTP 状态,
    ``detail_code`` 定业务码(定义在 ``config/error_codes.py``),由
    ``config.exceptions.api_exception_handler`` 统一转成 ``{code, message, request_id}`` 信封。

关联文档:
    - 业务码目录:chatapp/config/error_codes.py
    - 接口契约:docs/api/errors.md、docs/api/users.md
"""

from rest_framework.exceptions import APIException

from config import error_codes


class NicknameTaken(APIException):
    """昵称已被占用(409 + ``40902``)。

    参数说明:
        无(未自定义 ``__init__``,沿用 ``APIException(detail=None, code=None)``)。

    返回参数:
        异常实例本身;抛出后由 ``config.exceptions.api_exception_handler`` 转成错误信封。

    使用示例:
        ``raise NicknameTaken()``(见 ``users/views.py`` 的 ``me``)

    备注信息:
        两个入口都会抛它:应用层「先查后写」命中已占用,以及并发时撞数据库唯一索引
        (``IntegrityError``)。对客户端是同一句「换一个昵称」,不该区分。
    """

    status_code = 409
    default_detail = "这个昵称已经被使用了,换一个吧"
    detail_code = error_codes.NICKNAME_TAKEN


class PhotoNotApproved(APIException):
    """照片尚未通过审核,不能设为头像(422 + ``42201``)。

    参数说明:
        无(未自定义 ``__init__``,沿用 ``APIException(detail=None, code=None)``)。

    返回参数:
        异常实例本身;抛出后由 ``config.exceptions.api_exception_handler`` 转成错误信封。

    使用示例:
        ``raise PhotoNotApproved()``(见 ``users/services.py`` 的 ``set_photo_as_avatar``)

    备注信息:
        复用通用的 ``42201``(``INVALID_PARAM``)而不是新造码:请求形状正确,只是照片
        当前状态不允许这个操作,客户端提示后不重试。
    """

    status_code = 422
    default_detail = "只有已通过审核的照片可以设为头像"
    default_code = "invalid_param"
    detail_code = error_codes.INVALID_PARAM
