# 配置与日志实现

[返回框架开发](README.md)

## 配置读取

[`YamlConfig`](../../src/alira/utils/config.py)通过 `yaml.safe_load` 读取调用方指定的文件，只接受 YAML mapping；文件缺失或空文件得到空配置。点分路径逐层读取 mapping，缺键或 null 返回调用方默认值，不支持表达式执行。

[`shared/application/config.py`](../../src/alira/shared/application/config.py)在导入时读取工作目录的 `config.yaml` 并导出常量，不提供热重载。应用全局配置和日志属于 shared；业务模块拥有各自配置结构。内核和业务模块统一使用固定为 `~/.alira` 的 `ALIRA_HOME`；项目状态、日志、临时目录由对应 `ALIRA_HOME_*` 常量定义，均不从配置读取。

`LOG.debug_level`、`LOG.trace`、`LOG.max_log_file_size`、`LOG.log_buffer_size` 控制日志；`RUNTIME.cache_clean_interval` 控制定时清理。配置名、默认值和运行命令见[使用指南](../guides/README.md)。更改默认值或读取位置时同步更新配置测试和用户说明；不要因配置名有全局前缀就把业务服务实现移入 shared。

## 日志路径与队列

[`Logger`](../../src/alira/shared/logger.py)的实例共享一个 LogWriter。文件根固定为 `~/.alira/logs`，按 logger 名称和日期输出；文件带日志类初始化时的时间后缀及轮转序号。logger 名称禁止空值、目录分隔符、点目录和 NUL；`write_log` 还检查解析后的路径仍在 logger 目录内。

控制台输出在调用线程同步执行，普通日志去 stdout，错误/异常/critical 去 stderr。文件记录进入有界队列，由单独线程按 logger 分组、批量 UTF-8 写入。工作线程已启动且队列满时，生产者等待；启动前队列满会淘汰最早记录并计数，工作线程启动后报告丢弃数量。正在停止时的新记录只输出控制台。

文件名为 `YYYY-MM-DD_HHMMSSmmm[_index].log`。同一进程的日志器共享日志类初始化时生成的时间后缀，
写入线程重启和跨日轮转沿用该后缀。轮转仅由当前进程协调，不提供跨进程文件锁。

批量写入每批打开、追加、关闭文件，不跨批持有文件句柄。低流量按默认 0.2 秒周期唤醒写入，
满批会立即通知工作线程；周期不是慢磁盘下的完成时限。
文件大小限制在记录边界处理；单条记录超过上限时独占文件，不拆断 UTF-8 记录。写成功只保证送入操作系统页缓存，不承诺 fsync 或断电耐久性。

## 生命周期与错误

`start()` 启动共享工作线程；`flush()` 等待调用前已接受的记录完成，并传播文件错误；`stop()` 排空已接受记录并 join 工作线程。异步 API 将同步屏障放到 `asyncio.to_thread`，不在事件循环内等待条件变量。

应用 lifespan 将 Logger 作为最先启动、最后关闭的内核服务。`Logger.file_logging()` 另提供同步上下文所有权接口，嵌套使用通过 hold 计数延长线程寿命；当前 CLI 入口没有使用这个上下文。进程 atexit 也尝试 stop，可写出管理命令尚未排空的记录，但不能保证强杀或异常进程终止时写完所有记录。

工作线程遇到普通写入异常会保留错误、报告到 stderr，并推进完成标记以避免屏障永久阻塞；下一次屏障抛 RuntimeError，不自动重放失败批次。按 logger 分组的一个目录写入失败不阻止其他名称继续尝试写入。

批处理减少逐条打开文件的成本；独立线程负责转移文件操作，不意味着线程本身提高总吞吐量。
日志基准运行方式见[测试命令](testing.md#日志基准)。

`AliraLogHandler` 把标准库 LogRecord 的原始来源、时间和 traceback 转交应用日志。
WARNING 使用 WARN 阈值，CRITICAL 使用 ERROR 阈值；低于 DEBUG 的记录还受 trace 开关控制。它不改变业务模块的资源所有权，也不把文件写入完成等同于业务事件完成。
