# 命令与依赖管理

以下命令通过 `alira` 执行，也可加上 `uv run` 前缀；需要保留现有虚拟环境时使用 `uv run --no-sync alira ...`。
占位符应替换为实际名称、路径或 URL，不能直接作为 shell 参数复制执行。

## 源码、模块安装声明和模块依赖锁

模块目录存在只代表有源码。`add` 登记需要管理的模块及其前置模块，并生成模块依赖锁。
`sync` 按已有模块安装声明同步，不会自动启用所有源码。文件位置及命令的读写关系见[系统文件与读写流程](system-files.md)。

| 命令 | 作用 |
| --- | --- |
| `alira --help` / `alira <command> --help` | 显示命令和参数，不扫描模块、不读取部署记录 |
| `alira` | 显示帮助，首次交互执行时询问是否安装用户全局命令 |
| `alira init /absolute/path/module` | 创建独立 Git 仓库和源码骨架，不登记模块、不安装、不启动 |
| `alira list` | 列出已安装登记的模块及其记录版本，不扫描或导入源码 |
| `alira add <module> ...` | 登记已有模块及其前置模块，生成模块依赖锁并安装 Python 包 |
| `alira add <source> ...` | 原地登记本地目录，或发布 ZIP/GitHub 源码快照，登记模块并安装依赖 |
| `alira add --manifest <file>` | 添加源码安装清单中的模块源码，再统一解析和安装 |
| `alira add ... --no-sync` | 只发布源码、更新模块安装声明和模块依赖锁，不安装包 |
| `alira lock` | 输入变更时解析并写模块依赖锁，不安装包 |
| `alira lock --check` | 只读检查模块依赖锁是否最新，模块依赖锁缺失或过期时报错 |
| `alira sync` | 必要时重新生成模块依赖锁，按模块依赖锁安装并清理多余包 |
| `alira tree` | 必要时生成模块依赖锁，显示模块及模块依赖锁中的 Python 包依赖 |
| `alira remove <module> ...` | 删除模块安装声明并释放不再被保留模块需要的包，保留源码 |
| `alira remove <module> ... --no-sync` | 更新模块安装声明和模块依赖锁，包留待后续同步 |
| `alira remove <module> ... --purge` | 同时移除选定模块源码 |
| `alira uninstall <module> ...` | 与 `remove --purge` 相同 |
| `alira migrate` | 将全局依赖状态文件迁入当前 Alira 安装根对应的状态目录，不安装包 |

`install <source>` 是 `add` 的源码安装入口；源码安装清单可用 `install --manifest <file>`、`--package <file>` 或 `-r <file>`。
`add --manifest` 不能同时接收模块源码位置或命令行 `--ref`；源码安装清单中的 Git 修订须逐项填写。

## 运行和依赖锁定选项

| 命令 | 行为 |
| --- | --- |
| `alira run` | 只运行内核，启动前默认检查并按需同步模块安装声明要求的环境 |
| `alira run <module> ...` | 启动选定模块及其前置模块 |
| `alira run 'module_a --foo value' 'module_b --bar value'` | 按引号组分别向各模块的 `module_entry` 传递启动参数；模块名和参数需替换为实际模块契约 |
| `alira run ... --sync` | 显式执行启动前同步，保留无关 Python 包 |
| `alira run ... --no-sync` | 跳过模块依赖锁检查和包准备，仍读取模块位置、校验运行模块依赖图 |
| `alira run ... --locked` | 要求模块依赖锁最新，不允许重新生成模块依赖锁，允许补齐缺包 |
| `alira run ... --frozen` | 使用现有模块依赖锁并补齐环境，跳过依赖输入一致性检查 |
| `alira sync --locked` | 要求模块依赖锁存在且最新；不允许替换模块依赖锁 |
| `alira sync --frozen` | 直接按现有模块依赖锁同步，不检查模块依赖锁与当前依赖输入的一致性 |
| `alira tree --locked` | 要求模块依赖锁最新，随后读取依赖树 |
| `alira tree --frozen` | 直接读取已有模块依赖锁，不重新生成模块依赖锁 |

`--locked` 与 `--frozen` 互斥。`run --sync` 与 `run --no-sync` 互斥。
`run --no-sync --frozen` 跳过环境准备，但运行模块的位置仍从已有模块依赖锁读取。
管理命令不启动应用、不注册运行期信号处理器、不打印启动 Logo。

带参数的模块须整体放在一个引号组中，组内的第一个字段是模块名，普通值传为位置参数，
`--name value` 或 `--name=value` 传为关键词参数。参数名中的连字符转为下划线；有值选项保留字符串值，无值选项传 `True`。
参数值含空格时保留内层引号，例如 `'module_a describe --label "hello world"'` 对应位置参数 `"describe"` 和关键词参数 `label="hello world"`。
`--` 结束模块关键词参数解析，后续内容全部作为位置参数。
Alira 运行选项写在引号组外；组内同名选项仍传给模块。无参数的 `alira run module_a module_b` 继续可用。
同一模块只启动一次，只能在一个引号组中提供参数；带参数但未定义 `module_entry` 的模块会在模块启动前报错。

启动会检查模块的版本约束、内核版本要求、缺失依赖及循环依赖。前置模块就绪后，依赖方才能启动。
每个模块 `startup()` 成功后执行可选的 `module_entry`，完成后再启动其依赖方。
所有启动任务结束并打印依赖计划后，统一打印模块启动主函数返回的字符串；返回 `None` 时无额外输出。
模块作者的函数契约见[模块启动主函数与参数](../modules/declaration-lifecycle.md#模块启动主函数与参数)。
模块 `startup()` 或 `module_entry()` 异常会立即打印日志，失败模块标为红色 `name[x]`，被跳过的模块标为灰色；
汇合分支显示为 `(A -> B, C) -> D`。共享非叶子子图单独展开一次，其他位置引用名称，避免打印全部依赖路径。

## Python 包的保留范围

Python 包安装到执行 Alira 的解释器，而不是单独的模块环境。
`add` 和启动前同步保留无关包；显式 `sync` 会清理不属于模块依赖锁、内核依赖或已安装 dev 直接及传递依赖的包。
因此，在空模块安装声明上执行 `sync` 可能清除大量原先单独安装的模块包。

dev 组来自内置模块根向上最近的 `pyproject.toml`，支持引用组、extras 和适用的环境标记；不会分别读取外部模块仓库的 dev 组。
`sync`、`remove` 和 `uninstall` 均保留这些已安装的开发依赖；这项保护不会安装缺失的开发依赖，也不统一项目依赖锁与模块依赖锁的版本。
补齐项目环境使用 `uv sync --locked --inexact`；版本反复切换的处理见[常见问题](troubleshooting.md#为什么每次运行都卸载并重新安装同一个包)。

Python 依赖来自 [`module.yaml` 的 requirements 列表](../modules/declaration-lifecycle.md#两种依赖)。每项写一条包依赖，索引地址等解析选项由 uv 环境配置提供。

`remove` 按移除前后的模块依赖锁释放不再被引用的受管 Python 包，并保留内核包和 dev 直接及传递依赖；手动安装的包不因此获得永久保留标记。
如果保留模块仍声明依赖待移除模块，移除会被拒绝。移除模块安装声明但保留源码后，再次 `sync` 不会重新启用它。

## 源码来源

支持本地 ZIP、本地目录和 GitHub 仓库 URL；GitHub 来源可通过 `--ref` 指定分支、标签或提交。
不接受任意站点的下载 URL。源码根目录须包含 `module.yaml`、`main.py` 和 `src/`，压缩包拒绝路径穿越、符号链接和特殊文件。
已安装目标有不同内容时不会覆盖用户文件。

本地目录使用绝对路径原地登记，保留独立仓库与 Git 历史；仓库目录名可以不同于 `BaseModule.name`。
ZIP 和 GitHub 快照发布到当前状态目录的 `sources/<name>/`，不会写入 Alira 安装目录。
同名模块不能指向不同目录；需要更换位置时先 `remove` 再 `add`。已登记的本地仓库丢失时同步报错，不创建替代副本。
内置及外部模块统一以 `alira.modules.<name>` 导入，模块内部可使用相对导入；运行前由内核挂接登记路径。
两个独立仓库之间的依赖声明和公共类型导入示例见[独立仓库间导入 shared](../modules/conventions.md#独立仓库间导入-shared)。

源码安装清单使用非空 `modules` 列表，各项只允许 `source` 和可选的 `ref`：

```yaml
modules:
  - source: ./packages/module.zip
```

本地路径相对于源码安装清单所在目录。源码逐个准备和发布，全部到位后统一解析依赖。
后续解析或安装失败时，模块安装声明和模块依赖锁会恢复，已发布源码会保留；相同内容可通过重跑命令复用。

## 删除源码与恢复

`remove --purge` 和 `uninstall` 优先将源码送入系统回收站。
待删除目录包含未选中的已知模块源码时，命令在修改前报错。
回收站失败时，会询问是否永久删除剩余源码；仅输入完整的 `y` 或 `Y` 确认。
`n`、`N`、其他输入或无法读取 stdin 均取消，恢复本次源码和状态，不卸载依赖包。
源码删除或后续包操作失败时会尝试恢复源码、模块安装声明和模块依赖锁；已经发生的包变动需要后续 `sync` 修复。

崩溃后残留的依赖恢复记录 `journal.json` 的处理、`--repair` 参数及退出码见[状态恢复](troubleshooting.md#中断后的恢复)。
`add`、`install`、`remove`、`uninstall`、`sync` 支持 `--repair`；`lock --repair` 与 `lock --check` 互斥。

`migrate` 的输入是 `~/.alira/modules.json` 与 `~/.alira/pylock.toml`，要求对应模块已有 `module.yaml` 模块元数据清单，版本和依赖与原记录一致。依赖指纹按每行一项、末尾换行的普通依赖文件核对，无法匹配时须通过 `add` 重新求解。
它保留原文件及 `.v1.bak` 备份，不覆盖已经存在的模块安装声明或模块依赖锁；失败或输入已变化时，不能复用该解析结果。

实现依据：[参数定义](../../src/alira/cli/parser.py)、[命令实现](../../src/alira/cli/commands)、
[模块管理器](../../src/alira/kernel/module/module_manager.py)、[源码处理](../../src/alira/kernel/module/sources/archive.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块安装声明 | `modules.json`；记录当前 Alira 部署要管理的模块、版本及源码位置，不表示模块已经启动。 |
| 模块启动主函数 | `main.py` 中的 `module_entry`；在本模块 `startup()` 成功后接收实例与启动参数，并可返回待输出文本。 |
| 模块依赖锁 | `modules.lock.json`；由 Alira 管理，记录已登记模块的源码信息、Python 依赖版本和包归属。 |
| 源码安装清单 | 传给 `add --manifest` 等命令的 YAML 文件，如 `package.yml`；列出模块源码位置及可选 Git 修订。 |
