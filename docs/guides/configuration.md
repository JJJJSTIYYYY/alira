# 配置、状态与日志

## 应用配置

Alira 的公共配置在进程当前工作目录的 `config.yaml` 中读取，导入配置模块时生效；修改后需重启。
不存在的文件、缺失项或值为 `null` 的项使用默认值。配置文件必须是 YAML 映射。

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

模块的业务配置由模块自行拥有，不能通过根配置推断业务模块的部署契约。
Apixis 的 `APIXIS` 配置由 Apixis 自行读取，不属于上述公共配置模型。

## 状态目录

应用目录常量统一定义在 `alira.shared.application.config`，均为字符串，不从配置文件或环境变量读取：

| 常量 | 目录 |
| --- | --- |
| `ALIRA_HOME` | `~/.alira` |
| `ALIRA_HOME_PROJECTS` | `~/.alira/projects` |
| `ALIRA_HOME_LOGS` | `~/.alira/logs` |
| `ALIRA_HOME_TMP` | `~/.alira/tmp` |

内核和业务模块统一使用 `ALIRA_HOME`。
依赖解析、安装和源码卸载备份在 `ALIRA_HOME_TMP` 下创建临时子目录，操作结束后清理。
源码发布在 `ALIRA_HOME_PROJECTS/.alira-staging` 下准备；`init` 的暂存目录位于目标目录的父目录下。
安装的 Alira 包内置模块根确定状态命名空间，与当前工作目录无关；`ALIRA_MODULES_DIR` 可显式覆盖该根：

```text
~/.alira/projects/<sha256(realpath(modules_root))[:16]>/
```

| 文件 | 内容 |
| --- | --- |
| `modules.json` | 模块声明，记录绝对源码位置、版本、来源、前置模块和 requirements 指纹 |
| `modules.lock.json` | 模块锁，记录内核/Python 身份、源码指纹、受管包版本和归档哈希 |
| `.lock` | 跨进程修改互斥文件；文件存在不代表仍被占用 |
| `lock.info` | 当前操作的 PID、主机名、时间和操作名，供锁冲突诊断 |
| `journal.json` | 中断恢复所需的原始声明、锁快照及发布记录 |
| `sources/<name>/` | 从 ZIP 或 GitHub 快照安装的源码；本地仓库保留在其原位置 |

移动 Alira 包的内置源码根会改变状态命名空间。不同安装根的状态隔离并不隔离 Python 包；包仍安装到当前解释器。
首次无参数命令的安装询问结果保存在 `~/.alira/command-install.json`。
框架不支持跨主机共享 `.alira`。PID 和主机名保留为诊断信息，恢复不依靠它们判断 journal 是否仍有活跃所有者。

## 日志

日志固定写入 `~/.alira/logs/<logger-name>/`，按日期、本次进程的日志初始化时间后缀和轮转序号命名。
记录同时输出到终端，error/exception/critical 输出到 stderr，其余输出到 stdout。
文件写入由后台线程负责；应用退出时会排空已接收日志。
未启动写入线程时缓冲仅保留容量内的最新记录，运行中的缓冲满时会对调用方施加背压。

## 中断后的恢复

修改命令通过文件锁串行化，最多等待 30 秒；超时显示锁拥有者信息。
取得锁后，残留 journal 视为上一次未完成的事务，不使用记录中的 PID 存活检查，避免 PID 复用误判。

`alira run` 在未指定 `--no-sync` 时，会在启动准备中自动恢复残留 journal。
其他修改命令在状态已改变时要求显式恢复，例如：

```bash
uv run --no-sync alira sync --repair
```

`--repair` 先恢复声明和锁的原始快照，再执行这次同步。若状态未改变，残留 journal 可直接清理。
恢复不撤销已发布源码或所有 Python 包变动；后续同步用于让环境重新收敛到声明和锁。
若 journal 内容损坏或无法写回，不要直接把锁文件删除当作恢复，应先检查错误信息和保留的快照。

| 退出码 | 含义 |
| --- | --- |
| `0` | 命令成功；应用中单个模块启动失败仍需查看日志 |
| `1` | 声明、锁、解析、恢复或普通文件操作失败；拒绝永久删除也使用该码 |
| `2` | 命令行参数错误，或并发修改锁等待超时 |
| `3` | 依赖安装或卸载失败 |
| `130` | Ctrl+C 或任务取消 |

实现依据：[配置读取](../../src/alira/shared/application/config.py)、[YAML 读取](../../src/alira/utils/config.py)、
[日志](../../src/alira/shared/logger.py)、[事务恢复](../../src/alira/kernel/module/dependencies/ledger.py)、
[CLI 错误处理](../../src/alira/cli/entrypoint.py)。
