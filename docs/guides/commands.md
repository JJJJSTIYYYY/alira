# 命令与依赖管理

以下命令通过 `alira` 执行，也可加上 `uv run` 前缀；需要保留现有虚拟环境时使用 `uv run --no-sync alira ...`。
占位符应替换为实际名称、路径或 URL，不能直接作为 shell 参数复制执行。

## 源码、声明和锁

模块目录存在只代表有源码。`add` 声明要管理的模块及其前置模块，并生成模块依赖锁。
`sync` 按已有声明同步，不会自动启用所有源码。状态存放位置见[配置与状态](configuration.md#状态目录)。

| 命令 | 作用 |
| --- | --- |
| `alira --help` / `alira <command> --help` | 显示命令和参数，不扫描模块、不读取部署记录 |
| `alira` | 显示帮助，首次交互执行时询问是否安装用户全局命令 |
| `alira init /absolute/path/module` | 创建独立 Git 仓库和源码骨架，不声明、不安装、不启动 |
| `alira list` | 列出已安装登记的模块及其记录版本，不扫描或导入源码 |
| `alira add <module> ...` | 声明已有模块及前置模块，解析锁并安装包 |
| `alira add <source> ...` | 原地登记本地目录，或发布 ZIP/GitHub 快照，声明并安装依赖 |
| `alira add --manifest <file>` | 添加清单中的源码，再统一解析和安装 |
| `alira add ... --no-sync` | 只发布源码、更新声明和锁，不安装包 |
| `alira lock` | 输入变更时解析并写锁，不安装包 |
| `alira lock --check` | 只读检查锁是否最新，缺失或过期时报错 |
| `alira sync` | 必要时重锁，按锁安装并清理多余包 |
| `alira tree` | 必要时生成锁，显示模块及其锁定包依赖 |
| `alira remove <module> ...` | 删除声明并释放不再被保留模块需要的包，保留源码 |
| `alira remove <module> ... --no-sync` | 更新声明和锁，包留待后续同步 |
| `alira remove <module> ... --purge` | 同时移除选定模块源码 |
| `alira uninstall <module> ...` | 与 `remove --purge` 相同 |
| `alira migrate` | 将全局依赖状态文件迁入当前 Alira 安装根对应的状态目录，不安装包 |

`install <source>` 是 `add` 的源码安装入口；清单可用 `install --manifest <file>`、`--package <file>` 或 `-r <file>`。
`add --manifest` 不能同时接收位置来源或命令行 `--ref`；清单中的 Git 修订须逐项填写。

## 运行和锁定选项

| 命令 | 行为 |
| --- | --- |
| `alira run` | 只运行内核，启动前默认检查并按需同步声明环境 |
| `alira run <module> ...` | 启动选定模块及其前置模块 |
| `alira run ... --sync` | 显式执行启动前同步，保留无关 Python 包 |
| `alira run ... --no-sync` | 跳过锁检查和包准备，仍读取模块位置、校验运行模块图 |
| `alira run ... --locked` | 要求锁最新，不允许重锁，允许补齐缺包 |
| `alira run ... --frozen` | 使用现有锁并补齐环境，跳过输入新鲜度检查 |
| `alira sync --locked` | 要求锁存在且最新；不允许替换模块锁 |
| `alira sync --frozen` | 直接按现有模块锁同步，不检查声明新鲜度 |
| `alira tree --locked` | 要求锁最新，随后读取依赖树 |
| `alira tree --frozen` | 直接读取已有锁，不重锁 |

`--locked` 与 `--frozen` 互斥。`run --sync` 与 `run --no-sync` 互斥。
`run --no-sync --frozen` 跳过环境准备，但运行模块的位置仍从已有模块锁读取。
管理命令不启动应用、不注册运行期信号处理器、不打印启动 Logo。

启动会检查模块的版本约束、内核版本要求、缺失依赖及循环依赖。前置模块就绪后，依赖方才能启动。
模块 `startup()` 异常会立即打印日志，失败模块标为红色 `name[x]`，被跳过的模块标为灰色；
汇合分支显示为 `(A -> B, C) -> D`。共享非叶子子图单独展开一次，其他位置引用名称，避免打印全部依赖路径。

## Python 包的保留范围

Python 包安装到执行 Alira 的解释器，而不是单独的模块环境。
`add` 和启动前同步保留无关包；显式 `sync` 会清理不属于模块锁、内核依赖或已安装 dev 依赖闭包的包。
因此，在空模块声明上执行 `sync` 可能清除大量原先单独安装的模块包。

dev 组来自内置模块根向上最近的 `pyproject.toml`，支持引用组、extras 和适用的环境标记；不会分别读取外部模块仓库的 dev 组。
`sync`、`remove` 和 `uninstall` 均保留这些已安装的开发依赖；这项保护不会安装缺失的开发依赖，也不统一项目锁与模块锁的版本。
补齐项目环境使用 `uv sync --locked --inexact`；版本反复切换的处理见[常见问题](faq.md#为什么每次运行都卸载并重新安装同一个包)。

Python 依赖来自 [`module.yaml` 的 requirements 列表](../modules/declaration-lifecycle.md#两种依赖)。每项写一条包依赖，索引地址等解析选项由 uv 环境配置提供。

`remove` 按移除前后的模块锁释放不再被引用的受管包，并保留内核包和 dev 依赖闭包；手动安装的包不因此获得永久保留标记。
如果保留模块仍声明依赖待移除模块，移除会被拒绝。移除声明但保留源码后，再次 `sync` 不会重新启用它。

## 源码来源

支持本地 ZIP、本地目录和 GitHub 仓库 URL；GitHub 来源可通过 `--ref` 指定分支、标签或提交。
不接受任意站点的下载 URL。源码根目录须包含 `module.yaml`、`main.py` 和 `src/`，压缩包拒绝路径穿越、符号链接和特殊文件。
已安装目标有不同内容时不会覆盖用户文件。

本地目录使用绝对路径原地登记，保留独立仓库与 Git 历史；仓库目录名可以不同于 `BaseModule.name`。
ZIP 和 GitHub 快照发布到当前状态目录的 `sources/<name>/`，不会写入 Alira 安装目录。
同名模块不能指向不同目录；需要更换位置时先 `remove` 再 `add`。已登记的本地仓库丢失时同步报错，不创建替代副本。
内置及外部模块统一以 `alira.modules.<name>` 导入，模块内部可使用相对导入；运行前由内核挂接登记路径。

清单使用非空 `modules` 列表，各项只允许 `source` 和可选的 `ref`：

```yaml
modules:
  - source: ./packages/module.zip
```

本地路径相对于清单所在目录。源码逐个准备和发布，全部到位后统一解析依赖。
后续解析或安装失败时，声明和锁会恢复，已发布源码会保留；相同内容可通过重跑命令复用。

## 删除源码与恢复

`remove --purge` 和 `uninstall` 优先将源码送入系统回收站。
待删除目录内包含未选中的模块时，命令在修改前报错；整批删除嵌套模块时，只备份和删除最外层目录一次。
回收站失败时，会询问是否永久删除剩余源码；仅输入完整的 `y` 或 `Y` 确认。
`n`、`N`、其他输入或无法读取 stdin 均取消，恢复本次源码和状态，不卸载依赖包。
源码删除或后续包操作失败时会尝试恢复源码、声明和锁；已经发生的包变动需要后续 `sync` 修复。

崩溃残留 journal 的处理、`--repair` 参数及退出码见[状态恢复](configuration.md#中断后的恢复)。
`add`、`install`、`remove`、`uninstall`、`sync` 支持 `--repair`；`lock --repair` 与 `lock --check` 互斥。

`migrate` 的输入是 `~/.alira/modules.json` 与 `~/.alira/pylock.toml`，要求对应模块已有清单，版本和依赖与原记录一致。依赖指纹按每行一项、末尾换行的普通依赖文件核对，无法匹配时须通过 `add` 重新求解。
它保留原文件及 `.v1.bak` 备份，不覆盖已经存在的项目声明或锁；失败或输入已变化时，不能复用该解析结果。

实现依据：[参数定义](../../src/alira/cli/parser.py)、[命令实现](../../src/alira/cli/commands)、
[模块管理器](../../src/alira/kernel/module/module_manager.py)、[源码处理](../../src/alira/kernel/module/sources/archive.py)。
