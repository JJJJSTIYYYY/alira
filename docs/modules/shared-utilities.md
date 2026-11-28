# 日志与字段校验

[返回模块指南](README.md)

## 使用应用日志

从 `alira.shared` 导入 `logger` 或 `Logger`。应用生命周期统一启停共享写入线程，
模块只输出日志，不单独关闭共享日志器。自定义 `Logger(name)` 用名称区分文件目录，不创建独立写入线程。

`exception()` 附加当前异常堆栈；`separator()` 按 INFO 级别输出。
普通文件日志通过有界队列写入；队列满时同步调用日志方法会等待，慢磁盘下也可能阻塞调用方的事件循环。
`await logger.flush()` 等待已接受记录的文件写入完成，不保证断电后的数据持久性。

独立于应用生命周期使用日志器时，由调用方持有生命周期：

```python
from alira.shared import logger

await logger.start()
try:
    logger.info("Operation completed")
    await logger.flush()
finally:
    await logger.stop()
```

同步调用方可用 `with logger.file_logging():` 持有文件输出；可嵌套，最外层退出时关闭写入线程。
作用域内的 `stop()` 只排空记录，不提前结束外层持有的写入线程。

## 显式文件导出

`await logger.write_log(log_folder, log_file, message)` 在线程池中追加一条记录：

- 目录相对于 `~/.alira/logs/<logger-name>/`，解析后越界会抛 `ValueError`。
- 字典写入 UTF-8 `.jsonl`；其他值转成文本写入 `.log`，每次追加换行。
- 空白目录使用日志器目录，空白文件名使用当前时间生成名称。
- 此接口不经过普通日志队列，也不应用普通日志的文件大小轮转；完成与错误由本次 await 返回或抛出。

实现见[Logger](../../src/alira/shared/logger.py)；配置与路径见[用户指南](../guides/configuration.md)，
队列和生命周期机制见[框架开发](../development/configuration-logging.md)。

## TypedDict 字段完整性

`alira.utils.validate_typed_dict_fields(data, schema, *, non_empty=False) -> None`
适用于数据进入模块边界时检查必填字段；内部已满足该契约时不重复检查。

| 项目 | 行为 |
| --- | --- |
| 必填字段 | 使用 TypedDict 的 `__required_keys__`，遵循继承、`total=False`、`Required`、`NotRequired` |
| 可选与额外字段 | 允许省略可选字段，保留额外字段 |
| `non_empty=True` | 拒绝必填值为 `None`、空字符串或空容器；`0`、`False` 有效 |
| 字段值 | 不检查或转换字段值类型，不复制或修改输入 |
| 成功 | 返回 `None`，调用方继续使用原映射 |
| 失败 | 输入不是 mapping 或 schema 不是 TypedDict 时抛 `TypeError`；缺失或不符合非空要求时抛 `ValueError` |

这是结构完整性检查，不替代业务校验或完整类型验证。
实现见[validation.py](../../src/alira/utils/validation.py)，契约测试见[test_validation.py](../../tests/utils/test_validation.py)。
