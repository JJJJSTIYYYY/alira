# 消息树与压缩消息存储

本文说明 database 模块的消息存储与分支装配实现。表定义位于
[`schema.py`](../../src/alira/modules/database/src/services/data/schema.py)，事务读写位于
[`service.py`](../../src/alira/modules/database/src/services/data/service.py)，消息装配位于
[`executor.py`](../../src/alira/modules/database/src/executor.py)。

## 内置模块生命周期

[`module.yaml`](../../src/alira/modules/database/module.yaml) 声明数据库模块的版本和 Python 依赖。
[`main.py`](../../src/alira/modules/database/main.py) 定义 `DatabaseModule`，内核在导入后创建实例。
入口导入不加载存储实现、读取模块配置或启动线程。

`DatabaseHost` 通过 `@bus.subscriber` / `@bus.handles` 声明对象订阅，构造时不登记。
事件模式按来源模块补齐前缀，订阅组按声明源码的模块归属自动设置。
`startup()` 创建 Host，启动其拥有的 `StoreManager`，待存储就绪后调用 `bus.handle(host)`。
`shutdown()` 先 `await bus.aunhandle(host)`，等待已捕获处理链中的调用和取消清理完成，
再关闭服务并回收线程；启动失败后的部分资源也按此顺序清理。
注销等待期间存储保持可用，因此已捕获但尚未进入方法的请求可以完成。
存储管理器不再通过导入副作用注册到内核 `auto_init`，生命周期由模块管理器统一调度。
`health()` 检查存储线程是否就绪且接受请求，不启动服务，也不发出 SQL 探测。

独立使用 `StoreManager.query` 仍保留首次查询时启动的能力，创建者负责关闭自己的实例。
模块间通过 [database 事件接口](../modules/database.md)传递业务数据。
agent 声明 database 为运行时前置模块，确保 AgentModule 注册生成请求前，数据库的上下文监听已就绪。
database 只依赖 agent 的共享事件和消息定义，不需要反向等待 agent 启动。

## 表职责与外键

`messages` 只保存普通消息。`compressed_context` 使用相同的消息字段、JSON 编解码和协议回放字段，
并增加必填的 `last_node_id`，表示压缩前缀的最后一个普通节点。压缩消息必须使用
`role="user"`、`name="__COMPRESSOR__"`；普通消息表禁止该名称。

同一节点可以包含多条消息，`messages.node_id` 不唯一，不能直接作为 SQLite 外键的目标。
`message_nodes` 使用 `(conversation_id, node_id)` 作为联合主键，并采用 `WITHOUT ROWID` 存储。
普通消息写入时，在同一事务内登记节点；压缩表的 `(conversation_id, last_node_id)` 外键引用此主键，
防止引用不存在的节点或其他会话的节点。该表只登记节点身份，父子关系仍由普通消息记录确定。
压缩消息不登记为普通节点，也不成为其他压缩记录的锚点。

两个消息表共用会话的 `latest_cursor` 分配创建游标。创建压缩消息不会向普通消息表插入记录，
不会改变 `has_new_message`，也不会生成消息向量。压缩消息的游标、时间戳记录创建时间，
不决定其在分支中的位置。分配游标、登记节点和插入消息都在事务内完成，失败会一起回滚。

## 读取与合并

`StoreExecutor.list_messages` 和 `list_user_face_messages` 按以下顺序执行：

1. 从缓存或 `messages` 获取普通消息，交给 `MessageNodeTree` 构建树并选出分支。
2. 对所选消息链的普通节点 ID 去重，执行一次 `last_node_id IN (...)` 的压缩消息查询。
   查询同时限制用户、会话和未删除状态；空链跳过查询。
3. 把匹配的压缩消息插入锚点节点最后一条可见消息之后。多个压缩消息共享锚点时按创建游标升序排列。
   同一节点的消息交错出现时，也只在该节点最后一次出现的位置插入一次。
4. 返回恢复后的 `AliraMessage` 对象。合并后不再按全局游标或时间戳排序。

例如，普通消息为 `msg_1 → msg_2 → msg_3 → msg_4`，随后创建的压缩消息以 `msg_2` 为锚点，
返回顺序为 `msg_1 → msg_2 → compressed_msg → msg_3 → msg_4`。
`msg_3.parent_id` 保持为 `msg_2`；压缩消息不参与普通树的父子关系。

`list_messages` 在选中的普通节点处结束，但仍包含该节点之后插入的压缩消息；
`list_user_face_messages` 继续沿普通树选择叶节点。其他分支的压缩消息不会混入结果。
这两种读取均保留压缩前的普通消息，由上层决定何时从压缩标记开始截取模型上下文。

返回值的 `current_chain` 包含插入的压缩消息节点。`branches` 和分支选择缓存只包含普通节点，
因此新建压缩消息不会改变默认叶节点或下一次分支选择。
`next_cursor` 和 `cache_hit` 描述普通消息的读取，不表示压缩消息的分页或缓存状态。
压缩消息按链直接查询 SQLite，不使用会话级资源缓存。

## 接口与删除

`StoreExecutor.create_compressed_context` 接受 `user_uid`、`conversation_uid`、`last_node_id`
和 `message`。`message` 可以是 `AliraCompressedMessage` 或其扁平记录。成功后返回分配的
`msg_cursor`、`timestamp`；调用者的消息对象保持独立。

`list_compressed_contexts` 返回解码后的完整消息记录及 `last_node_id`，省略内部 ID；
可用 `node_ids` 限定锚点，传空列表返回空结果，省略则读取该会话全部未删除的压缩消息。
该接口按锚点、创建游标排序，分支位置由消息装配流程确定。

删除普通节点时，`DataService.delete_messages` 在同一事务内软删除以这些节点为锚点的压缩消息，
并清理普通消息的向量。失败会回滚整次删除；executor 只在数据库成功后失效普通消息缓存。
未删除的后代仍由树连接到最近的可见祖先。物理删除节点或会话时，外键级联清理相关记录。
单独软删除压缩记录可调用 `DataService.delete_compressed_contexts`，按 `message_uids` 匹配。

## 索引与范围

压缩消息查询使用用户、会话、锚点、创建游标组成的未删除记录部分索引；
锚点外键另有以内部会话 ID 开头的索引，供物理级联删除使用。普通消息表也有对应的节点外键索引。
消息树仅处理普通消息，构建节点时同时建立节点映射，避免额外遍历全部节点建立映射。
查询计划与行为验证见 `tests/modules/database/src/test_compressed_messages.py`。

当前 schema 初始化只创建新表，不升级既有 SQLite 表结构，也不搬迁已经写入主表的压缩消息。
应用已有数据库前需单独完成结构和数据迁移。DatabaseHost 消费 agent 模块的上下文读写事件；
AgentLoop 草稿没有接入此持久化入口。
