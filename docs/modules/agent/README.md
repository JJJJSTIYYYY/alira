# Agent 模块

[返回模块文档](../README.md)

agent 提供生成上下文创建、消息类型、模型适配与上下文读写契约。
[`module.yaml`](../../../src/alira/modules/agent/module.yaml) 声明 `database` 为前置模块；
内核先启动数据库，再由 [`main.py`](../../../src/alira/modules/agent/main.py) 启用生成请求处理器。

业务配置见[agent 配置](../../guides/configuration.md#agent)。

## 创建生成上下文

[`GenerationManager.create_generation`](../../../src/alira/modules/agent/src/manager/generation_manager.py)
构造并返回状态为 `pending` 的 `Generation` 上下文，
包含历史与当前输入、配置、初始运行状态和独立的流队列，不调用模型、不启动循环或后台任务。
`AgentHost` 使用 `@bus.subscriber` 和 `@bus.handles(..., module="*")` 声明 `generation.create` 标准处理器。
处理器读取请求并委托其拥有的 `GenerationManager` 创建上下文，再写入响应；会话缓存由 manager 持有。
`AgentModule.startup()` 启用 Host 后通过 `bus.handle(host)` 登记，
`shutdown()` 通过 `await bus.aunhandle(host)` 注销并等待已捕获调用及其历史加载完成，再停止 Host。
Host 不执行或关闭生成上下文。
agent 声明 database 为前置模块，数据库上下文处理器在生成请求入口之前就绪。

有效会话身份会触发历史加载，并缓存新建对象；同一会话再次新建时替换缓存引用，
不改变旧对象的状态。没有有效会话身份时不加载历史、不缓存。
`unsuspend=True` 且缓存对象为 suspended 时，将其转为 pending 后返回同一对象，
保留已有上下文和运行状态，忽略新输入与配置，不启动执行。
否则构造新的 pending 对象，并要求提供配置。
身份、配置和消息对象使用借用引用；消息列表、上下文容器、运行状态和队列由每个新对象独立持有。

## 事件契约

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
写入按分支顺序排列的消息列表；空列表有效。压缩消息按锚点插入，不按创建时间重排。
加载失败会保留处理器错误信息并中止请求；五秒超时或取消会向调用方传播。
超时和取消不会撤回已入队的事件，也不会自动停止已开始的处理器。

## 显式保存消息

[`save_messages(messages, identity)`](../../../src/alira/modules/agent/src/helper/message_helper.py)
发布 `context.save.messages`，请求包含
`user_uid`、`conversation_uid`、`platform` 和 `messages`。调用者先填好消息的节点、父节点和生成标识，
保存辅助函数不修改借用的消息，前置请求插件可以修改消息或替换保存请求。
DatabaseHost 使用处理器执行时的请求，将普通消息写入主表，将压缩消息独立保存；
压缩消息的 `parent_id` 表示压缩前缀最后一个普通节点。
辅助函数等待前台处理结束后，根据 `seen` 非空、无 `error_stack` 且未取消判定处理成功，正常返回 `None`。
响应内容不参与成功判定；`accepted` 只控制后续处理器是否执行。
数据库处理器按消息逐条提交，后续失败不会回滚之前的写入。
加载和保存均使用五秒等待期限；超时不撤回已接纳的写入。

创建 pending Generation 不会自动保存当前输入，调用者应在准备消息标识后显式保存。
事件与存储范围见 [Database 接口](../database/README.md)。AgentLoop 不属于当前模块运行入口，
模型执行和循环持久化事件尚未接入模块生命周期。
