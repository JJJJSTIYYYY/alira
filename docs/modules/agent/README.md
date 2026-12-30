# Agent 模块

[返回模块文档](../README.md)

agent 提供生成上下文、Apixis 执行图、模型适配和会话消息读写接口。
[`module.yaml`](../../../src/alira/modules/agent/module.yaml) 声明 `database` 为前置模块；
内核先启动数据库，再由 [`main.py`](../../../src/alira/modules/agent/main.py) 启用生成请求处理器。

业务配置见[agent 配置](../../guides/configuration.md#agent)。

## 模型决策

[`AliraBot.decide`](../../../src/alira/modules/agent/src/core/bot/alira_bot.py)
复用 `generate_json` 生成结构化输出，解析末尾的 JSON 内容块并返回
[`Decision(rationale, decision)`](../../../src/alira/modules/agent/src/shared/model/message.py)。
输出模板将 `rationale` 放在 `decision` 之前，引导非思考模型先依据会话消息上下文说明理由再选择；
模板顺序不保证模型实际输出的字段顺序或决策准确性。

在已绑定的 `generation_context` 中，使用已配置的 bot 和消息列表调用：

```python
from alira.modules.agent.src.shared.model.message import DecisionChoice

result = await bot.decide(context, choices=[
    DecisionChoice("reply", "上下文足以回答。"),
    DecisionChoice("clarify", "缺少必要信息，需要澄清。"),
])
```

`choices` 的 `decision` 值应互不重复；模型返回值由 schema 限定为这些值，
`description` 用于说明各选项。省略 `choices` 或传入空列表表示开放决策。
`system_prompt` 沿用 `generate_json` 的规则，位于绑定角色提示词和历史之前；输入列表不修改。
调用不提供业务工具，默认不追加 JSON 重试，生成错误和取消直接向调用方传播。
可通过关键字参数 `max_retries`、`api_key`、`max_tokens`、`reasoning`、
`reasoning_effort`、`extra_headers`、`extra_body` 和 `previous_response_id`
配置本次生成，语义与 `generate_json` 一致。`max_tokens` 未指定时沿用 profile 默认值，
显式传入 `None` 或 `omit` 时保留相应语义。
返回前完整消费并关闭生成资源；`get_last_completed_message()` 保留完整助手消息及用量，
须在下一次让出事件循环前读取，不能依靠它隔离同一 bot 上的并发调用结果。

## 创建生成上下文

[`GenerationManager.create_generation`](../../../src/alira/modules/agent/src/manager/generation_manager.py)
构造并返回状态为 `pending` 的 `Generation` 生成上下文，
包含历史与当前输入、配置、初始运行状态和独立的流队列，不调用模型、不启动循环或后台任务。
`AgentHost` 使用 `@bus.subscriber` 和 `@bus.handles(..., module="*")` 声明 `generation.create` 标准处理器。
处理器读取请求并委托其拥有的 `GenerationManager` 创建生成上下文，再写入响应；会话生成缓存由 manager 持有。
`AgentModule.startup()` 启用 Host 后通过 `bus.handle(host)` 登记，
`shutdown()` 通过 `await bus.aunhandle(host)` 注销并等待已捕获的创建、执行请求及其前台读写结束，再停止 Host。
agent 声明 database 为前置模块，数据库会话消息处理器在生成请求入口之前就绪。

有效会话身份会触发会话消息历史加载，并缓存新建对象；同一会话再次新建时替换会话生成缓存引用，
不改变旧对象的状态。没有有效会话身份时不加载会话消息历史、不写入会话生成缓存。
`unsuspend=True` 且会话生成缓存对象为 suspended 时，将其转为 pending 后返回同一对象，
保留已有生成上下文和运行状态，忽略新输入与配置，不启动执行。
否则构造新的 pending 对象，并要求提供配置。
身份、配置和消息对象使用借用引用；消息列表、生成上下文容器、运行状态和队列由每个新对象独立持有。

## 执行生成

在调用模块的 `required_modules` 中直接声明 `agent`，从该模块源码内发布以下请求。
示例中的 `config` 使用 [Config](../../../src/alira/modules/agent/src/shared/model/controller.py)。
传入有效会话身份前，需要先创建用户和会话。

```python
from alira.kernel.comlink import ReqRespDTO, bus, get_result
from alira.modules.agent.src.shared.events import (
    AGENT_GENERATION_CREATE, AGENT_GENERATION_RUN,
    GenerationCreateRequest, GenerationRunRequest,
)
from alira.modules.agent.src.shared.model.message import AliraUserMessage, TextContent


async def reply(config, text, identity=None):
    created = await bus.post_and_wait(
        event_name=AGENT_GENERATION_CREATE,
        context=ReqRespDTO(request=GenerationCreateRequest(
            inputs=AliraUserMessage(content=[TextContent(text)]),
            identity=identity, config=config,
        )),
    )
    generation = get_result(created).generation
    completed = await bus.post_and_wait(
        event_name=AGENT_GENERATION_RUN,
        context=ReqRespDTO(request=GenerationRunRequest(generation, stream=False)),
    )
    return get_result(completed).result.response
```

`generation.run` 只接收 `pending` 的生成上下文，开始时转为 `running`，拒绝并发或重复执行同一对象。
每次执行独立创建 [Agent 图](../../../src/alira/modules/agent/src/core/graph/agent_graph.py)
和 bot，退出时释放图及订阅。主 Agent 和子 Agent 共用三种[节点](../../../src/alira/modules/agent/src/core/graph/nodes.py)。

1. `context_prepare` 只执行一次。通过 `loop.prepare` 接收插件对模型历史、系统提示词、工具声明与生成参数的调整。
   从 `generation.loop_parameter["context"]["role_definition"]` 绑定角色。每次推理前读取当前目标和待办事项。
   系统提示词、角色、目标和待办信息仅用于推理。
2. `context_summary` 在首次推理前和每批工具结果返回后检查最近一条助手消息的 `usage.total`。
   用量占模型窗口比例严格超过 `compress_trigger` 时，取消息数乘 `compress_rate` 向下取整作为初始分割点，
   再保留最近用户输入及完整工具交互。任一比例为零会禁用压缩。缺少用量或窗口时跳过主动压缩。
3. `llm_call` 调用 `AliraBot`。普通回答保存后结束。有工具调用时，先通过 `loop.tools` 等待完整结果，
   校验调用 ID 和顺序，再将助手消息及整批结果一起交给保存接口，随后回到压缩节点。

调用模块通过 `GenerationRunRequest.tools` 传入允许使用的 `FunctionTool` 声明，默认为空。
工具执行模块须自行订阅 `agent.loop.tools` 并负责授权、执行和超时。
前台处理器通过 `get_request(event).tool_calls` 读取调用，使用
`set_result(event, LoopToolsResponse(messages))` 返回按调用顺序排列的 `AliraToolMessage`。
未收到响应时执行失败。声明工具不会自动启动工具管理器。
可参考[函数工具与消息回读测试](../../../tests/integration/test_agent_graph_persistence.py)。

默认 `stream=True`。调用方可在等待执行请求期间并发读取 `generation.stream_pipe`。
队列中的 `LoopStream(llm_call, event)` 携带从 1 开始的调用序号和原生模型事件。
模型的 `finish` 只结束本次模型调用。流式执行退出时写入 `None`，最终成功与否以执行请求结果为准。
`stream=False` 直接等待完整回复，不向队列写入。成功时状态为 `finished`，
响应的 `result` 包含生成上下文、最终回答、有效历史及普通模型调用次数。

`max_llm_calls` 限制成功的普通模型调用次数。每次请求使用剩余的 `max_output_tokens` 作为输出上限，
并可通过 `parameters.max_tokens` 进一步调低。只有模型报告的 `usage.output` 会从总额度扣除。
压缩调用独立于普通调用预算。达到上限时仍完成最后一批工具并保存结果，若还需要模型调用则结束并报错。

`max_llm_retries` 限制本轮额外尝试总数。上下文溢出会尝试压缩后重试，无可压缩前缀时传播原错误。
限流后等待五秒，无效输出直接重试。已向队列发送事件后不重放同一次调用。
工具、压缩和保存失败直接终止执行。执行出错或图取消时状态为 `aborted`。
调用方取消等待或等待超时不会撤回总线已接纳的请求，也不会回滚已完成的保存。

## 事件接口约定

请求与响应类型定义在 [agent/src/shared/events.py](../../../src/alira/modules/agent/src/shared/events.py)。

| 事件 | Request | Response |
| --- | --- | --- |
| `generation.create` | `GenerationCreateRequest` | `GenerationCreateResponse(generation)` |
| `generation.run` | `GenerationRunRequest` | `GenerationRunResponse(result)` |
| `loop.prepare` | `LoopPrepareRequest` | 前台插件就地修改或替换请求 |
| `loop.tools` | `LoopToolsRequest` | `LoopToolsResponse(messages)` |
| `context.load.messages` | `ContextLoadMessagesRequest` | `ContextLoadMessagesResponse(messages)` |
| `context.save.messages` | `ContextSaveMessagesRequest` | `ContextSaveMessagesResponse(saved)` |

事件均通过 `ReqRespDTO` 携带类型对象。标准 handler 读取执行时的请求，只写入响应，保留请求供插件观察。
请求与结果处理遵循[通信接口](../communication.md)的通用约定。

`context.load.messages` 的请求包含 `user_uid`、`conversation_uid`、`platform` 和
`previous_response_id`。处理器使用 `set_result(event, ContextLoadMessagesResponse(messages))`
写入按分支顺序排列的消息列表，空列表有效。模型使用的压缩历史由 Agent 在准备阶段组装。
加载失败会保留处理器错误信息并中止请求；五秒超时或取消会向调用方传播。
超时和取消不会撤回已入队的事件，也不会自动停止已开始的处理器。

## 会话消息保存

[`save_messages(messages, identity)`](../../../src/alira/modules/agent/src/helper/message_helper.py)
发布 `context.save.messages`，请求包含
`user_uid`、`conversation_uid`、`platform` 和 `messages`。调用者先填好消息所属节点、父消息节点和生成标识，
保存辅助函数不修改借用的消息，前置请求插件可以修改消息或替换保存请求。
DatabaseHost 使用处理器执行时的请求，将普通消息写入普通消息表，将压缩消息独立保存；
压缩消息的 `parent_id` 指向写入时的分支末端，后续生成的消息接在压缩节点下。
辅助函数等待前台事件处理结束后，根据 `seen` 非空、无 `error_stack` 且未取消判定处理成功，正常返回 `None`。
响应内容不参与成功判定；`accepted` 只控制后续处理器是否执行。
数据库处理器按消息逐条提交，后续失败不会回滚之前的写入。
加载和保存均使用五秒等待期限；超时不撤回已接纳的写入。

创建生成上下文时不保存输入。执行时，有效会话只接收新的用户消息和运行时系统提示词，已有历史由创建请求加载。
图自动为当前用户输入分配消息节点并保存，调用者无需重复写入。无有效会话身份时可使用内存中的完整历史，不读写数据库。

同一轮的助手和工具消息共用一个节点及其外部父节点。压缩后以新节点继续，避免回指自身。
摘要的 `extensions.retained_from_uid` 标识第一条保留消息。
[历史裁剪](../../../src/alira/modules/agent/src/helper/context_helper.py)将最新摘要放在保留消息之前，跳过旧摘要。
如果准备插件改写了模型历史，本轮摘要只留在内存中，避免将临时上下文写入会话分支。
事件与存储范围见 [Database 接口](../database/README.md)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 生成上下文 | `Generation` 对象，保存一次生成使用的消息、配置、运行状态和流队列；创建该对象不启动模型执行。 |
| 会话生成缓存 | `GenerationManager` 按有效会话身份保存的 `Generation` 引用，用于创建替换或恢复 suspended 对象；不是数据库消息缓存。 |
| 有效历史 | 本次交给模型的消息序列，包含最新压缩摘要与保留的消息，不含运行时系统提示词。 |
