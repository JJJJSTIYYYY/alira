# Agent 运行入口

`AgentHost.create_generation` 构造并返回状态为 `pending` 的 `Generation` 上下文，
包含历史与当前输入、配置、初始运行状态和独立的流队列，不调用模型、不启动循环或后台任务。
`AgentModule` 在启动时注册 `AgentHost` 的 `generation.create` 处理器，关闭时注销。
agent 声明 database 为前置模块，数据库上下文处理器在生成请求入口之前就绪。

有效会话身份会触发历史加载，并缓存新建对象；同一会话再次新建时替换缓存引用，
不改变旧对象的状态。没有有效会话身份时不加载历史、不缓存。
`unsuspend=True` 且缓存对象为 suspended 时，将其转为 pending 后返回同一对象，
保留已有上下文和运行状态，忽略新输入与配置，不启动执行。
否则构造新的 pending 对象，并要求提供配置。
身份、配置和消息对象使用借用引用；消息列表、上下文容器、运行状态和队列由每个新对象独立持有。

`generation.create` 使用 `ReqRespDTO`，`request` 是 `AgentHost.create_generation` 的关键字参数字典。
Host 通过内核的 `as_event_handler` 注册已绑定的实例方法，成功后只将 `Generation` 写入
`result`，保留请求供插件观察。请求与结果处理遵循[通信接口](../communication.md)的通用约定。

`context.load.messages` 的请求包含 `user_uid`、`conversation_uid`、`platform` 和
`previous_response_id`，放在 `ReqRespDTO.request`。前台处理器使用 `set_result(event, messages)`
写入按分支顺序排列的消息列表；空列表有效。压缩消息按锚点插入，不按创建时间重排。
加载失败会保留处理器错误信息并中止请求；五秒超时或取消会向调用方传播。
超时和取消不会撤回已入队的事件，也不会自动停止已开始的处理器。

`AgentHost.save_messages(messages, identity)` 发布 `context.save.messages`，请求包含
`user_uid`、`conversation_uid`、`platform` 和 `messages`。调用者先填好消息的节点、父节点和生成标识，
Host 不修改借用的消息，前置请求插件可以修改消息或替换保存请求。
DatabaseHost 使用处理器执行时的请求，将普通消息写入主表，将压缩消息独立保存；
压缩消息的 `parent_id` 表示压缩前缀最后一个普通节点。
返回值为已保存条数，空列表返回零。处理完成才确认写入；逐条提交，后续失败不会回滚之前的写入。
加载和保存均使用五秒等待期限；超时不撤回已接纳的写入。

创建 pending Generation 不会自动保存当前输入，调用者应在准备消息标识后显式保存。
事件与存储范围见 [database 接口](../database.md)。AgentLoop 仍不属于当前可用入口，
模型执行和循环持久化事件尚未接入模块生命周期。
