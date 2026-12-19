<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira.png" alt="Alira" height="300">

[![PyPI](https://img.shields.io/pypi/v/alira-harness.svg)](https://pypi.org/project/alira-harness/)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat&logo=python)
[![License](https://img.shields.io/badge/License-GPL--3.0--only-blue?style=flat)](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE)
[![Discord](https://img.shields.io/badge/Discord-Join%20Us-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/tUCQthwK5)
[![QQ群](https://custom-icon-badges.demolab.com/badge/QQ群-639459172-00BFFF?style=flat&logo=tencent-qq)](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info)

[快速开始](https://github.com/JJJJSTIYYYY/alira/blob/develop/README.md#快速开始) · [文档导航](docs/README.md) · [问题反馈](https://github.com/JJJJSTIYYYY/alira/issues)

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)

</div>

Alira 是一个面向 AI Agent 应用的 Python 模块化框架，提供 Alira 模块声明、依赖管理、生命周期与事件通信基础设施。

## 快速开始

需要 Python 3.12+ 和 uv。从源码准备框架环境：

```bash
git clone https://github.com/JJJJSTIYYYY/alira.git
cd alira
uv sync --locked
uv run alira
# 输入 y/Y 安装用户全局命令后：
alira list
```

## 内置 Alira 模块

- [] agent: 提供 agent 运行时，使用 apixis 构建 agent 执行图
- [] database: 提供基于 SQLite 数据库的数据存储服务
- [] mcp: 提供基于 FastMCP 的 mcp 拓展
- [] docker-sandbox: 提供基于 docker 沙箱的隔离环境的命令行入口
- [] cron: 定时任务系统，提供定时任务调度
- [] plugin: 热重载插件系统
- [] web: 内置 FastAPI 服务与 Vue 前端
- [] app: 内置 Electron 客户端

## 文档

| 面向读者 | 文档 | 内容 |
| --- | --- | --- |
| Alira 使用者 | [用户指南](docs/guides/README.md) | 环境准备、命令、配置、常见问题 |
| 框架开发者 | [框架开发](docs/development/README.md) | 实现细节、职责边界、关键决策与代码审查 |
| Alira 模块作者 | [模块开发](docs/modules/README.md) | 模块规范、生命周期、接口与模块通信约定 |

[完整文档导航](docs/README.md) · [系统文件与读写流程](docs/guides/system-files.md)。

## 社区

[QQ群](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info) · [Discord](https://discord.gg/tUCQthwK5)

欢迎通过 [Issues](https://github.com/JJJJSTIYYYY/alira/issues) 反馈问题、讨论想法，或提交 Pull Request。

## 许可证

Copyright (C) 2026 JJJJSTIYYYY

Alira 采用 [GNU GPL v3.0（仅限此版本）](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE) 许可证发布，允许在该许可证条款下再分发和修改，不提供任何担保。

<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira-icon.png" alt="Alira" height="150">

</div>

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| Alira 模块 | 由 `module.yaml` 描述、通过 `main.py` 接入 Alira 生命周期的功能单元；不等同于单个 Python 文件或 Python 包。 |
