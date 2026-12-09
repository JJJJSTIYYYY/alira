# 通信接口

[返回模块指南](README.md)

## 入口与运行时归属

模块统一从 `alira.kernel.comlink` 导入 `bus`、`ApixEvent`、`EventType` 以及公开 Apixis 能力。
`ComlinkBus` 为发布事件添加调用模块前缀，为订阅添加来源模块前缀和调用模块的订阅组；
队列、调度、事件关联和等待器清理由 Apixis 提供。`bus` 是内核使用的实例。
当前安装的 Apixis 为 3.0.0；升级依赖时应重新核对上游签名和完成语义。

内核在模块启动前创建并启动共享事件核心，模块在 `startup()` 注册处理器或编译图，
在 `shutdown()` 注销订阅、停止并等待自己的任务。构造另一个 `ComlinkBus` 不会获得独立总线。
本项目当前使用共享 asyncio 事件循环，模块不能在没有明确上游支持时从任意线程操作核心。

## 统一事件模型

Alira 模块通信统一通过 `bus` 发布，`event.context` 必须显式使用下列一种模型，
不直接传业务字典或业务对象，也不在处理完成后用结果替换整个 context。
模型由 `alira.kernel.comlink` 导出；`ComlinkBus` 和 `method_comlink` 共用模型校验及等待发布路径。

| 模型 | 字段 | 用途 |
| --- | --- | --- |
| `ReqRespDTO(request=arguments, result=None)` | `request` 为关键字参数字典，`result` 为业务结果 | 请求响应；处理器写结果后插件仍能读取请求 |
| `NotificationDTO(data=payload)` | `data` 为任意业务对象，可为 `None` | 普通通知；没有请求或响应通道 |

`EventDTO` 是这两类模型的联合类型。`post_event` 和 `post_and_wait` 都要求传入 `context`，
不自动包装或猜测用途；其他类型同步抛出 `TypeError`。
选择模型决定事件含义，选择发布方法决定等待到入队还是等待前台完成；两者相互独立。
通知可以等待处理完成，请求也可以只等待入队，再按业务关联方式等待处理结果。

请求响应的公共接口如下：

| 接口 | 行为 |
| --- | --- |
| `get_request(event)` | 返回请求字典；处理失败后仍可读取，便于插件观察 |
| `set_request(event, request)` | 替换请求字典，保留 result 和 DTO 实例 |
| `get_result(event)` | 检查失败和取消后返回 result；自身不等待处理 |
| `set_result(event, result)` | 写入结果，保留请求、context 实例和错误状态 |

四个接口只适用于 `ReqRespDTO`；通知处理器读取 `event.context.data`。
请求的拥有者负责写入结果，观察插件与等待者只读消费。只有业务契约明确允许的处理器才能使用
`set_request` 调整请求；它不会重新发起处理。一般结果写入不会修改原始请求。
`ReqRespDTO` 保持共享引用，观察者不能就地修改请求中的嵌套对象。
`NotificationDTO` 在调用 `post_event` 或 `post_and_wait` 时对整个 DTO 及嵌套数据进行深拷贝，
无需等到 await 才生成快照。发布者后续修改原数据不会改变通知，同一 DTO 多次发布也分别生成快照。
通知数据必须支持 `deepcopy`；拷贝失败在发布接口调用时直接抛出，不入队，也不回退到共享原对象。
同一通知的处理器和等待者仍共享一份事件快照，字段及嵌套对象均按只读契约使用。

## 订阅和注销

`bus.subscribe(*event_names, module=..., ...)` 是同步注册装饰器，返回原函数；它本身不启动消费者。
`module` 必填，表示事件的**来源模块**。事件名和排除模式均传模块内名称，例如在 tool 模块中订阅
`bus.subscribe("loop.tools", module="agent")`，实际匹配 `agent.loop.tools`，订阅组自动为 `tool`。
来源模块可以使用 glob，例如 `module="*"` 匹配多个来源。
事件名和 glob 模式区分大小写，处理器名称在共享注册表中唯一，不因 group 不同而隔离。

订阅组由 `bus.subscribe(...)` 调用处源码所属模块决定，与处理器函数定义在哪个模块无关。
内核使用 `ModuleManager.module_name_for_path` 匹配运行时登记的真实仓库目录，嵌套仓库取最内层模块，
支持独立仓库和符号链接，不依赖 Python 包名前缀或固定目录。源码未注册时同步抛出 `ModuleLoadError`，
不注册订阅；应在模块发现完成后的 `startup()` 中订阅。

| 选项 | 行为 |
| --- | --- |
| `name` | 注册名；默认取函数名。建议加模块前缀 |
| `exist_ok=True` | 默认允许替换同名注册；需要发现意外重复时设为 `False` |
| `priority` | 数值越大越先执行，同优先级保留注册顺序 |
| `between_handlers` | 相对已有处理器插入；不能同时指定 `priority` |
| `filter_event` | 模块内排除模式，同样添加 `module` 前缀 |
| `background` | 为真时不等待处理器结束就继续后续派发 |
| `stop_when_error` | 控制已有错误时是否跳过当前核心处理函数，不等于阻止全部错误通知 |
| `time_out` | 每个实际调用的核心函数或通知函数的执行超时；非正值或 `None` 不限制 |

处理器接收 `ApixEvent`；业务 payload 位于 `event.context`。
`on_accepted`、`on_has_error`、`on_error`、`on_cancelled` 是可选异步通知回调，
执行顺序及事件接受规则由 Apixis 决定，不要将通知回调等同于业务成功确认。

`bus.unsubscribe(handler_name)` 按全局处理器名称删除单个注册；`bus.unsubscribe()` 删除调用模块名对应的整组订阅。
`subscribe` 和 `unsubscribe` 均不接收 `group`，调用者不能手动指定订阅组。
默认 `missing_ok=True`，未知注册不报错；无参数注销要求调用点属于已注册模块。
注销完成会影响后续出队事件，已经出队并捕获处理器链的事件仍可能执行原处理器。
因此注销不能代替任务停止、资源协调和模块自有任务的等待。
临时等待器的监听由 Apixis 单独管理，不属于这种模块订阅组；应退出等待上下文或取消并等待其任务。

## 订阅普通异步方法

`as_event_handler(method)` 将异步函数或已经绑定实例的异步方法适配为 Apixis 处理器。
在模块的 `startup()` 中注册：

```python
from alira.kernel.comlink import as_event_handler, bus

bus.subscribe(EVENT_NAME, module=SOURCE_MODULE)(as_event_handler(service.operation))
```

`EVENT_NAME` 和 `SOURCE_MODULE` 使用业务已经定义的事件常量与来源模块。
适配器不生成或修改事件名，也不自动注册、启动核心或推断实例。
仍由 `bus.subscribe` 处理来源限定、订阅组和注册选项，模块关闭时照常注销。

请求使用 `ReqRespDTO(request=arguments)`，方法默认参数照常生效。
处理器调用 `await method(**request)`，成功后只写入 DTO 的 `result`，包括有效的 `None`。
请求和 DTO 实例始终保留，后续插件可以同时调用 `get_request` 和 `get_result`。
参数错误和方法异常由 Apixis 记录；失败或取消时适配器不写入结果。
通知事件及需要直接控制事件的处理器使用普通 `bus.subscribe`。

## 发布与完成确认

`post_event` 和 `post_and_wait` 的 `event_name` 传模块内名称；发布模块由**调用接口处的源码文件**自动识别。
例如 agent 模块发布 `event_name="context.load.messages"`，实际事件名为 `agent.context.load.messages`。
接口不接收发布模块参数。识别规则与订阅组相同，源码未注册时同步抛出 `ModuleLoadError`。

模块归属在接口调用时解析，然后返回上游协程；直接 await、延迟 await 或交给 `asyncio.create_task` 均保留原调用点。
处理器、predicate 和返回事件看到的始终是完整事件名。业务辅助函数内部调用 bus 时，以该辅助函数的源码归属为准。

| 接口 | 返回时已完成的内容 |
| --- | --- |
| `await bus.post_event(event_name=..., context=..., event_type=...)` | 事件进入队列，可能等待队列容量；不表示处理或保存完成 |
| `await bus.post_and_wait(event_name=..., context=..., time_out=...)` | 这次发布的同一个事件完成前台处理，按 `event_id` 关联 |
| `bus.get_handler_meta(name)` / `bus.is_registered(name)` | 查询注册元数据副本或是否注册，不创建核心 |
| `bus.get_event_runtime_status()` | 在所属循环读取不可变运行时状态，不启动或创建核心 |

事件类别默认 `EventType.DEFAULT`；还可使用 `TRANSIENT`、`WORKFLOW`、`LIFECYCLE`、`INFO`、`WARNING`、`ERROR`。
类别不能替代明确的业务事件名称、payload 契约和完成协议。

`post_and_wait` 返回 `ApixEvent | None`。拿到 event 后应检查 `event.has_error` 和 `event.error_stack`，
普通处理器异常会记录在事件上，不能仅以调用正常返回作为业务成功依据。
等待只覆盖此事件的前台处理，不等待后台处理器，也不等待处理器另行发布的事件。
必须确认完成的副作用应由前台处理器完成，或另行定义业务回复。

`time_out` 同时约束入队等待和前台处理，超时抛 `TimeoutError`。
已入队事件在调用方超时或取消后不会自动撤回，也不会因此停止它的处理器。
匹配事件在前台完成前被取消时返回 `None`；核心关闭可取消已入队事件，尚未入队的发布会被拒绝。

请求需要在失败或取消时中止当前操作，可以读取 `get_result(event)`：

```python
from alira.kernel.comlink import ReqRespDTO, bus, get_result

async def request(event_name: str, arguments: dict):
    event = await bus.post_and_wait(
        event_name=event_name,
        context=ReqRespDTO(request=arguments),
        time_out=5,
    )
    return get_result(event)
```

返回事件为 `None` 时抛出 `asyncio.CancelledError`；前台处理失败时抛出 `RuntimeError`，
错误信息保留完整事件名和 Apixis `error_stack`。成功时原样返回 DTO 的 `result`，
空列表、空字典和 `None` 均有效。调用方负责业务结果的类型检查。
该方法只读取事件，不修改它、不重试，也不改变总线原有的返回契约或超时行为。
响应默认值为 `None`，它也可以是有效结果；业务契约需要判断是否有消费者响应时，应自行约定结果类型，
不能仅用结果真假判断成功。比如历史加载要求列表，空列表表示已成功加载空历史。

普通通知按下列方式发布；如果需要等待前台处理，将 `post_event` 改为 `post_and_wait`，仍使用同一模型：

```python
from alira.kernel.comlink import NotificationDTO, bus

async def notify(event_name: str, data: object):
    await bus.post_event(event_name=event_name, context=NotificationDTO(data=data))
```

通知的完成错误通过返回事件的 `has_error` 和 `error_stack` 检查，不调用请求响应专用的 `get_result`。

## 等待另一个事件

`expect_event` 用于需要先注册再执行后续动作的流程；`wait_event` 用于立即等待由外部产生的事件。
这里只给等待语法，不定义示例业务模块：

```python
async with bus.expect_event("completed", module="worker", point="processed", time_out=30) as waiter:
    event = await waiter.wait()
```

上下文进入即完成等待器注册，不需要额外 `sleep(0)`。如需发布请求，必须在上下文进入后发布，
再等待回复；回复早于 `wait()` 到达也会保留。仅构造上下文对象不注册。

`await bus.wait_event(event_name, module=..., ...)` 执行时注册并立即等待；仅创建该协程，或调用
`asyncio.create_task(...)`，都不能保证下条语句执行前已经注册。两个接口都不重放已经捕获处理器链的事件。

| 等待参数 | 契约 |
| --- | --- |
| `module: str` | 必填的事件来源模块名或 glob；添加到所有事件名和排除模式之前 |
| `event_name: str` | 等待一个模块内、区分大小写的 glob 模式，返回单个 event |
| `event_name: list[str] \| set[str]` | 等所有模式首次匹配后返回以完整模式名为键的字典；单项集合也返回字典 |
| `point="received"` | 普通前台处理器执行前观察事件 |
| `point="processed"` | 普通前台处理器执行后观察事件；不等待后台处理器 |
| `filter` | 模块内排除模式，字符串或字符串列表 |
| `predicate` | 在所属循环同步检查 event；为假则忽略，为异常则使等待失败 |
| `time_out` | 从注册起计时；`None` 无截止，非正值立即过期 |

一条事件可匹配多个重叠模式，predicate 也可能对同一事件执行多次。
每个模式保留首次匹配结果，后来的事件不覆盖它。普通事件名无法区分同名并发请求；
请求/回复契约应使用关联 ID、专属回复名或 predicate 匹配请求身份。
例如 `event_name=["started", "completed"], module="worker"` 的结果键为
`"worker.started"` 和 `"worker.completed"`。等待器的来源限定不改变其清理和注册时机。

`expect_event` 的截止时间包含上下文内发布和其他工作的耗时，但不会中断整个上下文中的任意业务代码。
`waiter.wait()` 不重置截止时间，不能向它再次传入 `time_out`。
要限制整个流程，使用外层 `asyncio.timeout(...)`。

完成、超时、取消和上下文退出会释放等待器监听及定时器；超时抛 `TimeoutError`。
匹配事件取消或核心关闭时返回 `None`，即使集合已经部分匹配。
显式关闭等待器或取消等待任务则抛 `CancelledError`。
收到的 `ApixEvent` 仍是原可变事件对象，不是结果副本；处理器修改契约内数据，等待者只读取。

## 方法扩展点

`method_comlink(extension_point, extension_name=None, time_out=None)` 用于异步函数，
`extension_point` 为 `"entry"`、`"exit"` 或 `"both"`。内核将 `@method_comlink(...)` 所在源码文件与本次运行
已注册模块的真实仓库目录匹配，自动使用所属 `BaseModule.name` 作为事件名前缀，无需传入模块名，
也不依赖固定源码目录或 Python 包名前缀。
它发布 `<module>.<extension_name>.entry` / `.exit`，未指定扩展名时使用被装饰函数名。

```python
from alira.kernel.comlink import method_comlink

@method_comlink("both")
async def compute(value: int) -> int:
    return value * 2
```

归属在首次调用时确定并固定，后续调用复用事件名。可以在 `main.py` 中提前装饰函数，
完成模块发现后即可在 `startup()` 中调用，不必等待模块被标记为已加载。
归属由应用装饰器的位置决定：在 A 模块中装饰从 B 模块导入的函数，事件归属 A；
被装饰函数定义在哪里、之后由谁调用都不改变归属。嵌套仓库取最内层已注册模块。
装饰处源码不属于任何已注册模块时，首次调用抛出 `ModuleLoadError`，不会发布事件或执行函数。

处理器收到的 `event.context` 同样是 `ReqRespDTO`，请求与扩展响应分开保存：

| 扩展点 | `get_request(event)` | `get_result(event)` |
| --- | --- | --- |
| entry | `point="entry"`、原始 `args` 和 `kwargs` | 可修改的 `ComlinkData`，初始参数与请求一致 |
| exit | `point="exit"`、实际调用使用的 `args`/`kwargs`、原始 `returns` | 可修改的 `ComlinkData`，初始 `returns` 为方法结果 |

入口处理器调整响应中的 `args`、`kwargs`；设置 `refuse=True` 时跳过被装饰函数并返回响应的 `returns`。
出口处理器调整响应的 `returns`。也可用 `set_result` 替换整个 `ComlinkData`。
原始请求用于观察，应保持只读；入口响应的 kwargs 字典独立于请求字典，嵌套业务对象仍是借用引用。
修改返回对象时也应替换 `returns`，避免就地修改与原始请求共享的嵌套值。
返回的 DTO 或扩展响应类型不符时抛 `TypeError`。

底层 `post_and_wait` 的超时向外抛 `TimeoutError`，不自动重试。
返回事件为 `None` 时记录异常说明并使用该扩展点原 payload 继续；事件有处理错误时记录警告，
仍读取处理后的 payload。因此扩展错误不保证阻止原方法执行，不能将此装饰器当作强制鉴权边界。

实现依据：[通信 facade](../../src/alira/kernel/comlink/bus.py)、
[事件模型](../../src/alira/kernel/comlink/event.py)、
[扩展点](../../src/alira/kernel/comlink/decorator.py)、[接口回归测试](../../tests/kernel/test_comlink.py)。
模块前缀与自动分组的行为测试见 [bus 回归测试](../../tests/kernel/test_bus.py)。
