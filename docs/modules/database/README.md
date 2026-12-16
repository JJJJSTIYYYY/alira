# Database 模块

[返回模块文档](../README.md)

database 是随 Alira 发布的内置模块。声明需要使用存储的模块时，在 `required_modules` 中加入
`"database"`，使数据库在消费者启动前就绪、在消费者退出后关闭。agent 已声明此依赖。
源码存在不等于已部署，声明与安装命令见[命令与依赖管理](../../guides/commands.md)。

本文说明事件接口与生命周期；消息表、分支装配和删除事务见[消息树与压缩消息存储](../../development/modules/database.md)。
模块身份、版本和依赖声明位于 [`module.yaml`](../../../src/alira/modules/database/module.yaml)，
运行时设置见[database 配置](../../guides/configuration.md#database)，数据文件位置见[系统文件](../../guides/system-files.md#其他持久文件)。

## 上下文读写

DatabaseHost 声明标准 handler，由 DatabaseModule 在资源就绪后登记，
消费 agent 发布的两个请求事件，均使用 `ReqRespDTO`：

| 事件 | request | result |
| --- | --- | --- |
| `agent.context.load.messages` | `user_uid`、`conversation_uid`、`platform`、可选 `previous_response_id` | `ContextLoadMessagesResponse(messages)`，空历史的 messages 为空列表 |
| `agent.context.save.messages` | `user_uid`、`conversation_uid`、`platform`、`messages` | `ContextSaveMessagesResponse(saved)`，空列表的 saved 为零 |

agent 的 `GenerationManager.create_generation` 通过上下文请求加载历史，
`message_helper.save_messages` 通过保存请求写入消息。
`previous_response_id` 选择普通节点，省略时选择默认最新分支；显式传 `"-"` 可复用已有分支缓存。
用户和会话必须已创建，`platform` 用于 agent 身份，不构成另一份数据库消息分区。

保存时消息应已具备正确的节点、父节点和生成标识。请求和消息对象通过共享引用传递，
前置插件可在数据库处理器执行前修改它们；DatabaseHost 自身不修改输入消息。
普通消息进入 `messages`；名称为 `__COMPRESSOR__` 的消息进入 `compressed_context`，
其 `parent_id` 用作 `last_node_id`，必须引用同一会话中的普通节点。
读取先构建普通消息链，再插入匹配的压缩消息；压缩消息的创建时间不改变父子分支。

存储失败通过事件错误传播；处理完成不等于无条件业务成功。
保存按消息逐条提交，后续失败不会回滚之前的消息，也没有自动重试。
历史加载和消息保存的等待期限均为五秒；超时或等待方取消不撤回已接纳的处理和写入。

## 通用存储请求

其他存储操作使用 database 拥有的共享事件常量：

```python
from alira.kernel.comlink import ReqRespDTO, bus, get_result
from alira.modules.database.src.shared.events import (
    DATABASE_QUERY, DatabaseQueryRequest, DatabaseQueryResponse,
)
from alira.shared.type import ModuleNotLoadedError

async def list_users():
    event = await bus.post_and_wait(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(request=DatabaseQueryRequest(action="list_all_user")),
    )
    result: DatabaseQueryResponse = get_result(event)
    if result is None:
        raise ModuleNotLoadedError("database")
    return result
```

函数应位于包含 `module.yaml` 的模块源码目录内。总线将事件名加上调用模块前缀，例如 `tool.store.query`；
database 监听所有来源的 `*.store.query`，不会冒用发布方的模块身份。
`DatabaseQueryRequest.action`、`payload` 对应 StoreExecutor 的动作和参数；
`DatabaseQueryResponse` 保留 `success`、`code`、`messages` 字段，调用方检查 `result.code == 0` 判断业务成功。
这些类型定义在 database 的 `src/shared/events.py`；上下文事件类型由 agent 的同名文件拥有。
`get_result` 传播处理器错误和取消；没有数据库监听时结果为 None。
MCP 元数据读取使用此事件，不直接访问数据库内部服务。

## 生命周期

DatabaseHost 使用 `@bus.subscriber` 声明类，三个处理方法分别通过 `@bus.handles` 声明局部事件名：
上下文读写的 `module="agent"`，通用存储请求的 `module="*"`；事件前缀和 database 订阅组自动设置。
构造不登记处理器，也不启动存储。DatabaseModule 在 `main.py` 的 `startup()` 中先启动存储，
再调用 `bus.handle(host)` 登记前台处理器。
`shutdown()` 先 `await bus.aunhandle(host)` 注销该对象并等待已捕获的调用结束，再释放存储线程。
已经捕获但尚未进入方法的请求仍在存储可用时完成，关闭过程不重新启动服务。
健康检查同时检查存储和对象订阅是否就绪，注销等待期间报告不健康，不发出 SQL 查询。
表结构、锚点外键、删除事务和索引见[消息树与压缩消息存储](../../development/modules/database.md)。
