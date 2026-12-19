# 应用与模块配置

[返回使用指南](README.md)

本页集中说明可配置字段、默认值和生效时机。文件位置与读写关系见[系统文件](system-files.md)，异常处理见[故障排查](troubleshooting.md)。

## Alira 应用配置

Alira 应用配置在导入时读取，优先级为：

1. 当前 Alira 部署的 `~/.alira/projects/<root-hash>/config.yaml`。
2. 用户全局默认 `~/.alira/config.yaml`。
3. 代码内置默认值。

按配置项逐项查找：缺失或 `null` 使用下一层，`false`、`0` 和空字符串保留。两份文件都必须是 YAML 映射；缺失文件不自动创建。修改后需重启。Alira 应用配置不读取工作目录的 `config.yaml`。

| 配置项 | 默认值 | 用途 |
| --- | --- | --- |
| `LOG.debug_level` | `DEBUG` | 日志最低级别；内置级别为 `DEBUG`、`INFO`、`WARN`、`ERROR` |
| `LOG.trace` | `true` | 是否启用 trace 输出 |
| `LOG.max_log_file_size` | `5242880` | 单个日志文件的轮转大小，单位为字节，须为正值 |
| `LOG.log_buffer_size` | `1024` | 日志记录缓冲容量，须为正值 |
| `RUNTIME.cache_clean_interval` | `300` | 内核资源清理器的周期，单位为秒 |
| `COMPUTER.pool_size` | `4` | 全局 `computer` 的最大计算子进程数，须为正整数；启动时预热一个，其余按任务需求创建 |
| `COMPUTER.keep_alive_ms` | `60000` | 额外计算子进程的空闲保活时间，单位为毫秒，须为非负整数；`0` 表示空闲即回收，最后一个可用进程持续保活 |

```yaml
LOG:
  debug_level: INFO
  trace: false
  max_log_file_size: 5242880
  log_buffer_size: 1024
RUNTIME:
  cache_clean_interval: 300
COMPUTER:
  pool_size: 4
  keep_alive_ms: 60000
```

Apixis 的 `APIXIS` 配置由 Apixis 自行读取，不属于 Alira 应用配置。

## 模块业务配置

agent、database、web 各自在导入 `config.py` 时读取同目录 `config.yaml`。文件、字段缺失或 `null` 使用模块代码默认值；修改后重启。它们不继承 Alira 应用配置，`module.yaml` 只声明身份和依赖。下表列出代码默认值，源码目录中的实际 `config.yaml` 可以覆盖它们。

### agent

| 字段 | 默认值 | 导出常量 |
| --- | --- | --- |
| `generation_ttl` | `600` | `GENERATION_TTL` |
| `container_ttl` | `6000` | `CONTAINER_TTL` |
| `graph_cache_ttl` | `600` | `GRAPH_CACHE_TTL` |

当前运行入口尚未使用这三个 TTL 常量，不会据此自动回收 Agent 生成上下文。

### database

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `sqlite.database` | `<ALIRA_HOME>/sqlite/alira.sqlite3` | SQLite 数据库文件 |
| `sqlite.embedding_model` | `""` | 消息向量模型 |
| `sqlite.embedding_enable` | `false` | 是否启用消息向量化 |
| `sqlite.embedding_options` | `{}` | 向量模型选项 |
| `sqlite.vector_dimension` | `640` | 向量维数 |
| `worker_count` | `4` | 存储线程中的请求处理任务数 |
| `cache.max_size` | `1024` | LRU 缓存最多保存的键数 |
| `cache.hot_cache_default_expire_seconds` | `600` | 热缓存默认过期秒数 |
| `cache.static_cache_default_expire_seconds` | `604800` | 静态缓存默认过期秒数 |
| `auth.active_key.id` | `"primary"` | 当前签名密钥的标识，写入 JWT 的 `kid` |
| `auth.active_key.secret` | `""` | 当前 HS256 密钥，至少 32 字节；环境变量 `ALIRA_JWT_ACTIVE_SECRET` 优先 |
| `auth.previous_key.id` | `""` | 上一把密钥的标识，与当前标识不同 |
| `auth.previous_key.secret` | `""` | 上一把验证密钥；环境变量 `ALIRA_JWT_PREVIOUS_SECRET` 优先 |
| `auth.token_ttl_seconds` | `3600` | 登录 token 有效秒数，必须为正整数 |
| `auth.issuer` | `"alira.database"` | JWT 签发者，签发和验证时使用同一值 |
| `auth.audience` | `"alira"` | JWT 接收方，签发和验证时使用同一值 |

`ALIRA_HOME` 固定为 `~/.alira`。`worker_count` 是存储线程内的请求处理任务数。
默认没有可用的签名密钥。需要密码登录时，配置随机生成且至少包含 32 字节的当前密钥；
未配置时其他数据库功能仍可使用，但登录不能签发 token。上一把密钥的标识和密钥必须同时设置或同时留空。
密钥不会由模块自动生成或自动轮换；配置和环境变量均在模块配置导入时读取，变更后重启。
轮换步骤及外部模块接入方式见 [Database 认证接口](../modules/database/README.md#用户认证与-token)。

### web

| 字段 | 默认值 | 用途 |
| --- | --- | --- |
| `base_url` | `http://localhost:2712` | 服务 URL，启动时使用其中的主机和端口 |
| `startup_timeout` | `30` | 等待服务启动的超时，单位为秒 |
| `shutdown_timeout` | `30` | 服务退出和取消清理各等待阶段的超时，单位为秒 |

Web 模块提供 FastAPI 服务，运行入口见[main.py](../../src/alira/modules/web/main.py)。

## 日志

日志固定写入 `~/.alira/logs/<logger-name>/`，按日期、本次进程的日志初始化时间后缀和轮转序号命名。
记录同时输出到终端，error/exception/critical 输出到 stderr，其余输出到 stdout。
文件写入由后台线程负责；应用退出时会排空已接收日志。
未启动写入线程时缓冲仅保留容量内的最新记录，运行中的缓冲满时会让日志调用方等待队列腾出空间。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| Alira 应用配置 | 由 `alira.shared` 读取的应用级配置，来源于当前部署的配置覆盖文件、用户全局默认文件及代码默认值。 |
