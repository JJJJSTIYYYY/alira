<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira.png" alt="Alira" height="300">

[![PyPI](https://img.shields.io/pypi/v/alira-harness.svg)](https://pypi.org/project/alira-harness/)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat&logo=python)
[![License](https://img.shields.io/badge/License-GPL%203.0-blue?style=flat)](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE)
[![Discord](https://img.shields.io/badge/Discord-Join%20Us-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/tUCQthwK5)
[![QQ群](https://custom-icon-badges.demolab.com/badge/QQ群-639459172-00BFFF?style=flat&logo=tencent-qq)](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info)

[快速开始](https://github.com/JJJJSTIYYYY/alira/blob/develop/README.md#快速开始) · [文档导航](docs/README.md) · [问题反馈](https://github.com/JJJJSTIYYYY/alira/issues)

</div>

Alira 是一个面向 AI Agent 应用的 Python 模块化框架，提供模块声明、依赖管理、生命周期与事件通信基础设施。

内核已趋于稳定，模块声明、依赖管理、生命周期与事件通信已形成统一契约。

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

`list` 列出已通过 `add` / `install` 登记的模块及其安装版本。
外部模块可作为独立 Git 仓库，通过 `alira add /absolute/path/module` 原地登记，运行不依赖当前目录。
全局命令复用安装时的 Python 环境；未安装全局命令时仍可使用 `uv run alira ...`。
运行自有模块前，先按[用户指南](docs/guides/README.md)声明和同步依赖；不带模块名的 `alira run` 只启动内核。
PyPI 发行包名为 `alira-harness`，Python 导入名和命令均为 `alira`。

## 文档

| 面向读者 | 文档 | 内容 |
| --- | --- | --- |
| Alira 使用者 | [用户指南](docs/guides/README.md) | 环境准备、命令、配置、常见问题 |
| 框架开发者 | [框架开发](docs/development/README.md) | 实现细节、职责边界、关键决策与代码审查 |
| 模块作者 | [模块开发](docs/modules/README.md) | 模块规范、生命周期、接口与通信契约 |

[完整文档导航](docs/README.md)。

## 社区

[QQ群](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info) · [Discord](https://discord.gg/tUCQthwK5)

欢迎通过 [Issues](https://github.com/JJJJSTIYYYY/alira/issues) 反馈问题、讨论想法，或提交 Pull Request。

## 许可证

```md
[GNU GPL v3.0](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE)
```

<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira-icon.png" alt="Alira" height="150">

</div>
