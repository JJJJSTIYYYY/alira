# 通信接口

[返回模块指南](README.md)

## 通信入口与源码归属

模块统一从 `alira.kernel.comlink` 导入 `bus`、`ApixEvent`、`EventType` 以及公开 Apixis 能力。
`ComlinkBus` 为发布事件添加调用模块前缀，为订阅添加事件来源模块前缀和调用模块的订阅组；
队列、调度、事件关联和等待器清理由 Apixis 提供。`bus` 是内核使用的实例。
项目要求 Apixis >=3.2.0，支持声明对象订阅、异步注销等待及 IMPORTANT 事件。

内核在模块启动前创建并启动共享 Apixis 事件核心，模块在 `startup()` 注册处理器或编译事件执行图，
在 `shutdown()` 注销订阅、停止并等待自己的任务。构造另一个 `ComlinkBus` 不会获得独立总线。
本项目当前使用共享 asyncio 事件循环，模块不能在没有明确上游支持时从任意线程操作 Apixis 事件核心。

## 模块间导入

模块的运行时包名为 `alira.modules.<module.yaml 中的模块名>`，与模块源码的仓库目录名无关。
事件名常量、事件载荷类型、可复用的公共模型和纯方法定义在所属模块的 `src/shared`；
其他模块只从该公开位置导入这些契约定义：

```python
from alira.modules.agent.src.shared.events import (
    AGENT_CONTEXT_LOAD_MESSAGES,
    ContextLoadMessagesRequest,
)
```

业务模块导入这些定义前，必须按[导入方向](conventions.md#导入方向)在自己的 `required_modules` 中直接声明提供方。

模块自身实现优先使用相对导入。跨模块代码不能导入另一模块的服务、缓存或运行时实例；
业务数据通过事件传递，调用方式见下文。

外部模块源码通过 `alira add` 或源码安装清单登记到同一 Alira 部署。模块在 `module.yaml`
声明前置模块及版本约束，例如：

```yaml
required_modules:
  - "agent>=3,<4"
```

内核按 `required_modules` 选择已登记或内置的前置模块，校验版本并确定启动顺序。直接声明提供方是跨模块导入的开发约定，Python 导入器不会逐次检查调用方的依赖。
它不会查找外部仓库或下载未登记的模块源码。仅声明而不同时登记外部前置模块时，`add` 会因模块源码缺失失败。
需要一次安装多个外部来源时使用[源码安装清单](../guides/commands.md#源码来源)。
模块的 Python 包依赖写在 `requirements`，由 Alira 在安装和同步阶段解析安装，不使用 `required_modules` 声明。

如果 Python 已能找到模块，导入公共类型和声明对象订阅无需执行模块发现或启动内核。导入时仍需满足文件自身的 Python 依赖。需要使用已登记外部仓库的包名映射时，`alira run <module>` 会在启动钩子前建立映射。独立脚本可先调用 `module_manager.discover(names=[...])`，示例见[独立仓库间导入 shared](conventions.md#独立仓库间导入-shared)。

模块发现会导入选中模块及其前置模块的入口并构造实例。只有启动成功后才能依赖相应的运行时服务。

## 定向发送与自身事件

**定向发送只允许后置模块向直接声明的前置模块发起。** 如果业务操作指定某个模块处理请求或接收通知，发送方必须在自己的 `required_modules` 中直接声明该模块。前置模块不得向后置模块发起定向事件，只有传递依赖或没有依赖关系的模块之间也不得定向发送。处理器在原请求上写入结果属于完成请求。

其他通信一律以本模块拥有的事件对外发布，由感兴趣的模块自主订阅。两种方式都使用发布方前缀，订阅参数 `module` 指定事件来源。是否等待结果、当前有几个订阅者，都不决定发送方向。该约束由模块作者遵守，通信总线不会从事件名推断目标或检查依赖图。

| 场景 | 示例 |
| --- | --- |
| 定向请求 | 报表模块在 `required_modules` 中声明 `database`，按 [database 的通用存储请求](database/README.md#通用存储请求)发送 `DATABASE_QUERY`，请求由 database 提供的存储服务。 |
| 发布自身事件 | [agent](../../src/alira/modules/agent/src/manager/generation_manager.py) 发布自身的 `AGENT_CONTEXT_LOAD_MESSAGES`，完整事件名为 `agent.context.load.messages`。发布方等待消息列表，不指定处理模块。[DatabaseHost](../../src/alira/modules/database/src/database_host.py) 自主订阅该事件并写入结果。 |

订阅自身以外的事件时，仍须遵守[跨模块导入约束](conventions.md#导入方向)。订阅关系不会赋予导入事件来源模块公共包的权限。

## 统一事件模型

Alira 模块通信统一通过 `bus` 发布，`event.context` 必须显式使用下列一种事件载荷模型，
不直接传未包装的业务字典或业务对象，也不在处理完成后用结果替换整个事件载荷。
事件载荷模型由 `alira.kernel.comlink` 导出；`ComlinkBus` 和 `method_comlink` 共用事件载荷模型校验及等待发布路径。

| 事件载荷模型 | 字段 | 用途 |
| --- | --- | --- |
| `ReqRespDTO(request=arguments, result=None)` | `request` 为模块的 Request 对象，`result` 为对应 Response | 请求响应；处理器和插件可修改请求，请求与结果分别保留 |
| `NotificationDTO(data=payload)` | `data` 为模块的 Notification 对象，可为 `None` | 普通通知；没有请求或响应通道 |

`EventDTO` 是这两类事件载荷模型的联合类型。`post_event` 和 `post_and_wait` 都要求传入 `context`，
不自动包装或猜测用途；其他类型同步抛出 `TypeError`。
选择事件载荷模型决定事件含义，选择发布方法决定等待到入队还是等待前台事件处理完成；两者相互独立。
通知可以等待处理完成，请求也可以只等待入队，再按业务关联方式等待处理结果。

请求响应的公共接口如下：

| 接口 | 行为 |
| --- | --- |
| `get_request(event)` | 返回共享请求对象，供插件读取或修改；处理失败后仍可读取 |
| `set_request(event, request)` | 替换请求对象，保留 result 和 DTO 实例 |
| `get_result(event)` | 检查失败和取消后返回 result；自身不等待处理 |
| `set_result(event, result)` | 写入结果，保留请求、事件载荷实例和错误状态 |

四个接口只适用于 `ReqRespDTO`；通知处理器读取 `event.context.data`。
只检查执行状态时使用 `check_event(event)`，它根据 `cancelled` 和 `error_stack` 传播取消或错误，
成功时返回原事件，不读取响应。诊断保留事件名、`seen`、错误栈和取消标记。
可通过关键字参数 `error_message`、`cancelled_message` 设置执行失败和取消的报错正文；
事件可用时仍附带上述诊断信息。
`seen` 记录主处理函数已经开始执行的事件处理器；等待前台事件处理完成后，可据此判断是否有处理器执行。
`accepted` 用于阻断后续事件处理器的主处理函数，并使 IMPORTANT 事件在当前前台处理链结束后停止重试；不用于判断成功或失败。
`ReqRespDTO` 不限制 request 的修改。处理器和插件可以通过 `get_request` 就地修改字段及嵌套对象，
也可以通过 `set_request` 替换整个请求对象。数据保持共享引用，不复制或冻结；
后续处理器读取当前请求，持有原对象引用的调用者和插件也能看到就地修改。
替换请求不会改变已持有的旧对象引用，也不会重新执行之前的处理器。
调整请求的插件应通过优先级或 `between_handlers` 安排在消费请求的处理器之前。
写入 result 不会替换 request；等待者继续只观察事件，不承担请求处理职责。
`NotificationDTO` 在调用 `post_event` 或 `post_and_wait` 时对整个 DTO 及嵌套数据进行深拷贝，
无需等到 await 才生成通知数据快照。发布者后续修改原数据不会改变通知，同一 DTO 多次发布也分别生成通知数据快照。
通知数据必须支持 `deepcopy`；拷贝失败在发布接口调用时直接抛出，不入队，也不回退到共享原对象。
同一通知的处理器和等待者仍共享一份通知数据快照，字段及嵌套对象均按通知数据只读约定使用。

## 订阅和注销

`bus.subscribe(*event_names, module=..., ...)` 是同步注册装饰器，返回原函数；它本身不启动消费者。
`module` 必填，表示**事件来源模块**。事件名和排除模式均传模块内名称，例如在 tool 模块中订阅
`bus.subscribe("loop.tools", module="agent")`，实际匹配 `agent.loop.tools`，订阅组自动为 `tool`。
事件来源模块可以使用 glob，例如 `module="*"` 匹配多个事件来源模块。
事件名和 glob 模式区分大小写。处理器名称自动添加订阅调用模块前缀，
例如 database 中的 `name="context.load"` 实际注册为 `database.context.load`；
不同模块可以使用相同局部名称，同一模块内仍按 `exist_ok` 决定替换或报错。

订阅组由 `bus.subscribe(...)` 调用处源码所属模块决定，与处理器函数定义在哪个模块无关。
`ComlinkBus` 通过共享的 `ModuleMetadataManager.find` 查询调用处源码所属的完整元数据，
管理中心首次向上查找第一个 `module.yaml`，之后复用已读模块元数据清单及其绝对目录。缓存命中只做带目录边界的前缀匹配，不再访问文件系统。模块不支持嵌套，
独立仓库目录可以与模块名不同。找不到模块元数据清单或模块元数据清单无效时同步抛出 `ModuleLoadError`，不注册订阅。
源码归属解析不依赖模块发现或启动。`@bus.subscribe(...)` 应用到函数时立即登记处理器，需要已创建的 Apixis 事件核心。
要让模块能在内核启动前导入，请把函数订阅放在 `startup()` 中，或使用[对象订阅](#对象订阅)延迟登记。

| 选项 | 行为 |
| --- | --- |
| `name` | 模块内注册名；默认取函数名，始终自动添加订阅调用模块前缀，不应手写该前缀 |
| `exist_ok=True` | 默认允许替换同名注册；需要发现意外重复时设为 `False` |
| `priority` | 数值越大越先执行，同优先级保留注册顺序 |
| `between_handlers` | 使用同模块已有处理器的局部名称或对象订阅的绑定方法相对插入，None 保留开放边界；不能同时指定 `priority` |
| `filter_event` | 模块内排除模式，同样添加 `module` 前缀 |
| `background` | 为真时不等待处理器结束就继续后续派发 |
| `stop_when_error` | 控制已有错误时是否跳过当前事件处理器的主处理函数，不等于阻止全部错误通知 |
| `idempotent` | 默认 `"all"` 检查前置处理器及自身的 `event.seen` 记录；`"self"` 只检查自身，`"depends_on"` 只检查前置处理器。选中的检查不满足时跳过主函数和普通通知回调，取消清理仍独立执行 |
| `depends_on` | 前置处理器的完整注册名，例如 `database.prepare`，或已登记对象的绑定方法；原样交给 Apixis，支持跨模块引用，同模块也需完整名称。只检查 `event.seen`，不改变执行顺序 |
| `time_out` | 每个实际调用的主处理函数或事件通知回调的执行超时；非正值或 `None` 不限制 |

`event.seen` 记录主函数开始执行，即使该次执行失败也保留记录。需要在 IMPORTANT 重试中再次执行的处理器应显式使用 `idempotent="depends_on"`；不配置 `depends_on` 时无前置处理器限制。

处理器接收 `ApixEvent`；业务事件载荷位于 `event.context`。
`on_accepted`、`on_has_error`、`on_error`、`on_cancelled` 是可选异步通知回调，
执行顺序及事件接受规则由 Apixis 决定，不要将通知回调等同于业务成功确认。

`bus.unsubscribe(handler_name)` 使用模块内名称，只删除调用模块的对应注册；
`bus.unsubscribe()` 删除调用模块名对应的整组订阅。
`subscribe` 和 `unsubscribe` 均不接收 `group`，调用者不能手动指定订阅组。
默认 `missing_ok=True`，未知注册不报错；两种注销方式均要求能通过模块元数据清单确定调用点的源码归属。
注销完成会影响后续出队事件，已经出队并捕获处理器链的事件仍可能执行原处理器。
因此注销不能代替任务停止、资源协调和模块自有任务的等待。
需要等待所选处理器的已捕获调用及取消清理时，使用 `await bus.aunsubscribe(handler_name)`；
省略名称则注销并等待调用模块的整组订阅，包括该组的对象订阅。源码归属在调用时解析，
延后 await 或创建任务不会改变它。等待成功后再释放所选处理器独占使用的资源。
临时等待器的监听由 Apixis 单独管理，不属于这种模块订阅组；应退出等待器上下文或取消并等待其任务。

`bus.get_handler_meta(handler_name)` 和 `bus.is_registered(handler_name)` 默认查询调用模块的局部名称。
跨模块检查时显式指定 `module`，例如 `bus.is_registered("context.load", module="database")`。
查询返回的元数据保留完整名称；排序边界也保留完整名称。
名称中的点只是局部名称的一部分，传入已经带模块前缀的名称仍会再加一次前缀。
订阅的源码归属在调用 `subscribe` 时确定，延后应用装饰器或适配其他模块的方法不会改变它。

## 对象订阅

类方法通过 `bus` 声明，使用与 `bus.subscribe` 相同的局部事件名和事件来源模块参数：

```python
from alira.kernel.comlink import ApixEvent, bus
from alira.modules.agent.src.shared.events import AGENT_CONTEXT_LOAD_MESSAGES

@bus.subscriber
class ContextListener:
    def __init__(self, service):
        self.service = service

    @bus.handles(AGENT_CONTEXT_LOAD_MESSAGES, module="agent", background=False)
    async def handle_load(self, event: ApixEvent) -> None:
        await self.service.handle_load(event)
```

导入类时，`@bus.handles` 标记实例方法，`@bus.subscriber` 收集订阅声明。两种登记方式都无需先发现模块或启动内核即可导入类。

| 类装饰器 | 何时登记处理器 | 何时需要 Apixis 事件核心 |
| --- | --- | --- |
| `@bus.subscriber`（默认） | 显式调用 `bus.handle(listener)` 时 | 调用 `handle` 前须创建事件核心。仅构造对象无需事件核心。 |
| `@bus.subscriber(init=True)` | 对象的 `__init__` 成功返回后自动登记 | 构造带订阅声明的对象前须创建事件核心。登记失败会使对象构造失败。 |

登记处理器无需执行模块发现，也无需启动事件消费。需要异步资源的 Host 应使用默认方式，在 `startup()` 中等待资源就绪后调用 `bus.handle(listener)`，在 `shutdown()` 中先 `await bus.aunhandle(listener)`，再关闭资源。
对象登记失败时，本次新增订阅回滚，已打开的业务资源仍由模块的 `shutdown()` 清理。

`module` 是事件来源模块名或 glob，自动加到事件名和 `filter_event` 模式之前；
例如 `module="agent"` 与局部名 `context.load.messages` 组成 `agent.context.load.messages`。
订阅组由调用 `bus.handles` 的源码归属自动确定，不接受手工 `group` 或 `name`。
`@bus.handles` 执行时立即解析源码归属；源码所属的模块元数据清单缺失或无效时抛出 `ModuleLoadError`，无需先执行模块发现。
以后从其他模块登记同一类或对象不会改变声明处的源码归属。继承的方法保留其订阅声明所属模块的订阅组。

`between_handlers` 的字符串按订阅声明所属模块补齐处理器名称；`depends_on` 的字符串使用完整注册名，
例如 `depends_on="database.prepare"`，不会添加当前模块前缀。两者的方法引用均直接交给 Apixis 解析，
支持同类的未绑定方法与其他对象的绑定方法。处理器名称由 Apixis 按对象生成，不需要维护本地名称列表。
`bus.is_registered(listener.handle_load)` / `bus.get_handler_meta(listener.handle_load)`
直接按绑定方法查询，此时不传 `module`；传字符串时仍使用模块内局部名称。

`bus.unhandle(listener)` 同步移除对象的声明订阅，已捕获的调用仍可执行；
`await bus.aunhandle(listener)` 还会等待已捕获的处理链、取消通知和该处理器的后台任务结束。
等待成功返回后才能释放这些声明独占使用的资源。注销也可只传入一个绑定方法。
`bus.handle(listener.handle_load)` 可重新登记单个声明，其他方法的订阅保持独立。
手工 `subscribe` 的注册和业务自行创建的任务不在对象注销范围内。
不要在处理器内部等待自身注销；注销等待被取消时，应重试等待，完成后再释放资源。

每个具体子类都需要声明 `@bus.subscriber`，并独立选择是否使用 `init=True`。未标记的覆写方法会屏蔽父类订阅。
Alira 根据源码归属确定订阅组，Apixis 负责登记和清理。直接从 `alira.kernel.comlink` 导入的同名 Apixis 函数
保留上游行为，不会自动补齐模块前缀或订阅组。模块业务使用这里的 `bus` 封装。

## 标准处理器与公开类型

内核提供 dataclass 基类 `Request`、`Response`、`Notification`。
每个模块在 `src/shared/events.py` 中定义具体事件的数据结构；请求与响应使用可变 dataclass，
通知使用 `@dataclass(frozen=True, slots=True)`。基类不执行字段校验或字典到对象的自动转换。
`ReqRespDTO[RequestType, ResponseType]` 和 `NotificationDTO[NotificationType]` 提供泛型类型提示。
`method_comlink` 的通用扩展点仍使用自身的参数字典及 `ComlinkData`，不属于模块业务事件。

handler 是接收 `ApixEvent` 的普通异步函数或绑定方法，显式读取 Request 和写入 Response。
例如 database 的 [DatabaseHost](../../src/alira/modules/database/src/database_host.py)
在 `handle_load_messages` 中读取 `ContextLoadMessagesRequest`，通过 `_execute` 调用本模块拥有的
`StoreManager.query("list_messages", ...)` 并统一检查错误，再写入 `ContextLoadMessagesResponse`。
订阅声明和生命周期见[对象订阅](#对象订阅)。
直接声明事件契约提供方为前置模块的插件可导入相同 Request/Response 类型，用显式变量注解获得字段提示。
需要替换请求时使用 `set_request`，可用 `dataclasses.replace` 保留其他字段。
标准 handler 读取执行时的当前请求，异常与取消直接交给 Apixis，不写入成功响应。

## 发布与完成确认

`post_event` 和 `post_and_wait` 都须遵守[定向发送与自身事件](#定向发送与自身事件)的方向限制。
`post_event` 和 `post_and_wait` 的 `event_name` 传模块内名称；发布模块由**调用接口处的源码文件**自动识别。
例如 agent 模块发布 `event_name="context.load.messages"`，实际事件名为 `agent.context.load.messages`。
接口不接收发布模块参数。识别规则与订阅组相同，无法确定源码归属时同步抛出 `ModuleLoadError`。

源码归属在接口调用时解析，然后返回上游协程；直接 await、延迟 await 或交给 `asyncio.create_task` 均保留原调用点。
处理器、predicate 和返回事件看到的始终是完整事件名。业务辅助函数内部调用 bus 时，以该辅助函数的源码归属为准。

| 接口 | 返回时已完成的内容 |
| --- | --- |
| `await bus.post_event(event_name=..., context=..., event_type=...)` | 事件进入队列，可能等待队列容量；不表示处理或保存完成 |
| `await bus.post_and_wait(event_name=..., context=..., time_out=...)` | 这次发布的同一个事件完成前台事件处理，按 `event_id` 关联 |
| `bus.get_handler_meta(name, module=...)` / `bus.is_registered(name, module=...)` | 查询指定模块的局部注册名，不创建 Apixis 事件核心；省略 module 使用调用模块 |
| `bus.get_event_runtime_status()` | 在所属循环读取不可变运行时状态，不启动或创建 Apixis 事件核心 |

事件类别默认 `EventType.DEFAULT`；还可使用 `IMPORTANT`、`TRANSIENT`、`WORKFLOW`、`LIFECYCLE`、`INFO`、`WARNING`、`ERROR`。
`event_type` 支持单个 `EventType` 或非空类别集合，例如 `{EventType.IMPORTANT, EventType.TRANSIENT}`。
Apixis 将类别集合保存为 `frozenset`；通过 `event.is_type(EventType.IMPORTANT)` 查询类别，兼容单个类别与类别集合。
类别不能替代明确的业务事件名称、事件载荷约定和完成协议。

IMPORTANT 事件在前台处理链结束后若仍未接受且未取消，会携带同一事件 ID、载荷、`seen` 和错误记录重新排到队尾；
每次出队重新匹配处理器。消费方在业务所需的确认点显式调用 `event.accept()`，写入 `result` 不会自动接受事件。
`post_event` 仍只等待入队；`post_and_wait` 和 `point="processed"` 等待器等待事件被接受且该次剩余前台回调结束，
`point="received"` 等待器可以观察尚未接受的事件。IMPORTANT 不提供持久化或业务恰好执行一次保证。
没有接受方时事件会持续重试，调用方超时或取消也不会停止已入队事件的重试。

`post_and_wait` 返回 `ApixEvent | None`。拿到 event 后应检查 `event.has_error` 和 `event.error_stack`，
普通处理器异常会记录在事件上，不能仅以调用正常返回作为业务成功依据。
等待只覆盖此事件的前台事件处理，不等待后台事件处理器，也不等待处理器另行发布的事件。
必须确认完成的副作用应由前台事件处理器完成，或另行定义业务回复。

`time_out` 同时约束入队等待和前台事件处理，超时抛 `TimeoutError`。
已入队事件在调用方超时或取消后不会自动撤回，也不会因此停止它的处理器。
匹配事件在前台事件处理完成前被取消时返回 `None`；Apixis 事件核心关闭可取消已入队事件，尚未入队的发布会被拒绝。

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

返回事件为 `None` 或事件已标记 `cancelled` 时抛出 `asyncio.CancelledError`；前台事件处理失败时抛出 `RuntimeError`，
错误信息保留完整事件名、`seen`、Apixis `error_stack` 和取消标记。成功时原样返回 DTO 的 `result`，
空列表、空字典和 `None` 均有效。调用方负责业务结果的类型检查。
该方法只读取事件，不修改它、不重试，也不改变总线原有的事件返回约定或超时行为。
响应默认值为 `None`，它也可以是有效结果；业务接口约定需要判断是否有消费者响应时，应自行约定结果类型，
不能仅用结果真假判断成功。比如历史加载要求 `ContextLoadMessagesResponse`，其中 messages 为空列表表示已成功加载空历史。

普通通知按下列方式发布；如果需要等待前台事件处理，将 `post_event` 改为 `post_and_wait`，仍使用同一事件载荷模型：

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

等待器上下文进入即完成等待器注册，不需要额外 `sleep(0)`。如需发布请求，必须在等待器上下文进入后发布，
再等待回复；回复早于 `wait()` 到达也会保留。仅构造等待器上下文对象不注册。

`await bus.wait_event(event_name, module=..., ...)` 执行时注册并立即等待；仅创建该协程，或调用
`asyncio.create_task(...)`，都不能保证下条语句执行前已经注册。两个接口都不重放已经捕获处理器链的事件。

| 等待参数 | 等待行为 |
| --- | --- |
| `module: str` | 必填的事件来源模块名或 glob；添加到所有事件名和排除模式之前 |
| `event_name: str` | 等待一个模块内、区分大小写的 glob 模式，返回单个 event |
| `event_name: list[str] \| set[str]` | 等所有模式首次匹配后返回以完整模式名为键的字典；单项集合也返回字典 |
| `point="received"` | 普通前台事件处理器执行前观察事件 |
| `point="processed"` | 普通前台事件处理器执行后观察事件；不等待后台事件处理器 |
| `filter` | 模块内排除模式，字符串或字符串列表 |
| `predicate` | 在所属循环同步检查 event；为假则忽略，为异常则使等待失败 |
| `time_out` | 从注册起计时；`None` 无截止，非正值立即过期 |

一条事件可匹配多个重叠模式，predicate 也可能对同一事件执行多次。
每个模式保留首次匹配结果，后来的事件不覆盖它。普通事件名无法区分同名并发请求；
请求与回复的业务约定应使用关联 ID、专属回复名或 predicate 匹配请求身份。
例如 `event_name=["started", "completed"], module="worker"` 的结果键为
`"worker.started"` 和 `"worker.completed"`。等待器的事件来源限定不改变其清理和注册时机。

`expect_event` 的截止时间包含等待器上下文内发布和其他工作的耗时，但不会中断整个等待器上下文中的任意业务代码。
`waiter.wait()` 不重置截止时间，不能向它再次传入 `time_out`。
要限制整个流程，使用外层 `asyncio.timeout(...)`。

完成、超时、取消和等待器上下文退出会释放等待器监听及定时器；超时抛 `TimeoutError`。
匹配事件取消或 Apixis 事件核心关闭时返回 `None`，即使集合已经部分匹配。
显式关闭等待器或取消等待任务则抛 `CancelledError`。
收到的 `ApixEvent` 仍是原可变事件对象，不是结果副本；处理器修改事件接口约定内的数据，等待者只读取。

## 方法扩展点

`method_comlink(extension_point, extension_name=None, time_out=None)` 用于异步函数，
`extension_point` 为 `"entry"`、`"exit"` 或 `"both"`。内核从 `@method_comlink(...)` 所在源码文件向上定位
`module.yaml`，自动使用模块元数据清单中的模块名作为事件名前缀，无需传入模块名，
不依赖模块注册状态、固定源码目录或 Python 包名前缀。
它发布 `<module>.<extension_name>.entry` / `.exit`，未指定扩展名时使用被装饰函数名。

```python
from alira.kernel.comlink import method_comlink

@method_comlink("both")
async def compute(value: int) -> int:
    return value * 2
```

源码归属在装饰时从源码所属的 `module.yaml` 确定，调用时复用事件名。可直接导入并装饰函数，
无需执行模块发现、创建模块实例或启动 Apixis 事件核心。函数可在 `startup()` 中调用。
源码归属由应用装饰器的位置决定，在 A 模块中装饰从 B 模块导入的函数，事件的源码归属为 A。
被装饰函数定义在哪里、之后由谁调用都不改变源码归属。模块不支持嵌套。
装饰处源码向上找不到有效模块元数据清单时，装饰即抛出 `ModuleLoadError`，不会发布事件或执行函数。

处理器收到的 `event.context` 同样是 `ReqRespDTO`，请求与扩展响应分开保存：

| 扩展点 | `get_request(event)` | `get_result(event)` |
| --- | --- | --- |
| entry | `point="entry"`、原始 `args` 和 `kwargs` | 可修改的 `ComlinkData`，初始参数与请求一致 |
| exit | `point="exit"`、实际调用使用的 `args`/`kwargs`、原始 `returns` | 可修改的 `ComlinkData`，初始 `returns` 为方法结果 |

入口处理器调整响应中的 `args`、`kwargs`；设置 `refuse=True` 时跳过被装饰函数并返回响应的 `returns`。
出口处理器调整响应的 `returns`。也可用 `set_result` 替换整个 `ComlinkData`。
request 最初描述该扩展点的参数和返回值，插件可以修改或替换它。
实际调用仍由 result 中的 `ComlinkData` 控制：通过它修改参数、拒绝调用或替换返回值。
替换 request 中的参数字段不会自动替换 `ComlinkData`；入口响应的 kwargs 字典独立于请求的 kwargs 字典，
嵌套业务对象保持共享引用。装饰器只发布扩展事件，不注册 handler，因此不需要另加 handler 名称前缀。
返回的 DTO 或扩展响应类型不符时抛 `TypeError`。

底层 `post_and_wait` 的超时向外抛 `TimeoutError`，不自动重试。
返回事件为 `None` 或已标记取消时记录异常说明并使用该扩展点原始扩展事件载荷继续；事件有处理错误时记录警告，
仍读取处理后的扩展事件载荷。因此扩展错误不保证阻止原方法执行，不能将此装饰器当作强制鉴权边界。

实现依据：[通信 facade](../../src/alira/kernel/comlink/bus.py)、
[事件模型](../../src/alira/kernel/comlink/event.py)、
[扩展点](../../src/alira/kernel/comlink/decorator.py)、[接口回归测试](../../tests/kernel/test_comlink.py)。
模块前缀与自动分组的行为测试见 [bus 回归测试](../../tests/kernel/test_bus.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 源码归属 | 源码文件所属的 Alira 模块，由其祖先目录中的 `module.yaml` 确定；与之后由谁调用该代码无关。 |
| 定向发送 | 业务契约指定另一模块提供服务或接收通知。事件名称仍由发布方的源码归属确定。 |
| Apixis 事件核心 | Apixis 提供的事件队列、处理器注册表和调度运行状态，由 Alira 内核统一启停。 |
| 事件载荷 | `ApixEvent.context` 中的 `ReqRespDTO` 或 `NotificationDTO` 对象；不同于等待器的异步上下文管理器。 |
| 前台事件处理 | 按处理器顺序等待执行的事件处理阶段；`post_and_wait` 等待该阶段，不等待另行启动的后台处理器。 |
| 后台事件处理器 | 通过 `background=True` 注册、不会阻塞后续处理器派发的处理器；其完成不包含在前台事件处理完成中。 |
| 运行时包名 | `alira.modules.<module.yaml 中的模块名>`；模块发现流程把当前部署已登记的模块映射到这个包名，与仓库目录名无关。 |
