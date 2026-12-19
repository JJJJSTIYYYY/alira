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
`previous_response_id` 选择普通消息节点，省略时选择默认最新分支；显式传 `"-"` 可复用已有分支缓存。
用户和会话必须已创建，`platform` 用于 agent 身份，不构成另一份数据库消息分区。

保存时消息应已具备正确的消息节点、父消息节点和生成标识。请求和消息对象通过共享引用传递，
前置插件可在数据库处理器执行前修改它们；DatabaseHost 自身不修改输入消息。
普通消息进入 `messages`；名称为 `__COMPRESSOR__` 的消息进入 `compressed_context`，
其 `parent_id` 用作 `last_node_id`，必须引用同一会话中的普通消息节点。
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

## 用户认证与 token

`account.create_user` 接受 `{"user_name": str, "password": str}`，返回生成的
`user_uid` 和 `user_name`。密码必须为 1–1024 个字符，保留首尾空格；数据库的
`users.password` 只保存带随机盐的 PBKDF2-HMAC-SHA256 编码，身份查询不返回密码或哈希。

`account.verify_user` 只负责验证密码并签发 token。payload 包含 `password`，以及
`user_name` 或 `user_uid`；同时提供两个身份字段时，两者必须匹配同一个账户。
成功结果为 `{"success": True, "code": 0, "messages": {"token": str}}`。
用户不存在、密码不匹配、旧账户未设置密码均返回代码 `2006` 和相同的错误消息；
缺少密码等无效输入返回 `1001`。身份查询使用 `account.get_user`，不验证密码，也不生成 token。

database 自身的存储请求不做用户存在性预检查、密码验证或 token 鉴权；
`account.verify_user` 仅在被显式调用时执行登录认证，`account.get_user` 仅执行显式身份查询。
文件上传只需要文件路径与工作目录，技能导入的 `user_uid` 仅选择保存目录，不要求账户已注册。
会话等数据库记录仍受外键约束，引用不存在的账户会返回约束错误 `3001`。
外部模块按需使用以下两个共享接口，
它们只验证 token，不查询数据库，也不判断用户是否有权访问具体会话或文件：

```python
from alira.modules.database.src.shared import (
    TokenAuthenticationError, require_token, verify_token,
)

def current_user(token: str):
    claims = verify_token(token)
    return claims.user_uid

@require_token
async def protected_operation(token: str, value: str):
    return value

class ExternalService:
    @require_token(token_arg="payload", token_field="token")
    async def protected_query(self, payload: dict):
        return {"success": True, "messages": {"accepted": True}}
```

`verify_token` 接受不含 `Bearer ` 前缀的原始 token，返回不可变的 `TokenClaims`，
包含 `user_uid`、`user_name`、`issued_at`、`expires_at`。`require_token` 支持同步/异步函数和实例方法，
从指定参数或字典字段提取 token，验证通过后原样调用函数；失败不会执行函数体。
需要读取认证身份时直接调用 `verify_token`，不必同时套用装饰器。
`TokenAuthenticationError` 表示缺失、无效或过期 token，外部模块自行映射为访问拒绝，
例如 HTTP 401。`TokenConfigurationError` 表示部署密钥配置错误，应作为服务配置故障处理。
组合 `@query` 时，将 `@require_token` 放在最外层可由外部模块的请求入口捕获认证异常；
放在 `@query` 内层时，认证失败会转换为 `success=False`、`code=2006` 的标准结果。
两种顺序均保留注册信息。存储运行时也会将未捕获的认证异常转换为同样的标准失败结果。
外部模块声明对 database 的运行时依赖以确保其依赖包可用；业务数据继续通过事件请求，
本地 token 校验不需要调用存储服务。

token 使用 PyJWT 的 HS256 实现，固定验证算法、签名、签发者、接收方、有效期和必需字段。
当前密钥用于签发，当前与上一把密钥用于验证，JWT 的 `kid` 只从这两把已配置的密钥中选择。
单实例部署轮换时，将当前密钥及标识保存到 `auth.previous_key`，在 `auth.active_key`
配置一把新的密钥及不同标识，然后重启。最后一个旧 token 过期后可以移除上一把密钥。
若多个进程需要滚动部署，先让全部进程以旧密钥签发、同时接受新密钥，再切换为新密钥签发、旧密钥验证，
避免尚未更新的验证进程拒绝新 token。密钥配置见 [database 配置](../../guides/configuration.md#database)。

验证不维护撤销列表，用户名等身份信息以 token 签发时为准；删除账户或修改其密码不会立即撤销已有 token。
移除某把验证密钥会使其签发的全部 token 立即失效。登录签发是受信任的模块内操作，
向外提供的注册和登录入口由其所属模块决定访问策略。

旧数据库启动时会自动添加缺失的 password 列，保留已有用户，并将密码保持为 `NULL`。
这些旧账户需通过可信的数据维护流程设置密码后才能登录。
模块不生成默认密码，也不提供未认证的密码重置动作。

## 生命周期

DatabaseHost 使用 `@bus.subscriber` 声明类，三个处理方法分别通过 `@bus.handles` 声明模块内事件名：
会话消息读写的 `module="agent"`，通用存储请求的 `module="*"`；事件前缀和 database 订阅组自动设置。
构造不登记处理器，也不启动存储。DatabaseModule 在 `main.py` 的 `startup()` 中先启动存储，
再调用 `bus.handle(host)` 登记前台事件处理器。
`shutdown()` 先 `await bus.aunhandle(host)` 注销该对象并等待已捕获的调用结束，再释放存储线程。
已经捕获但尚未进入方法的请求仍在存储可用时完成，关闭过程不重新启动服务。
健康检查同时检查存储和对象订阅是否就绪，注销等待期间报告不健康，不发出 SQL 查询。
消息和业务资源列表的缓存仅保存在存储线程内，受容量和过期时间限制；停止后清空，重新启动时按需从 SQLite 加载。
表结构、锚点外键、删除事务和索引见[消息树与压缩消息存储](../../development/modules/database.md)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 普通消息节点 | 由 `node_id` 标识、可包含多条普通消息的会话分支节点；不包含单独保存的压缩消息。 |
| 存储服务 | database 内部按 `account`、`context` 等名称登记的业务实现，通过 `服务名.方法别名` 选择动作；跨模块仍通过事件访问。 |
| token | 登录签发的有有效期 JWT；证明签发时的用户身份，不代表对任意业务资源的访问权限。 |
