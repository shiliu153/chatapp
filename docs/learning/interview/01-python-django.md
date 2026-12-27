# Python、Django 与 DRF · 面试题

[返回题库](README.md) · Q001–Q050 · 先口述，再展开答案核对。

## 对象与容器

对照阅读 [chatapp/discovery/services.py](../../../chatapp/discovery/services.py) · [chatapp/config/params.py](../../../chatapp/config/params.py)

### Q001 Python 赋值会复制用户对象吗？

<details>
<summary>参考答案</summary>

赋值只把名字绑定到对象。两个变量指向同一份资料时，通过其中一个改昵称，另一个也会看到变化。

</details>

### Q002 浅拷贝能隔离嵌套的照片列表吗？

<details>
<summary>参考答案</summary>

浅拷贝只新建外层容器。要单独排序照片，复制对应列表即可，修改照片内部字段时还要隔离元素。

</details>

### Q003 为什么函数默认参数写空列表有风险？

<details>
<summary>参考答案</summary>

默认值在定义函数时求值一次。上次请求追加的元素可能留到下一次，改用 None 并在函数内创建列表。

</details>

### Q004 判断可选参数为何常写 `is None`？

<details>
<summary>参考答案</summary>

is 比较身份，等号比较值。用真值判断会把合法的零、空字符串和缺省值混在一起。

</details>

### Q005 查一批候选人是否已看过，列表和集合怎么选？

<details>
<summary>参考答案</summary>

集合按哈希查找，平均常数时间，建表需要时间和额外内存。只查一次很短的列表时未必划算。

</details>

### Q006 为什么不能直接用列表当字典键？

<details>
<summary>参考答案</summary>

列表可变且不可哈希。可以把筛选条件规范化成元素均可哈希的元组，避免内容变动破坏查找。

</details>

### Q007 字典保留插入顺序，能保证推荐排序吗？

<details>
<summary>参考答案</summary>

只能保留写入时的顺序。上游查询若没有明确排序，字典仍会忠实保留一个不稳定的结果。

</details>

### Q008 用集合去重怎样保留卡片原有顺序？

<details>
<summary>参考答案</summary>

按原列表遍历，用集合记录已输出的用户 ID，只在首次遇到时追加到结果列表。

</details>

### Q009 元组里的列表为什么还能被修改？

<details>
<summary>参考答案</summary>

元组固定的是各位置引用。内部列表仍然可变，想做稳定快照还要处理嵌套值。

</details>

### Q010 请求里传了布尔值，为什么整数校验也可能通过？

<details>
<summary>参考答案</summary>

Python 的 bool 是 int 的子类。只接受整数的字段要明确排除布尔值，并测试 JSON 的 true。

</details>

## 执行模型与资源

对照阅读 [chatapp/config/idempotency.py](../../../chatapp/config/idempotency.py) · [chatapp/config/request_id.py](../../../chatapp/config/request_id.py)

### Q011 生成器比返回完整列表省在哪里？

<details>
<summary>参考答案</summary>

它按需生成元素，消费者逐项处理时可以减少峰值内存。如果最后仍全部收集，收益会缩小。

</details>

### Q012 把同一个生成器交给计数和导出会怎样？

<details>
<summary>参考答案</summary>

计数遍历会消耗迭代器，第二次可能读不到数据。可以一次遍历完成两件事，或重新创建数据源。

</details>

### Q013 循环里创建的回调为什么都拿到最后一个用户？

<details>
<summary>参考答案</summary>

闭包调用时才读取外层变量。用默认参数绑定当前 ID，或用工厂函数为每个回调创建独立作用域。

</details>

### Q014 装饰器如何统一记录接口耗时？

<details>
<summary>参考答案</summary>

包装函数在调用前记单调时间，在 finally 里记录差值。用 functools.wraps 保留原函数的名字和文档。

</details>

### Q015 上下文管理器适合管理什么？

<details>
<summary>参考答案</summary>

适合成对的获取与释放。上传占位、文件句柄和数据库事务都需要覆盖正常返回和异常退出。

</details>

### Q016 为什么不建议在 finally 里 return？

<details>
<summary>参考答案</summary>

它会覆盖已有返回值，还可能压掉正在传播的异常。清理逻辑只负责释放资源，保留失败信号。

</details>

### Q017 把底层异常转成业务错误时如何保留线索？

<details>
<summary>参考答案</summary>

内部用 `raise 新异常 from 原异常` 保留异常链。对外提供可理解的消息和请求标识，便于定位日志。

</details>

### Q018 有 GIL 为什么配额检查仍会超卖？

<details>
<summary>参考答案</summary>

常见 CPython 的 GIL 无法把查余额和写记录变成一次数据库操作。多个进程更不共享这把锁。

</details>

### Q019 网络等待多和图片计算多各适合怎样并发？

<details>
<summary>参考答案</summary>

前者可用线程或异步 I/O 重叠等待。后者先测编解码库是否释放 GIL，再决定是否采用进程并行。

</details>

### Q020 把同步 ORM 调用放进 async 函数就能并行吗？

<details>
<summary>参考答案</summary>

同步调用可能阻塞事件循环，部分 Django 操作还会触发异步保护。应选异步接口或隔离同步段。

</details>

## 请求生命周期

对照阅读 [chatapp/config/urls.py](../../../chatapp/config/urls.py) · [chatapp/config/api_urls.py](../../../chatapp/config/api_urls.py) · [chatapp/config/middleware.py](../../../chatapp/config/middleware.py)

### Q021 一次资料请求怎样到达视图？

<details>
<summary>参考答案</summary>

服务器把请求交给 Django，中间件处理公共逻辑，URL 解析器匹配路径，DRF 视图再按 HTTP 方法分发。

</details>

### Q022 为什么根路由和业务路由分开？

<details>
<summary>参考答案</summary>

根路由统一决定版本前缀和入口，业务模块维护局部路径。新增模块时能少改公共文件。

</details>

### Q023 两个 URL 模式都能匹配时谁生效？

<details>
<summary>参考答案</summary>

Django 按声明顺序采用第一个匹配项。过宽的动态路径放前面可能吞掉后面的固定路径。

</details>

### Q024 中间件的洋葱模型是什么意思？

<details>
<summary>参考答案</summary>

请求按配置顺序进入，响应沿已进入的层反向返回。某一层提前返回会跳过更内层的处理。

</details>

### Q025 请求标识放在入口生成有什么好处？

<details>
<summary>参考答案</summary>

鉴权失败和视图报错也能带同一个标识。客户端报出这个值后可以关联入口日志和应用日志。

</details>

### Q026 WSGI 和 ASGI 的接口模型差在哪里？

<details>
<summary>参考答案</summary>

WSGI 面向同步请求响应，ASGI 使用事件和异步收发。好巧的聊天长连接另由 C++ 服务维护。

</details>

### Q027 DRF 的 Request 比原始请求多解决了什么？

<details>
<summary>参考答案</summary>

它根据内容类型选择解析器，通过 request.data 暴露请求体，并整合认证信息，视图可专注业务。

</details>

### Q028 为什么不能只看请求路径判断操作？

<details>
<summary>参考答案</summary>

同一路径的 GET 和 DELETE 可能分别读取和删除资源。路由覆盖、权限和接口文档都要把方法算进去。

</details>

### Q029 视图很长时怎样划分服务层？

<details>
<summary>参考答案</summary>

让视图负责协议转换、校验和响应，把可复用的关系判断和事务操作放入服务函数，传入明确的业务参数。

</details>

### Q030 为什么 HTTP 服务和 Celery 都要加载同一套业务配置？

<details>
<summary>参考答案</summary>

后台任务会独立初始化 Django。媒体地址或开关不同，会出现上传成功但任务生成错误链接的现象。

</details>

## 序列化与权限

对照阅读 [chatapp/discovery/serializers.py](../../../chatapp/discovery/serializers.py) · [chatapp/users/serializers.py](../../../chatapp/users/serializers.py) · [chatapp/config/settings.py](../../../chatapp/config/settings.py)

### Q031 序列化和反序列化分别做什么？

<details>
<summary>参考答案</summary>

前者把模型转换成响应数据，后者把客户端输入转换成经过校验的内部值。它们可使用不同字段集合。

</details>

### Q032 为什么保存时要用 validated_data？

<details>
<summary>参考答案</summary>

原始输入尚未完成类型转换、默认值处理和字段过滤。校验通过后的数据才适合交给业务逻辑。

</details>

### Q033 校验年龄下界小于上界应该放在哪？

<details>
<summary>参考答案</summary>

单个字段先校验范围，再在对象级校验中比较两个值。部分更新还要合并实例中未提交的旧值。

</details>

### Q034 PATCH 没传城市和显式传空等价吗？

<details>
<summary>参考答案</summary>

缺字段通常保留原值。传 null 或空串是否清空取决于字段契约，更新代码要区分键缺失和空值。

</details>

### Q035 read_only 字段如何影响写入？

<details>
<summary>参考答案</summary>

它可以出现在输出里，客户端输入不会作为该字段的写入值。作者等字段应由服务端根据当前用户设置。

</details>

### Q036 write_only 能阻止敏感值进入日志吗？

<details>
<summary>参考答案</summary>

它只影响序列化输出。请求体采集、异常上下文和调试日志仍要分别控制。

</details>

### Q037 认证、权限、限流在 DRF 中各回答什么？

<details>
<summary>参考答案</summary>

认证确定调用者，权限决定能执行哪些操作，限流约束调用频率。某一项通过不能替代其他检查。

</details>

### Q038 对象权限检查能自动过滤列表吗？

<details>
<summary>参考答案</summary>

普通列表不会为每行自动调用对象权限。查询集应先限定可见范围，避免条数和数据分别泄露。

</details>

### Q039 为什么 SerializerMethodField 容易拖慢列表？

<details>
<summary>参考答案</summary>

方法会逐个对象执行。若方法内部每次查头像或关系，SQL 数量就随页大小增长，应提前批量取数。

</details>

### Q040 模型唯一校验通过后还可能写入失败吗？

<details>
<summary>参考答案</summary>

并发请求可能同时通过预检查。数据库唯一约束裁决最终结果，应用要把预期冲突映射为业务语义。

</details>

## 响应与契约

对照阅读 [chatapp/config/exceptions.py](../../../chatapp/config/exceptions.py) · [chatapp/config/error_codes.py](../../../chatapp/config/error_codes.py) · [docs/api/README.md](../../../docs/api/README.md)

### Q041 好巧的失败响应约定了哪些字段？

<details>
<summary>参考答案</summary>

code 用于程序分支，message 用于展示，request_id 用于定位请求。客户端无需解析中文字符串猜错误类型。

</details>

### Q042 HTTP 状态和细分业务码为何都要保留？

<details>
<summary>参考答案</summary>

代理与通用客户端能按 HTTP 类别处理，业务端再区分同一类别下的具体原因，如普通认证失败和会话被替换。

</details>

### Q043 字段错误是嵌套列表，怎样给移动端展示？

<details>
<summary>参考答案</summary>

项目异常处理会提取可读的首条消息。若表单需要逐项标红，还需另行约定结构化字段错误。

</details>

### Q044 为什么 DRF 的异常处理器覆盖不了全部 500？

<details>
<summary>参考答案</summary>

部分异常发生在 DRF 分发之外，例如中间件失败。Django 层还要对 API 路径提供统一兜底。

</details>

### Q045 204 响应为什么会触发客户端解析错误？

<details>
<summary>参考答案</summary>

它没有响应体。客户端若对所有成功结果都做 JSON 解码，就会把成功退出误判成失败。

</details>

### Q046 列表为空时返回空数组有什么好处？

<details>
<summary>参考答案</summary>

调用者可以直接迭代，分页结构也能保持稳定。资源集合存在但没有成员，与详情资源不存在语义不同。

</details>

### Q047 接口字段改名会波及哪些地方？

<details>
<summary>参考答案</summary>

视图或序列化器会影响 OpenAPI，Web 生成类型和 App 读字段逻辑也要核对，还要考虑旧客户端兼容。

</details>

### Q048 只修改视图说明为什么类型文件也会变化？

<details>
<summary>参考答案</summary>

说明会进入 OpenAPI 的 description，再生成 TypeScript 注释。即使字段没变也要检查生成物差异。

</details>

### Q049 怎样发现接口文档多写了一个已删除的操作？

<details>
<summary>参考答案</summary>

把实际路由和分册里的方法路径对做双向差集。只查缺失项会漏掉文档残留。

</details>

### Q050 如何验证一次新增可选字段没有破坏旧客户端？

<details>
<summary>参考答案</summary>

用旧版样例测试新解析器，再让旧解析器读取带新字段的响应。重点检查缺省值、空值和未知字段处理。

</details>
