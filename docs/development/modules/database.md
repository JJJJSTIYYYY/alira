# 消息树与压缩消息存储

[返回框架开发](../README.md)

本文说明 database 模块的消息存储与会话消息分支装配实现。表定义位于
[`schema/tables.py`](../../../src/alira/modules/database/src/schema/tables.py)，
各业务服务位于 [`services/`](../../../src/alira/modules/database/src/services/)，
消息存储与装配位于 [`context/service.py`](../../../src/alira/modules/database/src/services/context/service.py)。

事件接口和存储生命周期见[Database 模块](../../modules/database/README.md)。

独立使用 `StoreManager.query` 时仍可在首次查询启动，创建者负责关闭自己的实例。
调用方需先启动共享 Computer，并保持其所属循环运行到 StoreManager 关闭完成。
模块运行时由框架先准备 Computer、由 `main.py` 持有存储生命周期，入口导入不启动线程或读取模块配置。

## 职责与依赖

模块内部依赖从 `utils`、`shared`、`helper`，经过缓存和数据库业务服务，到存储运行时和管理器。
`helper/cache_keys.py` 定义缓存键，`helper/message_tree.py` 负责消息树选择。
`CacheService` 保存通用键值，维护 LRU 顺序、容量、过期时间和乐观锁版本；它不复制值，也不处理消息、资源或持久化。
业务服务负责缓存键、业务 TTL、读取结果隔离与提交后的缓存更新或删除。缓存随存储线程停止而清空。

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
│   ├── token.py                # 内部 token 签发、密钥生成与配置校验
│   ├── message_tree.py         # 消息树与分支选择
│   ├── cache_keys.py           # 业务缓存键
│   ├── deletion.py             # 统一软删除和 forever 物理删除语义
│   ├── visibility.py           # 账户与会话的 SQL 可见性条件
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
`shared/auth.py` 提供异步 token 认证事件入口与身份类型，不持有服务实例或账户状态。
`helper/token.py` 负责 JWT 签发、签名与字段解码，以及共用的密钥配置读取、校验；解码结果还需由账户服务核对存储版本。
没有显式密钥配置时，首次使用通过文件锁串行创建两把独立随机密钥，写入部署状态目录的
`database/token_keys.json`；临时文件权限为 `0600`，flush、fsync 后原子替换目标文件。
同一进程缓存生成文件的密钥，重启后重新读取；多个进程并发首次使用会复用同一文件。
已有文件损坏或读写失败时拒绝认证操作，不覆盖原文件，也不签发仅在内存中有效的 token。
配置异常统一定义在 `utils/errors.py`，通过 `shared` 导出。密码登录或 token 认证操作发生配置错误时，
query 将其转换为标准失败结果；共享认证事件入口再抛出相应 StoreError。

`AccountService.update_password` 用一条 UPDATE 同时修改密码哈希并递增 `users.token_version`；
`delete_account` 默认在同一条 UPDATE 中将账户的 `is_deleted` 设为 1 并递增 `token_version`，
使旧 token 的撤销状态持久化；只有 `forever: true` 才物理删除。
两种删除均清理本运行时的账户消息、分支缓存。`update_account` 只更新 user_name，不变更 token_version。
JWT 包含签发时的账户版本，`AccountService.verify_token` 每次读取未删除账户的最新版本，不使用缓存。
因此撤销状态随事务提交持久生效，并能跨数据库连接观察；普通存储操作不调用认证入口。
密码验证通过 Computer 计算后，登录再次核对密码哈希和版本，防止并发改密、删户后用旧凭证签发 token。

向量表通过消息外键参与物理级联删除，包括停用模型的表。后台推理完成后的 INSERT SELECT
要求消息内部 ID、message_uid、消息可见状态及其账户、会话可见状态仍匹配，避免删除后回写孤立向量，或将旧向量写给复用内部 ID 的新消息。

## 同步计算的执行位置

密码哈希与验证、技能包检查、消息树构建及分支选择通过 `computer.compute` 交给共享子进程池。
database 只提交计算，不创建或启停独立的 Computer；跨线程请求由 Computer 转交到其所属循环调度。
消息树入口 `helper.message_tree.build_visible_message_indices` 在子进程内完成建树与投影，避免在存储循环预建整棵树。
提交前只提取节点 ID、父节点 ID、消息创建游标、角色和删除标记，固定本次读取的消息拓扑快照；
子进程只返回所选记录的位置、兄弟分支和节点链，不传输消息正文、元数据或协议回放字段。
存储循环仅深拷贝所选记录，再恢复为独立的 Alira 消息对象，隔离内容来源、元数据等可变字段。
缓存中的既有记录在此流程中保持只读；并发追加只扩展记录列表，不改变所选记录的位置。空历史直接返回，不提交计算任务。

`MessageEmbedding._encode` 留在本地线程池，复用当前实例的模型、锁和设备状态；
不向共享计算池传递绑定模型或为每次调用重新加载模型。模型推理的取消仍等待本次推理完成后再释放锁。
文件复制、移动和存储线程 join 保留 `asyncio.to_thread`。
技能包内容错误统一由检查函数抛出 ValueError，服务删除被拒绝的归档；计算池或文件系统故障不视为内容错误。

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

`messages` 保存普通消息，`compressed_context` 保存独立的 `AliraCompressedMessage`。
两张表使用相同的消息字段、JSON 编解码和协议回放字段。压缩消息必须使用
`role="user"`、`name="__COMPRESSOR__"`；普通消息表禁止该名称。

`node_id` 和 `parent_id` 只表达消息树中的逻辑关系，不构成数据库外键。
同一节点可以包含多条消息；压缩消息也有自己的节点身份，可以成为后续普通消息或压缩消息的父节点。
两个消息表均通过账户、会话外键参与物理级联删除，不为消息节点另建中间表。

两个消息表共用会话的 `latest_cursor` 分配消息创建游标。创建压缩消息不会向普通消息表插入记录，
不会改变 `has_new_message`，也不会生成消息向量。分配消息创建游标和插入消息在同一数据库事务内完成，失败会一起回滚。

每个会话只属于一个用户。`cron_task` 的 `(user_uid, conversation_uid)` 联合外键引用会话的同名唯一键，
保证任务所属用户和会话所属用户一致；创建任务和调整任务会话都受此约束，不另做账户查询。

## 缓存一致性

会话消息缓存和分支选择缓存以会话为单位共享乐观锁版本。读取在等待数据库或 Computer 前记录版本，
只在版本未改变时填充缓存或写回分支选择。成功追加、删除和分支选择写回会推进该会话的版本，
因此较早发起的读取不能覆盖后来提交的消息或分支。版本仅在有活跃读取时保留，不为历史会话维护额外版本表。
乐观锁约束当前存储运行时的缓存写回，不构成多个存储运行时之间的共享锁。
发生版本冲突时，本次请求仍返回已读取的结果，只放弃缓存回写，不重复执行投影。

`account.update_conversation` 只修改会话元数据，保留未受影响的普通消息和分支缓存。
`integration.update_llm_provider` 和 `update_mcp_server` 根据数据库事务实际返回的行更新已有资源缓存，
包括 MCP 启用列表的成员变化；不为尚未缓存的读取结果创建快照。资源缓存读取也通过乐观锁避免并发填充旧数据。
删除入口在提交后清理相关缓存；`update_*` 不修改 `is_deleted`，软删除和物理删除只由 `delete_*` 管理。

## 消息树构建与读取

`ContextService.list_messages` 按以下顺序执行：

1. 检查账户、会话的数据库可见性，再从会话缓存或两个消息表读取普通消息和压缩消息。
2. 保留两张表中 `is_deleted=1` 的消息，按 `node_id` 和 `parent_id` 交给同一个 `MessageNodeTree` 构建节点树并选择分支。
3. 构建消息链后过滤软删除消息，恢复为对应的 `AliraMessage` 对象；压缩记录恢复为 `AliraCompressedMessage`。

例如，消息链为 `msg_1 → compressed_msg → msg_2`，其中 `msg_2.parent_id` 引用压缩消息的 `node_id`。
软删除 `compressed_msg` 后，构树仍读取该记录，返回的可见消息为 `msg_1 → msg_2`，后代不会因父消息软删除而断链。

`list_messages` 在选中的消息节点处结束。
普通消息和压缩消息使用同一套分支选择规则，其他分支的消息不会混入结果。
消息读取保留压缩前的普通消息，由上层决定何时从压缩标记开始截取模型上下文。

返回值的 `current_chain`、`branches` 和分支选择缓存都可以包含压缩消息节点。
`next_cursor` 和 `cache_hit` 描述会话消息记录的读取，不表示消息树已经按节点预先缓存。

当前消息树不检测循环父子引用。若两个消息节点互为父节点，
`helper/message_tree.py` 中的 `get_path` 会持续沿父节点循环，导致该次消息读取无法完成。
写入器仅校验消息记录字段，不校验整棵消息树；调用者构造消息节点关系时需保持无环。
节点字段的空字符串也参与节点标识匹配，例如节点 A 的 parent_id 为空、另一节点的 node_id 为空且 parent_id 为 A，会形成同样的循环。

## 接口与删除

`ContextService.append_message` 根据消息的 `name` 选择存储表：`__COMPRESSOR__` 使用压缩消息表，其他名称使用普通消息表。
两类消息都保留自己的 `node_id` 和 `parent_id`。
`create_compressed_context` 接受 `user_uid`、`conversation_uid` 和 `message`；
`message` 可以是 `AliraCompressedMessage` 或其扁平记录。成功后返回分配的
`msg_cursor`、`timestamp`；调用者的消息对象保持独立。两个写入入口均在提交后更新已有会话消息缓存。
消息写入器在第一次等待前完成校验与 JSON 编码，以编码值固定入库快照，不再预先深拷贝整条输入消息。
事务提交后仅在会话消息缓存已存在时解码这份入库快照，避免无缓存时构建随即丢弃的消息对象。

`list_compressed_contexts` 返回该会话中可见压缩消息的完整解码记录，省略内部 ID。
可用 `node_ids` 限定压缩消息自身的 `node_id`，传空列表返回空结果，省略则读取该会话全部可见压缩消息。
该接口用于读取压缩消息记录，完整会话分支仍通过消息树读取接口获取。

`ContextService.delete_messages` 用 payload 的 `name` 选择存储表，省略时选择普通消息表，
`name="__COMPRESSOR__"` 选择压缩消息表；`messages` 为待删除消息节点的 ID 列表。
软删除只将目标消息的 `is_deleted` 设为 1，不修改其他消息，也不删除向量。
失败会回滚整次删除；数据库成功后才失效会话消息缓存。
未删除的后代仍由树连接到最近的可见祖先。消息级删除不修改原始父子关系，也不物理删除消息。
`ContextService.delete_compressed_contexts` 按 message_uids 匹配，同样只做软删除，并在提交后失效会话消息缓存。
两个消息删除入口都通过 allow_forever=False 拒绝 forever=True；整个账户或会话物理删除时，才由外键级联清理消息链。

`helper/deletion.py` 统一校验 forever 必须为布尔值，以及对应业务是否允许物理删除。
软删除只匹配存活行；支持物理删除的业务也能清除已软删除行。
`helper/visibility.py` 定义账户和会话的可见性 SQL 条件，供子记录读取和写入使用，不执行认证服务调用。
常规软删除只更新目标业务行的 `is_deleted`；账户软删除还在同一行原子递增 `token_version`，持久撤销旧 token。
两者均保留全部关联行，通过父级可见性条件隐藏它们，不级联更新子记录。物理级联删除统一由外键约束完成。
消息树装配仍需读取软删节点以维持分支连接，但公共读取结果不包含软删消息。
即使命中消息或分支缓存，读取仍先检查父记录的数据库可见性，避免其他存储运行时删除父级后继续返回缓存内容。

向量检索通过普通消息及其账户、会话的可见性条件过滤结果，软删除不清理各模型的向量表。
显式向量同步只补齐存活消息缺失的向量，不回收软删消息的向量；同步状态中的 `deleted` 因此保持为零。
整个账户或会话物理删除时，消息外键再级联移除其向量。

## 索引与范围

两个消息表的索引支持会话消息读取和节点筛选，不为 `node_id` 建立外键索引。
消息树同时处理普通消息与压缩消息，构建节点时建立节点映射，避免额外遍历全部节点建立映射。
查询计划与行为验证见 `tests/modules/database/src/test_compressed_messages.py`。

schema 初始化只创建缺失的表，不修改已有表结构。`users.password` 为非空列，
保存 PBKDF2-HMAC-SHA256 编码，使用 600000 次迭代与独立随机盐，
计算通过共享 Computer 子进程完成，不占用存储事件循环。工作因子随编码保存，比较使用恒定时间比较函数。
账户认证与共享 token 接口的契约见 [Database 认证接口](../../modules/database/README.md#用户认证与-token)。
模块只支持当前 schema 的数据库。DatabaseHost 消费 agent 模块的会话消息读写事件；
当前接入方式见 [Agent 运行入口](../../modules/agent/README.md)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 消息节点 | 同一会话中由 `node_id` 标识、可包含多条消息的分支节点；普通消息和压缩消息均参与消息树。 |
| 父消息节点 | 消息的 `parent_id` 指向的逻辑节点，用于构建分支，不是数据库外键。 |
| 消息创建游标 | 由会话的 `latest_cursor` 分配、保存到 `msg_cursor` 的创建序号；消息树同时使用父子关系确定分支。 |
| 存储运行时 | 单个 StoreManager 所拥有的存储线程业务环境，持有该管理器独立的数据库连接、缓存和服务实例。 |
| 缓存乐观锁 | 在异步读取前记录缓存版本，写回前检查该版本是否仍有效；版本冲突时不写回旧结果。 |
