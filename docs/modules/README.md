# 模块开发指南

本目录面向编写 Alira 扩展模块的开发者，只说明框架提供的模块契约、组织规范和通信接口。

| 阅读目标 | 文档 |
| --- | --- |
| 声明模块、配置前置依赖、实现启动和清理钩子 | [声明与生命周期](declaration-lifecycle.md) |
| 统一事件模型、请求响应、通知、订阅与方法扩展点 | [通信接口](communication.md) |
| 使用共享日志、导出文件和校验必填字段 | [日志与字段校验](shared-utilities.md) |
| 组织目录、公开业务契约、遵守依赖方向 | [模块结构与边界](structure-contracts.md) |
| 通过事件读取存储、加载和保存 agent 消息 | [Database 事件接口](database.md) |

命令操作与排错见 [使用指南](../guides/README.md)，框架实现见 [开发文档](../development/README.md)。
