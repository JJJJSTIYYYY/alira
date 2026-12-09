# 框架开发

本目录面向修改 Alira 内核、CLI 和应用基础设施的维护者，说明当前实现及边界。

| 文档 | 内容 |
| --- | --- |
| [架构与职责](architecture.md) | 分层、源码位置、静态声明和运行实例的区别 |
| [依赖管理实现](dependency-management.md) | 来源发布、解析、锁、安装、事务恢复与包保护 |
| [运行与通信](runtime.md) | 内核服务顺序、模块并发启动、退出和 Apixis 所有权 |
| [配置与日志](configuration-logging.md) | 配置读取、日志工作线程、完成与持久性边界 |
| [消息树与压缩消息](database-messages.md) | 独立压缩消息表、节点外键、分支合并与删除事务 |
| [审查结论](review-notes.md) | 已确认缺陷、已知限制与设计取舍的区分 |
| [测试命令](testing.md) | 环境准备、框架与全量测试、覆盖率及发行检查 |

修改实现时同步更新对应说明、公开 docstring 和行为测试。接口使用方式见[模块开发指南](../modules/README.md)，命令操作见[使用指南](../guides/README.md)。
