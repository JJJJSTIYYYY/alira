# 消息树与压缩消息存储

[返回框架开发](../README.md)

本文说明 database 模块的消息存储与会话消息分支装配实现。表定义位于
[`schema/tables.py`](../../../src/alira/modules/database/src/schema/tables.py)，
各业务服务位于 [`services/`](../../../src/alira/modules/database/src/services/)，
消息存储与装配位于 [`context/service.py`](../../../src/alira/modules/database/src/services/context/service.py)。

事件接口和存储生命周期见[Database 模块](../../modules/database/README.md)。

独立使用 `StoreManager.query` 时仍可在首次查询启动，创建者负责关闭自己的实例。模块运行时由 `main.py` 持有存储生命周期，入口导入不启动线程或读取模块配置。

## 职责与依赖

模块内部依赖从 `utils`、`shared`、`helper`，经过缓存和数据库业务服务，到存储运行时和管理器。
`helper/cache_keys.py` 定义缓存键，`helper/message_tree.py` 负责消息树选择。
`CacheService` 只保存通用键值，维护 LRU 顺序、容量和过期时间；它不复制值，也不处理消息、资源或持久化。
业务服务负责缓存键、业务 TTL、读取结果隔离与写入后的失效处理。缓存随存储线程停止而清空。

业务服务按数据和操作的归属合并：`AccountService` 管理用户与会话，`ContextService` 管理普通消息、
压缩消息、会话消息分支装配和向量任务，`IntegrationService` 管理模型提供方与 MCP 元数据，
`ScheduleService` 管理定时任务，`FileService` 管理上传与技能包。
数据库业务服务通过构造器类型声明依赖，共用 `DatabaseConnection` 的 SQLAlchemy 数据库引擎和数据库事务锁。
`FileService` 无需账户服务或数据库连接，只执行文件操作；模块内部不调用账户查询作为操作前置检查。
连接管理对象负责 SQLite 启动、表初始化和连接释放；会话消息服务负责向量模型与后台任务的生命周期。

目录按职责组织，所有服务统一使用 `services/<服务名>/service.py`：

```text
src/
├── schema/                     # 静态业务表与动态向量表定义，不包含服务逻辑
│   ├── tables.py
│   └── embedding.py
├── helper/
│   ├── sqlite.py               # 引擎配置、事务、取消处理和向量扩展加载
│   ├── message_embedding.py    # 本地模型推理与向量表身份
│   ├── password.py             # 带盐密码哈希与验证
│   ├── token.py                # 内部 token 签发与密钥配置校验
│   ├── message_tree.py         # 消息树与分支选择
│   ├── cache_keys.py           # 业务缓存键
│   └── skill_package.py        # 技能包检查
└── services/
    ├── base.py                 # 服务注册与 query 装饰器
    ├── database/service.py     # 共享连接的生命周期和事务入口
    ├── cache/service.py        # 通用内存 LRU
    ├── account/service.py      # 用户与会话
    ├── context/
    │   ├── service.py          # 消息、压缩消息、分支和检索入口
    │   ├── records.py          # 原子消息写入与索引提交
    │   └── embedding.py        # 后台索引任务与同步状态
    ├── integration/service.py  # 模型提供方与 MCP 配置
    ├── schedule/service.py     # 定时任务
    └── files/service.py        # 文件上传与技能包导入
```

`schema` 只声明表；`helper` 可使用这些声明，但不依赖服务。
`services/database` 只提供共享数据源。各业务服务并列放置，使用同一个连接实例。
`context/records.py` 和 `context/embedding.py` 涉及事务、写入后索引及任务清理，
属于会话消息服务内部的业务实现；模型推理和 SQLite 配置则放在 `helper`。
`shared/auth.py` 提供对外 token 校验方法、装饰器与身份类型，
`helper/token.py` 负责账户登录所需的 token 签发及共用的密钥配置读取、校验。
配置异常统一定义在 `utils/errors.py`，通过 `shared` 向调用方导出，避免签发逻辑反向依赖认证接口。

## 服务注册、注入与派发

[`services/base.py`](../../../src/alira/modules/database/src/services/base.py) 定义 `@service(name=...)`：
装饰器登记服务类及其动作元数据，导入时不创建实例，也不启动资源。
`query` 标记可查询的异步方法、统一错误码并保留取消传播；未标记的方法不能通过查询调用。
方法别名默认等于方法名，也可通过 `@query(name="alias")` 声明。
动作按 `服务名.方法别名` 派发，例如 `account.create_user`、`context.list_messages`。
新增模块内服务时，在 `services/__init__.py` 的 `load_builtin_services()` 中导入其声明；
运行时模块导入时调用该函数，实例构造时获取存储服务注册表快照；单独导入装饰器不加载业务服务。

每个存储运行时独立持有服务定义与实例容器，根据构造器类型递归解析依赖，同一存储运行时中的每种服务只创建一次。
基础服务 `database` 和 `cache` 分别提供连接与通用缓存，业务服务登记为
`account`、`context`、`integration`、`schedule`、`files`。
服务按依赖顺序启动、反序关闭；向量任务在连接释放前完成清理。
`StoreManager` 负责存储线程和查询提交，存储运行时根据服务名与方法别名直接调用已登记服务。
多个管理器的连接、缓存和业务服务实例互相独立；模块间仍通过事件交换业务数据。

## 表职责与外键

`messages` 只保存普通消息。`compressed_context` 使用相同的消息字段、JSON 编解码和协议回放字段，
并增加必填的 `last_node_id`，表示压缩前缀的最后一个普通消息节点。压缩消息必须使用
`role="user"`、`name="__COMPRESSOR__"`；普通消息表禁止该名称。

同一节点可以包含多条消息，`messages.node_id` 不唯一，不能直接作为 SQLite 外键的目标。
`message_nodes` 使用 `(conversation_id, node_id)` 作为联合主键，并采用 `WITHOUT ROWID` 存储。
普通消息写入时，在同一数据库事务内登记节点；压缩表的 `(conversation_id, last_node_id)` 外键引用此主键，
防止引用不存在的节点或其他会话的节点。该表只登记节点身份，父子关系仍由普通消息记录确定。
压缩消息不登记为普通消息节点，也不成为其他压缩记录的消息压缩锚点。

两个消息表共用会话的 `latest_cursor` 分配消息创建游标。创建压缩消息不会向普通消息表插入记录，
不会改变 `has_new_message`，也不会生成消息向量。压缩消息的消息创建游标、时间戳记录创建时间，
不决定其在分支中的位置。分配消息创建游标、登记节点和插入消息都在数据库事务内完成，失败会一起回滚。

## 读取与合并

`ContextService.list_messages` 和 `list_user_face_messages` 按以下顺序执行：

1. 从缓存或 `messages` 获取普通消息，交给 `MessageNodeTree` 构建树并选出分支。
2. 对所选消息链的普通消息节点 ID 去重，执行一次 `last_node_id IN (...)` 的压缩消息查询。
   查询同时限制用户、会话和未删除状态；空链跳过查询。
3. 把匹配的压缩消息插入消息压缩锚点所在节点最后一条可见消息之后。多个压缩消息共享消息压缩锚点时按消息创建游标升序排列。
   同一节点的消息交错出现时，也只在该节点最后一次出现的位置插入一次。
4. 返回恢复后的 `AliraMessage` 对象。合并后不再按全局消息创建游标或时间戳排序。

例如，普通消息为 `msg_1 → msg_2 → msg_3 → msg_4`，随后创建的压缩消息以 `msg_2` 为消息压缩锚点，
返回顺序为 `msg_1 → msg_2 → compressed_msg → msg_3 → msg_4`。
`msg_3.parent_id` 保持为 `msg_2`；压缩消息不参与普通树的父子关系。

`list_messages` 在选中的普通消息节点处结束，但仍包含该节点之后插入的压缩消息；
`list_user_face_messages` 继续沿普通树选择叶节点。其他分支的压缩消息不会混入结果。
这两种读取均保留压缩前的普通消息，由上层决定何时从压缩标记开始截取模型上下文。

返回值的 `current_chain` 包含插入的压缩消息节点。`branches` 和分支选择缓存只包含普通消息节点，
因此新建压缩消息不会改变默认叶节点或下一次分支选择。
`next_cursor` 和 `cache_hit` 描述普通消息的读取，不表示压缩消息的分页或缓存状态。
压缩消息按链直接查询 SQLite，不使用会话级资源缓存。

## 接口与删除

`ContextService.create_compressed_context` 接受 `user_uid`、`conversation_uid`、`last_node_id`
和 `message`。`message` 可以是 `AliraCompressedMessage` 或其扁平记录。成功后返回分配的
`msg_cursor`、`timestamp`；调用者的消息对象保持独立。

`list_compressed_contexts` 返回解码后的完整消息记录及 `last_node_id`，省略内部 ID；
可用 `node_ids` 限定消息压缩锚点，传空列表返回空结果，省略则读取该会话全部未删除的压缩消息。
该接口按消息压缩锚点、消息创建游标排序，分支位置由消息装配流程确定。

删除普通消息节点时，`ContextService.delete_messages` 在同一数据库事务内软删除以这些节点为消息压缩锚点的压缩消息，
并清理普通消息的向量。失败会回滚整次删除；数据库成功后才失效普通消息缓存。
未删除的后代仍由树连接到最近的可见祖先。物理删除节点或会话时，外键级联清理相关记录。
单独软删除压缩记录可调用 `ContextService.delete_compressed_contexts`，按 `message_uids` 匹配。

## 索引与范围

压缩消息查询使用用户、会话、消息压缩锚点、消息创建游标组成的未删除记录部分索引；
消息压缩锚点外键另有以内部会话 ID 开头的索引，供物理级联删除使用。普通消息表也有对应的节点外键索引。
消息树仅处理普通消息，构建节点时同时建立节点映射，避免额外遍历全部节点建立映射。
查询计划与行为验证见 `tests/modules/database/src/test_compressed_messages.py`。

当前 schema 初始化创建新表，并为缺少 password 列的旧用户表添加该列；
旧账户密码保持 NULL，不能通过密码认证。密码使用 PBKDF2-HMAC-SHA256、600000 次迭代与独立随机盐，
计算通过工作线程完成，不占用存储事件循环。工作因子随编码保存，比较使用恒定时间比较函数。
维护旧账户数据时，应将 `helper.password.hash_password` 生成的编码写入 password 列，不能写入明文。
账户认证与共享 token 接口的契约见 [Database 认证接口](../../modules/database/README.md#用户认证与-token)。
其他既有 SQLite 表结构不自动升级，也不搬迁已经写入主表的压缩消息。
应用已有数据库前需单独完成结构和数据迁移。DatabaseHost 消费 agent 模块的会话消息读写事件；
当前接入方式见 [Agent 运行入口](../../modules/agent/README.md)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 普通消息节点 | 同一会话中由 `node_id` 标识、可包含多条普通消息的分支节点；不包含压缩消息。 |
| 消息压缩锚点 | 压缩记录的 `last_node_id` 引用的普通消息节点；读取时将压缩消息插在该节点最后一条可见消息之后。 |
| 消息创建游标 | 由会话的 `latest_cursor` 分配、保存到 `msg_cursor` 的创建序号；不决定压缩消息在分支中的插入位置。 |
| 存储运行时 | 单个 StoreManager 所拥有的存储线程业务环境，持有该管理器独立的数据库连接、缓存和服务实例。 |
