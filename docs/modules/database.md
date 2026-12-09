# Database 事件接口

database 是随 Alira 发布的内置模块。声明需要使用存储的模块时，在 `required_modules` 中加入
`"database"`，使数据库在消费者启动前就绪、在消费者退出后关闭。agent 已声明此依赖。
源码存在不等于已部署，声明与安装命令见[命令与依赖管理](../guides/commands.md)。

## 上下文读写

DatabaseHost 监听 agent 发布的两个请求事件，均使用 `ReqRespDTO`：

| 事件 | request | result |
| --- | --- | --- |
| `agent.context.load.messages` | `user_uid`、`conversation_uid`、`platform`、可选 `previous_response_id` | `list[AliraMessage]`，空历史返回空列表 |
| `agent.context.save.messages` | `user_uid`、`conversation_uid`、`platform`、`messages` | 保存条数，空列表返回零 |

可通过 `AgentHost.create_generation` 加载历史，通过 `AgentHost.save_messages` 保存消息。
`previous_response_id` 选择普通节点，省略时选择默认最新分支；显式传 `"-"` 可复用已有分支缓存。
用户和会话必须已创建，`platform` 用于 agent 身份，不构成另一份数据库消息分区。

保存时消息应已具备正确的节点、父节点和生成标识。请求和消息对象通过共享引用传递，
前置插件可在数据库处理器执行前修改它们；DatabaseHost 自身不修改输入消息。
普通消息进入 `messages`；名称为 `__COMPRESSOR__` 的消息进入 `compressed_context`，
其 `parent_id` 用作 `last_node_id`，必须引用同一会话中的普通节点。
读取先构建普通消息链，再插入匹配的压缩消息；压缩消息的创建时间不改变父子分支。

存储失败通过事件错误传播；处理完成不等于无条件业务成功。
保存按消息逐条提交，后续失败不会回滚之前的消息，也没有自动重试。
AgentHost 的等待期限是五秒；超时或等待方取消不撤回已接纳的处理和写入。

## 通用存储请求

其他存储操作使用 database 拥有的共享事件常量：

```python
from alira.kernel.comlink import ReqRespDTO, bus, get_result
from alira.modules.database.src.shared.events import DATABASE_QUERY
from alira.shared.type import ModuleNotLoadedError


async def list_users():
    event = await bus.post_and_wait(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(request={"action": "list_all_user", "payload": {}}),
    )
    result = get_result(event)
    if result is None:
        raise ModuleNotLoadedError("database")
    return result
```

函数应位于已注册模块内。总线将事件名加上调用模块前缀，例如 `tool.store.query`；
database 监听所有来源的 `*.store.query`，不会冒用发布方的模块身份。
request 的 `action`、`payload` 对应 StoreExecutor 的动作和参数；result 保留
`{"success": bool, "code": int, "messages": ...}`，调用方检查 `code == 0` 判断业务成功。
`get_result` 传播处理器错误和取消；没有数据库监听时结果为 None。
MCP 元数据读取使用此事件，不直接访问数据库内部服务。

## 生命周期

DatabaseHost 启动存储后注册前台处理器。关闭时先注销、等待正在处理的请求结束，再释放存储线程。
关闭开始后才进入的已捕获处理器报告存储不可用，不会重新启动服务。
健康检查只报告存储和请求入口是否就绪，不发出 SQL 查询。
表结构、锚点外键、删除事务和索引见[消息树与压缩消息存储](../development/database-messages.md)。
