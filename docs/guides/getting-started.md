# 安装与启动

## 准备独立环境

Alira 要求 Python 3.12+；模块依赖解析与安装需要 `uv` 命令可用。
发行包名是 `alira-harness`，Python 包名和命令名均为 `alira`。

当前使用方式以源码 checkout 为基础：

```bash
git clone https://github.com/JJJJSTIYYYY/alira.git
cd alira
uv sync --locked
uv run alira --help
```

初次 `uv sync --locked` 安装项目及默认 dev 组。每个 checkout 使用独立虚拟环境，避免不同项目的模块依赖互相覆盖。
已有通过 Alira 安装的模块包时，后续补齐项目环境使用 `uv sync --locked --inexact`，保留项目锁之外的模块包。

## 确定模块源码根

默认从当前工作目录向父目录查找 `src/alira/modules/`。依赖管理命令要求该目录存在，
或通过 `ALIRA_MODULES_DIR` 指定实际模块源码根。该变量改变源码发现位置，不会自动把任意目录加入 Python 导入路径。
自定义部署仍须保证模块可通过配置的 Python 包路径导入。

```bash
uv run alira list
```

`list` 列出源码名称和入口实例的版本；不可用的入口显示 `-`。它会导入声明入口，但不启动模块、不安装依赖，也不读取模块部署记录。
列出的源码与已通过 `add` 声明的模块是两回事，详见[命令与依赖管理](commands.md)。

## 启动和退出内核

```bash
uv run alira run
```

不指定模块名时只启动内核服务。命令会等待退出信号，不会因为没有模块而立即结束。
`alira run` 默认先检查并按需同步已声明模块的环境，再进入运行阶段；单纯查看帮助不会进行这些操作。

启动已准备好的自有模块时，先用 `alira add <module>` 声明依赖，再用 `alira run <module>` 选择启动模块及其前置模块。
文档中的 `<module>`、`<source>` 等是占位符，执行前替换为实际值。

Ctrl+C 和 SIGTERM 会触发内核清理：先关闭模块，再关闭其他内核服务。Ctrl+C 的退出码为 130。
若 SIGTERM 到来时仍在执行 `startup()`，信号只设置退出标志，需等待启动返回后才能进入清理。
模块启动失败会立即记日志并跳过其依赖方，无关分支继续启动；单个模块启动失败不会自动终止整个应用。
上线前需要检查模块自己的就绪结果，不能只观察进程是否还在运行。

升级源码或 Python 包后重启进程。当前没有运行中的模块热加载、单独卸载或重复启动流程。

## 两层同步选项

在共享项目虚拟环境中，uv 和 Alira 各自有一份锁文件。若出现每次启动都切换共享包版本，见[常见问题](faq.md#为什么每次运行都卸载并重新安装同一个包)。

```bash
uv run --no-sync alira sync
```

这里的 `--no-sync` 属于 uv，跳过外层项目环境同步，Alira 仍会执行 `sync`。
`uv run alira run --no-sync` 中的选项则属于 Alira，会跳过它的启动依赖准备。

实现依据：[CLI 分发](../../src/alira/cli/entrypoint.py)、[应用进程](../../src/alira/cli/application.py)、
[模块管理器](../../src/alira/kernel/module/module_manager.py)。
