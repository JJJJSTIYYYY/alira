# Agent 模块

[返回模块文档](../README.md)

agent 提供生成上下文创建、消息类型、模型适配与会话消息读写约定。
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
`shutdown()` 通过 `await bus.aunhandle(host)` 注销并等待已捕获调用及其会话消息历史加载完成，再停止 Host。
Host 不执行或关闭生成上下文。
agent 声明 database 为前置模块，数据库会话消息处理器在生成请求入口之前就绪。

有效会话身份会触发会话消息历史加载，并缓存新建对象；同一会话再次新建时替换会话生成缓存引用，
不改变旧对象的状态。没有有效会话身份时不加载会话消息历史、不写入会话生成缓存。
`unsuspend=True` 且会话生成缓存对象为 suspended 时，将其转为 pending 后返回同一对象，
保留已有生成上下文和运行状态，忽略新输入与配置，不启动执行。
否则构造新的 pending 对象，并要求提供配置。
身份、配置和消息对象使用借用引用；消息列表、生成上下文容器、运行状态和队列由每个新对象独立持有。

## 事件接口约定

所有请求与响应类型定义在 `agent/src/shared/events.py`，外部模块可直接导入：

| 事件 | Request | Response |
| --- | --- | --- |
| `generation.create` | `GenerationCreateRequest` | `GenerationCreateResponse(generation)` |
| `context.load.messages` | `ContextLoadMessagesRequest` | `ContextLoadMessagesResponse(messages)` |
| `context.save.messages` | `ContextSaveMessagesRequest` | `ContextSaveMessagesResponse(saved)` |

事件均通过 `ReqRespDTO` 携带类型对象。标准 handler 读取执行时的请求，只写入响应，保留请求供插件观察。
请求与结果处理遵循[通信接口](../communication.md)的通用约定。

`context.load.messages` 的请求包含 `user_uid`、`conversation_uid`、`platform` 和
`previous_response_id`。处理器使用 `set_result(event, ContextLoadMessagesResponse(messages))`
写入按分支顺序排列的消息列表；空列表有效。压缩消息按用于定位压缩消息的普通节点锚点插入，不按创建时间重排。
加载失败会保留处理器错误信息并中止请求；五秒超时或取消会向调用方传播。
超时和取消不会撤回已入队的事件，也不会自动停止已开始的处理器。

## 显式保存消息

[`save_messages(messages, identity)`](../../../src/alira/modules/agent/src/helper/message_helper.py)
发布 `context.save.messages`，请求包含
`user_uid`、`conversation_uid`、`platform` 和 `messages`。调用者先填好消息所属节点、父消息节点和生成标识，
保存辅助函数不修改借用的消息，前置请求插件可以修改消息或替换保存请求。
DatabaseHost 使用处理器执行时的请求，将普通消息写入普通消息表，将压缩消息独立保存；
压缩消息的 `parent_id` 表示压缩前缀最后一个普通节点。
辅助函数等待前台事件处理结束后，根据 `seen` 非空、无 `error_stack` 且未取消判定处理成功，正常返回 `None`。
响应内容不参与成功判定；`accepted` 只控制后续处理器是否执行。
数据库处理器按消息逐条提交，后续失败不会回滚之前的写入。
加载和保存均使用五秒等待期限；超时不撤回已接纳的写入。

创建 pending Generation 不会自动保存当前输入，调用者应在准备消息标识后显式保存。
事件与存储范围见 [Database 接口](../database/README.md)。AgentLoop 不属于当前模块运行入口，
模型执行和循环持久化事件尚未接入模块生命周期。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 生成上下文 | `Generation` 对象，保存一次生成使用的消息、配置、运行状态和流队列；创建该对象不启动模型执行。 |
| 会话生成缓存 | `GenerationManager` 按有效会话身份保存的 `Generation` 引用，用于创建替换或恢复 suspended 对象；不是数据库消息缓存。 |
