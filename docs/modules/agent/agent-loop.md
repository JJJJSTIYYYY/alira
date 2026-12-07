# Agent 运行入口

Agent 模块尚未提供完整的生成执行入口。`AgentHost` 支持显式注册和注销
`generation.create` 处理器，模块生命周期尚未自动接入这些操作。
新建 generation 在准备完成后抛出 `NotImplementedError`；查询到缓存中的 suspended generation 时，
会返回该对象，但不会改变状态或启动执行。

`generation.create` 的请求 `event.context` 是 `AgentHost.create_generation` 的关键字参数字典。
Host 通过内核的 `as_event_handler` 注册已绑定的实例方法，成功后将 `event.context` 替换为
`Generation`。请求与结果处理遵循[通信接口](../communication.md)的通用约定。

`context.load.messages` 的请求包含 `user_uid`、`conversation_uid`、`platform` 和
`previous_response_id`。前台处理器应将 `event.context` 替换为按时间排序的消息列表；空列表有效。
加载失败会保留处理器错误信息并中止请求；五秒超时或取消会向调用方传播。
超时和取消不会撤回已入队的事件，也不会自动停止已开始的处理器。

AgentLoop 不属于当前可用入口。生成执行、工具与数据库的模块级接入仍待实现。
