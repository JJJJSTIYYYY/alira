# Database 模块

[返回模块文档](../README.md)

database 是随 Alira 发布的内置模块。为需要使用存储的模块声明依赖时，在 `required_modules` 中加入
`"database"`，使数据库在消费者启动前就绪、在消费者退出后关闭。agent 已声明此依赖。
源码存在不等于已登记安装，声明与安装命令见[命令与依赖管理](../../guides/commands.md)。

本文说明事件接口与生命周期；消息表、分支装配和删除事务见[消息树与压缩消息存储](../../development/modules/database.md)。
模块身份、版本和依赖声明位于 [`module.yaml`](../../../src/alira/modules/database/module.yaml)，
运行时设置见[database 配置](../../guides/configuration.md#database)，数据文件位置见[系统文件](../../guides/system-files.md#其他持久文件)。

## 会话消息读写

DatabaseHost 声明标准 handler，由 DatabaseModule 在资源就绪后登记，
消费 agent 发布的两个请求事件，均使用 `ReqRespDTO`：

| 事件 | request | result |
| --- | --- | --- |
| `agent.context.load.messages` | `user_uid`、`conversation_uid`、`platform`、可选 `previous_response_id` | `ContextLoadMessagesResponse(messages)`，空历史的 messages 为空列表 |
| `agent.context.save.messages` | `user_uid`、`conversation_uid`、`platform`、`messages` | `ContextSaveMessagesResponse(saved)`，空列表的 saved 为零 |

agent 的 `GenerationManager.create_generation` 通过会话消息请求加载历史，
`message_helper.save_messages` 通过保存请求写入消息。
`previous_response_id` 选择消息节点，省略时选择默认最新分支；显式传 `"-"` 可复用已有分支缓存，
没有可用分支缓存时选择默认最新分支。
用户和会话必须已创建，`platform` 用于 agent 身份，不构成另一份数据库消息分区。

保存时消息应已具备正确的消息节点、父消息节点和生成标识。请求和消息对象通过共享引用传递，
前置插件可在数据库处理器执行前修改它们；DatabaseHost 自身不修改输入消息。
普通消息进入 `messages`；名称为 `__COMPRESSOR__` 的独立消息进入 `compressed_context`。
两类消息都有自己的 `node_id`，通过 `parent_id` 表达逻辑父子关系，不建立消息节点外键。
读取时将两张表的消息合并构建同一棵消息树；软删除消息也参与构树，再从返回结果中过滤。

存储失败通过事件错误传播；处理完成不等于无条件业务成功。
保存按消息逐条提交，后续失败不会回滚之前的消息，也没有自动重试。
历史加载和消息保存的等待期限均为五秒；超时或等待方取消不撤回已接纳的处理和写入。

## 通用存储请求

其他存储操作使用 database 拥有的共享事件常量。发起这种[定向请求](../communication.md#定向发送与自身事件)的模块必须在自身 `required_modules` 中直接声明 `database`。

```python
from alira.kernel.comlink import ReqRespDTO, bus, get_result
from alira.modules.database.src.shared.events import (
    DATABASE_QUERY, DatabaseQueryRequest, DatabaseQueryResponse,
)
from alira.shared.type import ModuleNotLoadedError

async def list_users():
    event = await bus.post_and_wait(
        event_name=DATABASE_QUERY,
        context=ReqRespDTO(request=DatabaseQueryRequest(action="account.list_all_user")),
    )
    result: DatabaseQueryResponse = get_result(event)
    if result is None:
        raise ModuleNotLoadedError("database")
    return result
```

函数应位于包含 `module.yaml` 的模块源码目录内。总线将事件名加上调用模块前缀，例如 `tool.store.query`；
database 监听所有来源的 `*.store.query`，不会冒用发布方的模块身份。
`DatabaseQueryRequest.action` 使用 `存储服务名.方法别名`，`payload` 对应该业务方法的参数：

| 存储服务名 | 业务 | 动作示例 |
| --- | --- | --- |
| `account` | 用户与会话 | `account.create_user`、`account.create_conversation` |
| `context` | 消息、压缩消息、分支与向量 | `context.append_message`、`context.list_messages` |
| `integration` | 模型提供方与 MCP 元数据 | `integration.list_llm_providers`、`integration.list_enabled_mcp_servers` |
| `schedule` | 定时任务 | `schedule.create_cron_task`、`schedule.list_enabled_cron_tasks` |
| `files` | 文件上传与技能包 | `files.upload_files`、`files.create_skills` |

存储服务只暴露已登记的业务方法；未知存储服务或方法返回代码 `1002`。
`DatabaseQueryResponse` 保留 `success`、`code`、`messages` 字段，调用方检查 `result.code == 0` 判断业务成功。
这些类型定义在 database 的 `src/shared/events.py`；Agent 会话消息事件类型由 agent 的同名文件拥有。
`get_result` 传播处理器错误和取消；没有数据库监听时结果为 None。
MCP 元数据读取使用此事件，不直接访问数据库内部存储服务。

`update_*` 动作只修改业务字段，不修改删除状态；删除统一使用对应的 `delete_*` 动作。
会话元数据更新保留未受影响的消息和分支缓存；模型提供方与 MCP 更新在提交后刷新已有资源缓存。
每个会话只属于一个用户；定时任务的 `user_uid` 必须与 `conversation_uid` 对应的会话用户一致，
创建任务或调整任务会话违反此约束时返回 `3001`。

## 用户认证与 token

`account.create_user` 接受 `{"user_name": str, "password": str}`，返回生成的
`user_uid` 和 `user_name`。密码必须为 1–1024 个字符，保留首尾空格；数据库的
`users.password` 为非空列，只保存带随机盐的 PBKDF2-HMAC-SHA256 编码，身份查询不返回密码或哈希。

`account.verify_user` 只负责验证密码并签发 token。payload 包含 `password`，以及
`user_name` 或 `user_uid`；同时提供两个身份字段时，两者必须匹配同一个账户。
成功结果为 `{"success": True, "code": 0, "messages": {"token": str}}`。
用户不存在、密码不匹配均返回代码 `2006` 和相同的错误消息；
缺少密码等无效输入返回 `1001`。身份查询使用 `account.get_user`，不验证密码，也不生成 token。

database 自身的存储请求不做用户存在性预检查、密码验证或 token 鉴权；
`account.verify_user` 仅在被显式调用时执行登录认证，`account.get_user` 仅执行显式身份查询。
文件上传只需要文件路径与工作目录，技能导入的 `user_uid` 仅选择保存目录，不要求账户已注册。
会话等数据库记录仍受外键约束，引用不存在的账户会返回约束错误 `3001`。

账户变更接口通过相同的 `DatabaseQueryRequest` 调用：

| 动作 | payload | 成功后的行为 |
| --- | --- | --- |
| `account.update_password` | `{"user_uid": str, "new_password": str}` | 原子更新密码哈希并递增 `token_version`，撤销该账户此前的全部 token |
| `account.delete_account` | `{"user_uid": str}`，可选 `forever` | 默认软删除账户并原子递增 `token_version`，持久撤销全部旧 token；`forever: true` 物理级联删除关联数据，两种删除完成后均清理本运行时的消息、分支缓存 |
| `account.update_account` | `{"user_uid": str, "user_name": str}` | 仅更新用户名，不修改密码或 token_version，已有 token 继续有效 |

这些动作成功时返回 `{"success": True, "code": 0, "messages": {}}`；
目标账户不存在返回 `2001`，无效输入返回 `1001`。新密码的长度和空格规则与注册相同；
即使新旧密码相同，成功更新仍会递增版本。更名遇到重复用户名返回 `2002`；已有 token 保留签发时的用户名，新登录使用新用户名。
删除账户保留上传文件和技能包。
这些接口不要求旧密码或 token；调用权限由外部请求入口控制。

外部模块按需调用共享的异步 `verify_token`：

```python
from alira.modules.database.src.shared import TokenAuthenticationError, verify_token

async def current_user(token: str) -> str:
    claims = await verify_token(token)
    return claims.user_uid
```

`verify_token` 接受不含 `Bearer ` 前缀的原始 token，返回不可变的 `TokenClaims`，
包含 `user_uid`、`user_name`、`issued_at`、`expires_at` 和 `token_version`。
它通过事件请求 `account.verify_token`，校验 JWT 后查询账户是否存在、版本是否仍匹配，不缓存账户认证状态。
外部模块应声明对 database 的运行时依赖，保证数据库监听已注册；没有响应时抛出 `ModuleNotLoadedError`。
事件等待期限为五秒，超时、处理错误和取消向调用方传播；等待方取消不撤回已经接纳的验证请求。

`TokenAuthenticationError` 表示缺失、无效、过期或已撤销的 token，外部入口可映射为 HTTP 401。
数据库、密钥配置及密钥文件错误通过事件返回后抛出带相应代码的 `StoreError`，不作为认证失败或成功处理。
`StoreError` 及其代码枚举 `StoreCode` 均可从 database 的 `src.shared` 导入。
`account.verify_token` 成功时的 messages 为上述身份字段字典，认证失败时返回 `success=False`、`code=2006`。
验证只确认身份，具体会话或文件的访问权限仍由外部模块判断；请求中的 `user_uid` 不能代替认证身份。

token 使用 PyJWT 的 HS256 实现，固定验证算法、签名、签发者、接收方、有效期和必需字段。
当前密钥用于签发，当前与上一把密钥用于验证，JWT 的 `kid` 只从这两把已配置的密钥中选择。
未配置密钥时，首次签发或验证 token 会生成两把独立随机密钥，保存在当前部署的
`<state>/database/token_keys.json`，重启复用。初始的 `secondary` 仅作为备用验证密钥。
密钥文件权限为 `0600`，应随部署妥善备份；删除后生成的新密钥无法验证此前签发的 token。
显式配置当前密钥时，使用配置中的密钥，不再读取生成文件；配置错误和已有文件损坏均不会触发重新生成。

单实例部署轮换时，将当前密钥及标识保存到 `auth.previous_key`，在 `auth.active_key`
配置一把新的密钥及不同标识，然后重启。最后一个旧 token 过期后可以移除上一把密钥。
使用生成文件时，对应修改其中的 `active_key`、`previous_key` 对象（均包含 `id`、`secret`），
随后重启；旧 token 全部过期后可以删除 `previous_key` 对象。模块不自动轮换密钥。
若多个进程需要滚动部署，先让全部进程以旧密钥签发、同时接受新密钥，再切换为新密钥签发、旧密钥验证，
避免尚未更新的验证进程拒绝新 token。密钥配置见 [database 配置](../../guides/configuration.md#database)。

账户的 `users.token_version` 初始为零，签发时写入 JWT 的同名字段。修改密码在同一事务中递增版本，
软删除账户在同一条 UPDATE 中标记 `is_deleted=1` 并递增 `token_version`，物理删除后记录不再存在。
两种删除提交后，该账户此前的 token 立即失效，不影响其他账户。
版本保存在 SQLite，重启和其他连接也能看到撤销结果；重新注册同名账户会生成新 UID，不恢复旧 token。
已经完成的认证不会追溯取消正在执行的业务操作。用户名等身份信息以 token 签发时为准。
移除某把验证密钥会使其签发的全部 token 立即失效。登录签发是受信任的模块内操作，
向外提供的注册和登录入口由其所属模块决定访问策略。

模块只支持当前 schema 的数据库，启动时只创建缺失的表，不修改已有表结构。
注册必须提供密码；模块不生成默认密码，也不提供未认证的密码重置动作。

## 模型提供方配置

`integration.create_llm_provider` 必须提供 `provider_name` 和 `profile`，可选 `description`。
`profile` 的输入和查询结果均为 my-llm 的 `ProviderProfile` 对象。
database 写入时调用 `to_dict()`，将完整配置保存到单个 JSON 列；读取时调用 `from_dict()`
重建提供方及嵌套模型。提供方配置导出后的值必须可 JSON 序列化。

使用方可以构造请求 payload：

```python
from my_llm import Attribute, Config, ModelProfile, ProviderProfile

payload = {
    "provider_name": "Primary",
    "profile": ProviderProfile(
        provider=Attribute(default_value="custom"),
        protocol=Config(default_value="openai_chat"),
        base_url=Config(default_value="https://example.test/v1"),
        models=Attribute(default_value=[
            ModelProfile(model=Attribute(default_value="demo")),
        ]),
    ),
}
```

创建成功后返回生成的 `provider_id`，它是数据库资源 ID。
`integration.list_llm_providers` 和 `get_llm_provider` 返回行包含
`provider_id`、`provider_name`、重建的 `profile` 对象、`description` 和 `created_at`。
提供方配置对象和嵌套模型均为调用方可独立修改的结果；命中缓存时也保持隔离。

`integration.update_llm_provider` 必须提供 `provider_id`；可选 `provider_name`、
`description` 和 `profile`，省略或传 `None` 均保留原值。
传入 `ProviderProfile` 时整份替换已存配置，不合并内部字段；
传 `ProviderProfile()` 清空已有配置声明。提交后使用重建的提供方配置对象更新已有缓存。

## 删除约定

业务 `delete_*` 动作默认软删除，设置 `is_deleted=1`。账户、会话、提供方、MCP 和定时任务
支持在 payload 中显式提供布尔值 `forever: true` 做物理删除，也可清除此前软删除的行。
普通消息与压缩消息始终只做软删除，两个消息删除接口传 `forever: true` 返回 `1001`；
所有删除接口中，forever 使用非布尔类型也返回 `1001`。
软删除保留唯一约束占用，账户用户名在物理删除前不能用于新账户。

| 动作 | 选择目标的 payload 字段 |
| --- | --- |
| `account.delete_account` | `user_uid` |
| `account.delete_conversation` | `user_uid`、`conversation_uid` |
| `context.delete_messages` | `user_uid`、`conversation_uid`、`messages`（节点 ID 列表），可选 `name`；`__COMPRESSOR__` 选择压缩消息，其余选择普通消息 |
| `context.delete_compressed_contexts` | `user_uid`、`conversation_uid`、`message_uids` |
| `integration.delete_llm_provider` | `provider_id` |
| `integration.delete_mcp_server` | `mcp_id` |
| `schedule.delete_cron_task` | `task_id` |

常规软删除只修改目标行的 `is_deleted`；账户软删除还在同一行原子递增 `token_version` 以持久撤销旧 token。
软删除不级联修改或删除关联资源。业务查询通过 SQL 可见性条件过滤软删除数据；
账户或会话软删除后，其关联会话、消息、压缩消息和任务不会出现在查询结果中，关联行保持不变。
普通消息和压缩消息独立删除，删除其中一条消息不改变另一条消息的删除状态。
消息和分支读取命中缓存时也检查账户、会话是否可见。消息树读取两张表中的软删消息以保留拓扑信息，
用来连接未删除的后代；删除压缩父消息后，其未删除后代仍可出现在所选分支中。
对外消息列表只返回存活消息。并发读取产生的旧结果不会覆盖后来更新的会话缓存。

账户、会话的物理删除由外键级联清理关联数据，包括消息链和各模型的向量。
消息级删除保留消息记录和原始父子关系，用于消息链构建；整个账户或会话物理删除时由外键级联移除这些记录。
软删除保留各模型的向量，向量检索通过消息和父记录的可见性条件过滤结果。
显式向量同步只补齐存活消息的缺失向量，其状态中的 `deleted` 保持为零。
物理级联删除统一由外键约束完成；内存 LRU 的失效和回收不属于业务记录删除。

## 生命周期

密码计算、技能包检查和消息树投影使用框架的共享 Computer。
框架在加载 database 前启动计算池，在 database 关闭后停止计算池；模块无需自行启停它。
独立使用 StoreManager 时，调用方也需先启动 Computer，并保持其所属事件循环持续运行到存储关闭完成。
计算池的跨线程提交和取消语义见[子进程计算](../computer.md)。

DatabaseHost 使用 `@bus.subscriber` 声明类，三个处理方法分别通过 `@bus.handles` 声明模块内事件名：
会话消息读写的 `module="agent"`，通用存储请求的 `module="*"`；事件前缀和 database 订阅组自动设置。
构造不登记处理器，也不启动存储。DatabaseModule 在 `main.py` 的 `startup()` 中先启动存储，
再调用 `bus.handle(host)` 登记前台事件处理器。
`shutdown()` 先 `await bus.aunhandle(host)` 注销该对象并等待已捕获的调用结束，再释放存储线程。
已经捕获但尚未进入方法的请求仍在存储可用时完成，关闭过程不重新启动服务。
健康检查同时检查存储和对象订阅是否就绪，注销等待期间报告不健康，不发出 SQL 查询。
消息和业务资源列表的缓存仅保存在存储线程内，受容量和过期时间限制；停止后清空，重新启动时按需从 SQLite 加载。
表结构、消息树、删除事务和索引见[消息树与压缩消息存储](../../development/modules/database.md)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 消息节点 | 由 `node_id` 标识、通过 `parent_id` 连接的会话分支节点；普通消息和压缩消息均参与消息树。 |
| 存储服务 | database 内部按 `account`、`context` 等名称登记的业务实现，通过 `服务名.方法别名` 选择动作；跨模块仍通过事件访问。 |
| token | 登录签发的有有效期 JWT；证明签发时的用户身份，不代表对任意业务资源的访问权限。 |
