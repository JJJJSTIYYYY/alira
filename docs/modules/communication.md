# 通信接口

[返回模块指南](README.md)

## 入口与运行时归属

模块统一从 `alira.kernel.comlink` 导入 `bus`、`ApixEvent`、`EventType` 以及公开 Apixis 能力。
`bus` 的通信方法是上游函数的直接别名，没有另一套参数或消息协议。
当前安装的 Apixis 为 3.0.0；升级依赖时应重新核对上游签名和完成语义。

内核在模块启动前创建并启动共享事件核心，模块在 `startup()` 注册处理器或编译图，
在 `shutdown()` 注销订阅、停止并等待自己的任务。构造另一个 `ApixisCore` 不会获得独立总线。
本项目当前使用共享 asyncio 事件循环，模块不能在没有明确上游支持时从任意线程操作核心。

## 订阅和注销

`bus.subscribe(*event_names, ...)` 是同步注册装饰器，返回原函数；它本身不启动消费者。
事件名和 glob 模式区分大小写，处理器名称在共享注册表中唯一，不因 group 不同而隔离。

| 选项 | 行为 |
| --- | --- |
| `name` | 注册名；默认取函数名。建议加模块前缀 |
| `exist_ok=True` | 默认允许替换同名注册；需要发现意外重复时设为 `False` |
| `group` | 精确、区分大小写的组名，默认 `"global"`；为模块自有订阅使用专属组 |
| `priority` | 数值越大越先执行，同优先级保留注册顺序 |
| `between_handlers` | 相对已有处理器插入；不能同时指定 `priority` |
| `filter_event` | 从已匹配事件中排除指定 glob 模式 |
| `background` | 为真时不等待处理器结束就继续后续派发 |
| `stop_when_error` | 控制已有错误时是否跳过当前核心处理函数，不等于阻止全部错误通知 |
| `time_out` | 每个实际调用的核心函数或通知函数的执行超时；非正值或 `None` 不限制 |

处理器接收 `ApixEvent`；业务 payload 位于 `event.context`。
`on_accepted`、`on_has_error`、`on_error`、`on_cancelled` 是可选异步通知回调，
执行顺序及事件接受规则由 Apixis 决定，不要将通知回调等同于业务成功确认。

`bus.unsubscribe(handler_name)` 删除单个注册；`bus.unsubscribe(group=...)` 删除组。
两种选择器必须且只能提供一种。默认 `missing_ok=True`，未知注册不报错。
注销完成会影响后续出队事件，已经出队并捕获处理器链的事件仍可能执行原处理器。
因此注销不能代替任务停止、资源协调和模块自有任务的等待。

## 发布与完成确认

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

## 等待另一个事件

`expect_event` 用于需要先注册再执行后续动作的流程；`wait_event` 用于立即等待由外部产生的事件。
这里只给等待语法，不定义示例业务模块：

```python
async with bus.expect_event(event_name, point="processed", time_out=30) as waiter:
    event = await waiter.wait()
```

上下文进入即完成等待器注册，不需要额外 `sleep(0)`。如需发布请求，必须在上下文进入后发布，
再等待回复；回复早于 `wait()` 到达也会保留。仅构造上下文对象不注册。

`await bus.wait_event(event_name, ...)` 执行时注册并立即等待；仅创建该协程，或调用
`asyncio.create_task(...)`，都不能保证下条语句执行前已经注册。两个接口都不重放已经捕获处理器链的事件。

| 等待参数 | 契约 |
| --- | --- |
| `event_name: str` | 等待一个区分大小写的 glob 模式，返回单个 event |
| `event_name: list[str] \| set[str]` | 等所有模式首次匹配后返回按模式索引的字典；单项集合也返回字典 |
| `point="received"` | 普通前台处理器执行前观察事件 |
| `point="processed"` | 普通前台处理器执行后观察事件；不等待后台处理器 |
| `filter` | 排除 glob 模式，字符串或字符串列表 |
| `predicate` | 在所属循环同步检查 event；为假则忽略，为异常则使等待失败 |
| `time_out` | 从注册起计时；`None` 无截止，非正值立即过期 |

一条事件可匹配多个重叠模式，predicate 也可能对同一事件执行多次。
每个模式保留首次匹配结果，后来的事件不覆盖它。普通事件名无法区分同名并发请求；
请求/回复契约应使用关联 ID、专属回复名或 predicate 匹配请求身份。

`expect_event` 的截止时间包含上下文内发布和其他工作的耗时，但不会中断整个上下文中的任意业务代码。
`waiter.wait()` 不重置截止时间，不能向它再次传入 `time_out`。
要限制整个流程，使用外层 `asyncio.timeout(...)`。

完成、超时、取消和上下文退出会释放等待器监听及定时器；超时抛 `TimeoutError`。
匹配事件取消或核心关闭时返回 `None`，即使集合已经部分匹配。
显式关闭等待器或取消等待任务则抛 `CancelledError`。
收到的 `ApixEvent` 仍是原可变事件对象，不是结果副本；处理器修改契约内数据，等待者只读取。

## 方法扩展点

`method_comlink(extension_point, extension_name=None, time_out=None)` 用于异步函数，
`extension_point` 为 `"entry"`、`"exit"` 或 `"both"`。内核将函数源码位置与本次运行已注册模块的真实仓库目录匹配，
自动使用所属 `BaseModule.name` 作为事件名前缀，无需传入模块名，也不依赖固定源码目录或 Python 包名前缀。
它发布 `<module>.<extension_name>.entry` / `.exit`，未指定扩展名时使用被装饰函数名。

```python
from alira.kernel.comlink import method_comlink

@method_comlink("both")
async def compute(value: int) -> int:
    return value * 2
```

归属在首次调用时确定并固定，后续调用复用事件名。可以在 `main.py` 中提前装饰函数，
完成模块发现后即可在 `startup()` 中调用，不必等待模块被标记为已加载。
嵌套仓库取最内层已注册模块；其他模块调用或重导出此函数不会改变其归属。
叠加使用 `functools.wraps` 的装饰器时，以 `__wrapped__` 指向的原函数源码确定归属。
源码不属于任何已注册模块时，首次调用抛出 `ModuleLoadError`，不会发布事件或执行函数。

处理器接收 `ComlinkData`。入口可替换 `args`、`kwargs`；设置 `refuse=True` 时跳过被装饰函数，
直接返回 `returns`。出口可替换 `returns`。这是明确允许处理器修改调用行为的扩展契约。
返回 payload 类型不符时抛 `TypeError`。

底层 `post_and_wait` 的超时向外抛 `TimeoutError`，不自动重试。
返回事件为 `None` 时记录异常说明并使用该扩展点原 payload 继续；事件有处理错误时记录警告，
仍读取处理后的 payload。因此扩展错误不保证阻止原方法执行，不能将此装饰器当作强制鉴权边界。

实现依据：[通信 facade](../../src/alira/kernel/comlink/bus.py)、
[扩展点](../../src/alira/kernel/comlink/decorator.py)、[接口回归测试](../../tests/kernel/test_comlink.py)。
