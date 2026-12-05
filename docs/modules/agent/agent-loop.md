# Agent loop 接入

[返回模块指南](README.md)

[AgentLoop](../../src/alira/modules/agent/src/core/loop/agent_loop.py) 使用普通异步循环组织模型与工具调用，
复用 `AliraBot` 的模型协议、流组装和压缩能力。它不创建或执行 Apixis graph。
循环通过内核 `bus` 发布公开事件，既不访问 Tool、Database 的内部服务，也不启动这些模块。

## Agent 模块内部调用

先配置 `AliraBot` 的 provider、model、角色、工具 schema 和工具权限，再创建循环。
以下函数放在 Agent 模块内部；传入的消息包含当前用户输入，历史加载也可交给准备事件处理器。

```python
import asyncio

from alira.modules.agent.src.core.loop import AgentLoop
from alira.modules.agent.src.shared.model.generation import Generation


async def respond(bot, identity, messages):
    generation = Generation(identity=identity)
    loop = AgentLoop(bot, max_llm_calls=32)
    async with asyncio.timeout(120):
        result = await loop.run(
            messages,
            generation=generation,
            parameters={"reasoning": False},
            stream=True,
        )
    return result
```

内核必须已注册 Agent 的真实源码目录并启动事件总线，bus 才能识别循环内发布调用的模块归属。
循环不注册订阅、不创建后台任务，也没有需要额外调用的 start/stop。
调用方拥有 `run()` 任务，在所属模块关闭时取消并等待它；订阅方在自己的 `startup()` 注册、
在 `shutdown()` 注销处理器并等待自有任务完成。详细规范见[声明与生命周期](declaration-lifecycle.md)。

一个循环独占一个 bot，同时只能执行一次 `run()`；不同会话并发使用不同的循环和 bot。
运行期间不要从其他位置调用同一个 bot，流式完成结果保存在 bot 实例上。
每次调用使用新的 `Generation`。准备、模型调用、压缩和事件处理均绑定同一个 generation context，
退出后恢复原 context。最终持久化扩展点完成后标记 `finished`；错误或取消标记 `aborted`。

`LoopResult` 包含最终 `response`、当前有效历史 `messages` 和普通模型调用次数 `llm_calls`。
固定 system prompt 和 bot 自己绑定的角色提示词不进入该历史，也不交给持久化扩展点。
调用列表与已有消息对象不会被循环修改；结果中的对象与事件共享，应只读消费。

## 公开事件契约

其他模块只导入 `alira.modules.agent.src.shared` 的事件和类型，运行时数据通过事件交付。
目前这里定义的是核心循环的扩展点；Agent 的模块级请求入口、Tool 与 Database 的订阅实现尚未接入。

| 事件常量 | payload | 处理器职责与完成含义 |
| --- | --- | --- |
| `AGENT_LOOP_PREPARE` | `LoopPrepare` | 每次运行一次；允许补充或替换历史、system prompt、调用参数。可接入历史加载、工作区、技能与文档 |
| `AGENT_LOOP_TOOLS` | `LoopTools` | 执行 `execution.tool_calls`，把完整结果赋给 `execution.result`；返回时该批工具执行完成 |
| `AGENT_LOOP_PERSIST` | `LoopPersist` | 消费新生成的模型、工具或压缩消息；处理器负责实际存储及其完成保证 |
| `AGENT_LOOP_STREAM` | `LoopStream` | 消费带 generation 和本轮调用序号的原生 `AliraMessageEvent`；不修改事件内容 |

这些事件均使用 `post_and_wait`，由 Apixis 按事件 ID 关联完成，必须由**前台处理器**提供准备结果、
工具结果或持久化确认。处理器失败会中止循环；循环不自动重放事件。并发运行使用独立 payload，
不以事件名称判断某次调用的结果。等待者只读取结果，不修改收到的事件。

事件常量保存模块内名称，如 `AGENT_LOOP_TOOLS = "loop.tools"`；Agent 发布时由 bus 自动加上 `agent.`，
其他模块订阅时指定 `module="agent"`。订阅组自动归属处理器注册处所在模块。

没有准备处理器时直接使用输入；没有持久化处理器时结果仅存在内存中；没有流式观察者时仍正常消费模型流。
这些扩展点的完成不表示未接入的服务已完成工作。用户输入本身的保存由调用方或准备处理器负责。

工具执行没有处理器时，`ToolExecution.result` 保持 `ModuleNotLoaded("tool")`，循环抛出
`ModuleNotLoadedError`，不会把缺少结果的工具调用再次发给模型。提供方必须返回与请求相同数量、
相同顺序且 `call_id` 一一匹配的 `AliraToolMessage`。工具失败可按工具模块自己的契约抛错或返回错误结果。
循环为结果的副本填写身份、generation 和节点信息，不修改收到的工具结果对象。
工具授权、参数校验、并发策略、执行超时和工具资源清理由执行模块负责。

处理器示例，放在提供工具能力的模块内部：

```python
from alira.kernel.comlink import bus
from alira.modules.agent.src.shared import AGENT_LOOP_TOOLS, LoopTools
from alira.modules.agent.src.shared.model.message import AliraToolMessage, TextContent


async def execute_demo(event):
    request: LoopTools = event.context
    results = []
    for call in request.execution.tool_calls:
        if call.name != "demo":
            raise ValueError(f"Unsupported tool: {call.name}")
        results.append(AliraToolMessage(
            call_id=call.call_id,
            name=call.name,
            content=[TextContent("Demo completed.")],
        ))
    request.execution.result = results


# 在提供方模块的 startup() 中执行；实际模型还需绑定对应的 demo schema。
bus.subscribe(
    AGENT_LOOP_TOOLS, module="agent", name="demo.execute", exist_ok=False,
)(execute_demo)
# 在该模块的 shutdown() 中执行 bus.unsubscribe()。
```

`LoopPersist.messages` 是本次新增消息的元组。普通模型和工具结果的 `context` 为 `None`；
压缩时，`context` 是“摘要 + 保留消息”的完整替换上下文。存储方必须保存这个顺序或单独记录压缩边界，
不能把摘要直接追加在保留消息之后再按最后一个摘要截取，否则重新加载会丢失保留部分。
持久化事件不提供跨模型、工具和数据库的事务，也不回滚已经完成的副作用。

## 循环、预算与压缩

每轮先生成并交付持久化，再检查完整模型结果中的 `ToolCall`。有调用则请求工具、保存结果，
然后进入下一轮；没有调用则返回最终回答。`stream=False` 使用 `AliraBot.invoke`；
`stream=True` 使用 `AliraBot.stream`，原样交付各个原生事件，不重新解析文本、思考或工具片段。
流式 `finish` 只代表一次模型响应结束，不代表工具执行、持久化或整个循环结束。
每个流式事件等待前台观察者完成后再继续消费，提供背压。

`max_llm_calls` 默认 32，只计算普通模型调用。最后一次模型请求的工具仍执行并交付持久化，
随后若还需要模型调用则抛出 `LoopLimitError`。异常的 `result` 保留完整工具往返及调用次数；
调用方可以明确决定是否使用其历史和新的 `Generation` 继续运行。

下一次普通模型调用前，以**本次运行最近一次普通模型响应**的 `Usage.total` 与模型
`max_context_window.default_value` 的比值判断压缩，默认严格大于 0.8 时触发。
不通过字符数估算，也不搜索旧响应累加 usage。缺少 usage 或有效窗口时不主动压缩。
`compress_trigger=None` 禁用；`0` 表示任意正 usage 都满足阈值。

`keep_tail_messages` 默认 8，用来计算初始切分位置；现有 divider 会调整边界以保留最新输入和完整工具交换。
没有可压缩前缀时跳过。摘要使用 `AliraBot.compress`，默认 `CompressedContext`，
`compress_schema=None` 可选择自由文本。摘要写入压缩消息，再交付持久化扩展点。
压缩调用不计入普通模型预算。既有历史从最新 `__COMPRESSOR__` 消息开始使用。

`GenerationOptions` 提供 api_key、max_tokens、reasoning、reasoning_effort、extra_headers、extra_body，
语义沿用 `AliraBot`，同时用于普通生成和压缩。循环发送完整历史，不接受服务端 `previous_response_id`。

## 失败、取消与恢复

模型和压缩异常直接传播，底层 SDK 的重试策略仍生效；循环不自行猜测 HTTP 错误是否为上下文超限，
也不自动重试工具或降级裁剪历史。超限错误由调用方决定是否调整输入、模型或预算后重新运行。

用外层 `asyncio.timeout` 限定整个运行时间。取消或失败会关闭当前模型流并恢复 generation context。
取消事件等待不会撤回已经入队的事件，也不会取消已开始的工具或存储处理器；这些任务由所属模块管理，
调用方收到取消不代表其副作用已停止。不要立即重放有副作用的请求。
总线完成与取消语义见[通信接口](communication.md)。
