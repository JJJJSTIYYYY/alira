<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira.png" alt="Alira" height="300">

[![PyPI](https://img.shields.io/pypi/v/alira-harness.svg)](https://pypi.org/project/alira-harness/)
![Python](https://img.shields.io/badge/Python-3.12+-3776AB?style=flat&logo=python)
[![License](https://img.shields.io/badge/License-GPL--3.0--only-blue?style=flat)](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE)
[![Discord](https://img.shields.io/badge/Discord-Join%20Us-5865F2?style=flat&logo=discord&logoColor=white)](https://discord.gg/tUCQthwK5)
[![QQ Group](https://custom-icon-badges.demolab.com/badge/QQ群-639459172-00BFFF?style=flat&logo=tencent-qq)](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info)

[Quick Start](https://github.com/JJJJSTIYYYY/alira/blob/develop/README.en.md#quick-start) · [Documentation](docs/README.md) · [Issues](https://github.com/JJJJSTIYYYY/alira/issues)

[简体中文](README.md) · [English](README.en.md) · [日本語](README.ja.md)

</div>

Alira is a modular Python framework for AI agent applications, providing infrastructure for Alira module declarations, dependency management, lifecycle management, and event communication.

## Quick Start

Requires Python 3.12+ and uv. Set up the framework environment from source:

```bash
git clone https://github.com/JJJJSTIYYYY/alira.git
cd alira
uv sync --locked
uv run alira
# After entering y/Y to install the global command for your user:
alira list
```

## Built-in Alira Modules

- [] agent: Provides an agent runtime and builds agent execution graphs with apixis
- [] database: Provides SQLite-based data storage services
- [] mcp: Provides MCP extensions based on FastMCP
- [] docker-sandbox: Provides a command-line entry point to an isolated environment based on a Docker sandbox
- [] cron: A scheduled task system that provides task scheduling
- [] plugin: A plugin system with hot reloading
- [] web: A built-in FastAPI service and Vue frontend
- [] app: A built-in Electron client

## Documentation

| Audience | Documentation | Contents |
| --- | --- | --- |
| Alira users | [User Guide](docs/guides/README.md) | Environment setup, commands, configuration, and FAQ |
| Framework developers | [Framework Development](docs/development/README.md) | Implementation details, responsibility boundaries, key decisions, and code reviews |
| Alira module authors | [Module Development](docs/modules/README.md) | Module conventions, lifecycle, interfaces, and module communication rules |

[Full documentation index](docs/README.md) · [System files and read/write flows](docs/guides/system-files.md) (Chinese).

## Community

[QQ Group](https://qun.qq.com/universal-share/share?ac=1&authKey=ommoQrT2zhzHU%2FUxv8pfGCJbNifW%2BJyUAFBkNdzkHTPUxdxCnlgxm5aNgGslTmdE&busi_data=eyJncm91cENvZGUiOiI2Mzk0NTkxNzIiLCJ0b2tlbiI6Im9ZZkdNUWZnSVV1Y2REeUhKNnlTbWEwc05Bb093djRzUXdXNE55dklBVnlBQk9XbGNpS0ZXSDlzK3orSW1sQ3YiLCJ1aW4iOiIzMTI5NDI0NTcyIn0%3D&data=OGTchcr80RAQg8Z8_GZTdvBb7kZDeM9B3hHcNqLaAX2ZK_KYq260C4CubblEBT1bK5fP6zgtnCk2D8fIoph1ZQ&svctype=4&tempid=h5_group_info) · [Discord](https://discord.gg/tUCQthwK5)

Report issues, discuss ideas through [Issues](https://github.com/JJJJSTIYYYY/alira/issues), or submit a pull request.

## License

Copyright (C) 2026 JJJJSTIYYYY

Alira is licensed under the [GNU GPL v3.0 only](https://github.com/JJJJSTIYYYY/alira/blob/develop/LICENSE). You may redistribute and modify it under the terms of this license. It comes without any warranty.

<div align="center">

<img src="https://raw.githubusercontent.com/JJJJSTIYYYY/alira/develop/docs/image/alira-icon.png" alt="Alira" height="150">

</div>

## Terms

| Term | Meaning in this document |
| --- | --- |
| Alira module | A functional unit described by `module.yaml` and integrated through `main.py`; distinct from a Python module or package. |
