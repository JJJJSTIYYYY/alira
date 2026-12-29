# 文档导航

先按读者选择目录，再按任务查阅主题。每个主题只保留一份完整说明，其他页面链接到对应章节。

| 读者 | 入口 | 回答的问题 |
| --- | --- | --- |
| Alira 使用者 | [使用指南](guides/README.md) | 怎么安装、运行和配置，文件何时读写，出错后如何处理 |
| 模块作者 | [模块开发](modules/README.md) | 怎么组织和声明模块，如何管理资源、发布事件及使用公共接口 |
| 框架开发者 | [框架开发](development/README.md) | 内部组件如何协作，状态和资源由谁拥有，怎样验证修改 |

## 按任务查找

- 安装并运行：[安装与启动](guides/getting-started.md)、[命令参考](guides/commands.md)。
- 修改设置：[应用与模块配置](guides/configuration.md)。
- 查文件关系：[系统文件与读写流程](guides/system-files.md)。
- 处理失败：[故障排查](guides/troubleshooting.md)。
- 编写模块：[目录与边界](modules/conventions.md)、[声明与生命周期](modules/declaration-lifecycle.md)、[通信接口](modules/communication.md)。
- 跨仓库复用公共类型：[独立仓库间导入 shared](modules/conventions.md#独立仓库间导入-shared)。
- 接入已有模块：[agent](modules/agent/README.md)、[database](modules/database/README.md)。
- 修改内核：[架构](development/architecture.md)、[模块管理](development/module-management.md)、[内核运行](development/kernel-runtime.md)。
- 在线重载模块可查阅 [hotreload 使用说明](../src/alira/modules/hotreload/README.md)、[定向卸载与重新发现](modules/declaration-lifecycle.md#定向卸载与重新发现)和[热重载实现与边界](development/hotreload-readiness.md)。
- 验证修改：[测试命令](development/testing.md)；已确认问题与设计取舍见[审查记录](development/review-notes.md)。

## 文档归属

使用者的操作、配置字段、文件生命周期和排错写在 guides；模块作者的模块接口契约和调用示例写在 modules；框架内部算法、存储结构、所有权、测试命令和审查写在 development。

模块专题在所属读者目录内继续按模块组织：公开接口位于 modules/<name>/，实现专题位于 development/modules/<name>.md。面向使用者的模块配置集中在配置指南中，按模块分节。

新增内容先检查现有主题，优先补充对应章节。只有读者或责任不同才拆页；引用其他主题时给出链接，不复制完整模块接口契约。项目 README 保持简介和入口，docs/README.md 维护总导航。

反复使用且可能有歧义的术语在所在文档末尾简要解释，正文使用带对象或用途定语的完整名称。只出现一次的模糊用词直接补定语，不为此增设术语条目。

文档以当前源码和行为测试为依据，不维护测试结果存档或完整回归用例列表。只有 development 可以保留明确标注的历史决策和方案；其他目录只描述当前支持的行为。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块接口契约 | 模块公开类型、调用方式及其完成、失败、取消和资源清理等行为约定。 |
