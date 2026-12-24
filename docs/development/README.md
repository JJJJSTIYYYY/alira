# 框架开发

面向维护 Alira 内核服务、CLI 和应用基础设施的开发者。本目录说明实现机制、资源所有权和验证方式。

| 文档 | 内容 |
| --- | --- |
| [架构与职责](architecture.md) | 层级方向、组件职责、入口分派和配置读取 |
| [模块管理实现](module-management.md) | 元数据与发现、依赖解析、模块依赖锁、恢复事务和模块依赖图调度 |
| [hotreload 就绪度评审](hotreload-readiness.md) | 端口控制方案、增量启动边界、定向卸载与 Python 依赖准入缺口 |
| [内核运行与退出](kernel-runtime.md) | 内核服务顺序、信号与周期清理 |
| [通信实现与所有权](communication.md) | ComlinkBus、Apixis 核心、源码归属与方法扩展 |
| [计算进程实现](computer.md) | 执行器池、排队、进程回收和内核生命周期 |
| [日志实现](logging.md) | 工作线程、日志队列满时的等待、轮转、日志写入完成屏障和文件错误 |
| [database 存储实现](modules/database.md) | 消息树、压缩消息、表结构、索引与删除事务 |
| [测试命令](testing.md) | 环境准备、定向与全量验证、基准及发行检查 |
| [审查记录](review-notes.md) | 已确认缺陷、历史问题、已知限制与设计取舍 |

命令与恢复操作见[使用指南](../guides/README.md)，公开模块生命周期和事件接口约定见[模块开发](../modules/README.md)。修改实现时同步更新对应说明、公开 docstring 和行为测试。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 内核服务 | 由内核生命周期统一启停的 Logger、Computer、ComlinkBus、ResourceCleaner 和 ModuleManager。 |
