# 安装与启动

## 准备独立环境

Alira 要求 Python 3.12+；模块依赖解析与安装需要 `uv` 命令可用。
发行包名是 `alira-harness`，Python 包名和命令名均为 `alira`。

可以安装发行包，也可以从源码准备独立环境：

```bash
uv venv
uv pip install alira-harness
```

```bash
git clone https://github.com/JJJJSTIYYYY/alira.git
cd alira
uv sync --locked
uv run alira
```

初次 `uv sync --locked` 安装项目及默认 dev 组。每个 checkout 使用独立虚拟环境，避免不同项目的模块依赖互相覆盖。
已有通过 Alira 安装的模块包时，后续补齐项目环境使用 `uv sync --locked --inexact`，保留项目依赖锁之外的模块包。

## 安装用户全局命令

每份 Alira 部署首次在终端执行无参数的 `uv run alira` 时，都会独立询问是否安装用户全局命令。仅 `y` / `Y` 接受；
拒绝后仍可使用 `uv run alira ...`。非交互执行只显示帮助，留待后续终端执行时询问。
通过发行包安装时，可先激活对应环境，再执行 `alira`，触发同一安装流程。

用户只有一份用户全局启动器，最后一次接受安装的 Alira 部署接管它。启动器固定该 Alira 部署的 Alira 包路径和 Python 解释器；从任意工作目录执行都会启动该 Alira 部署，无需激活环境或经过 `uv run`。该 Alira 部署和解释器必须保留在原位置。再次运行另一份已经询问过的 Alira 部署不会自动抢回全局命令。
安装器在 POSIX 系统使用 `~/.local/bin`，Windows 使用 `~/bin`。需要新增 PATH 时会写入 shell 启动配置，
并打印当前终端需要执行的 PATH 设置；新终端直接生效。Bash 同时配置交互和登录终端，Zsh 遵循 `ZDOTDIR`，Fish 遵循 `XDG_CONFIG_HOME`；Windows 更新用户 PATH 并通知桌面环境。

## 安装独立模块仓库

内置模块仍位于已安装 Python 包的 `alira/modules/`。外部模块可以放在任意绝对路径，
无需复制到内置目录，也无需手工设置 `PYTHONPATH`：

```bash
alira init my_module
alira add ./my_module
alira list
alira run my_module
```

`init` 创建独立 Git 仓库，`my_module` 等相对路径基于当前工作目录；`add` 登记本地源码目录时同样按当前工作目录解析相对路径，并持久记录解析后的绝对路径。`add` 的裸模块名按已登记模块名或内置模块查找；登记当前目录下的源码目录时使用带路径的写法，如 `./my_module`。已有仓库可直接 `add`。从其他工作目录执行也能找到这些模块。
`list` 只列出已通过 `add` / `install` 登记的模块及其记录版本，不扫描或导入源码、不启动服务或安装依赖。
尚未登记的内置模块或外部源码不会列出；`--no-sync` 登记的模块也会列出，这不代表其 Python 依赖已经安装。
内置模块根固定为该 Alira 部署的 `alira/modules/`；独立外部仓库通过 `add` 登记。详见[命令与依赖管理](commands.md)。

## 启动和退出内核

```bash
uv run alira run
```

不指定模块名时只启动内核服务。命令会等待退出信号，不会因为没有模块而立即结束。
`alira run` 默认先检查并按需同步已声明模块的环境，再进入运行阶段；单纯查看帮助不会进行这些操作。

启动已准备好的自有模块时，先用 `alira add <module>` 登记模块及其依赖，再用 `alira run <module>` 选择启动模块及其前置模块。
文档中的 `<module>`、`<source>` 等是占位符，执行前替换为实际值。

Ctrl+C 和 SIGTERM 会触发内核清理：先关闭模块，再关闭其他内核服务。Ctrl+C 的退出码为 130。
若 SIGTERM 到来时仍在执行 `startup()`，信号只设置退出标志，需等待启动返回后才能进入清理。
模块启动失败会立即记日志并跳过其依赖方，无关分支继续启动；单个模块启动失败不会自动终止整个应用。
上线前需要检查模块自己的就绪结果，不能只观察进程是否还在运行。

需要在当前进程内重载模块时，可接入 [hotreload 模块](../../src/alira/modules/hotreload/README.md)。它使用内核的[定向卸载与重新发现](../modules/declaration-lifecycle.md#定向卸载与重新发现)接口，连同受影响的后置模块一起处理。CLI 没有控制另一个运行进程的重载命令。更新仍在共享的包或原生扩展时，请重启进程。

## 两层同步选项

在共享项目虚拟环境中，uv 使用项目依赖锁 `uv.lock`，Alira 使用模块依赖锁 `modules.lock.json`。若出现每次启动都切换共享包版本，见[常见问题](troubleshooting.md#为什么每次运行都卸载并重新安装同一个包)。

```bash
uv run --no-sync alira sync
```

这里的 `--no-sync` 属于 uv，跳过外层项目环境同步，Alira 仍会执行 `sync`。
`uv run alira run --no-sync` 中的选项则属于 Alira，会跳过它的启动依赖准备。

实现依据：[CLI 分发](../../src/alira/cli/entrypoint.py)、[应用进程](../../src/alira/cli/application.py)、
[模块管理器](../../src/alira/kernel/module/module_manager.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| Alira 部署 | 由实际加载的 Alira 包目录标识的一份安装；应用配置和模块安装记录按此目录区分。 |
| 项目依赖锁 | `uv.lock`；由 uv 管理，记录项目 Python 依赖的解析版本。 |
