# 命令与依赖管理

以下命令通过 `alira` 执行，也可加上 `uv run` 前缀；需要保留现有虚拟环境时使用 `uv run --no-sync alira ...`。
占位符应替换为实际名称、路径或 URL，不能直接作为 shell 参数复制执行。
命令对应接口、执行顺序和设计点见[命令封装与公共 Python 接口](#命令封装与公共-python-接口)。

## 源码、模块安装声明和模块依赖锁

模块目录存在只代表有源码。`add` 登记需要管理的模块及其前置模块，并生成模块依赖锁。
`sync` 按已有模块安装声明同步，不会自动启用所有源码。文件位置及命令的读写关系见[系统文件与读写流程](system-files.md)。

| 命令 | 作用 |
| --- | --- |
| `alira --help` / `alira <command> --help` | 显示命令和参数，不扫描模块、不读取部署记录 |
| `alira` | 显示帮助，首次交互执行时询问是否安装用户全局命令 |
| `alira init [path]` | 在指定路径创建独立 Git 仓库和源码骨架；相对路径基于当前工作目录，不登记模块、不安装、不启动 |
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
| `alira remove <alias> ...` | 删除别名对应模块的安装声明，行为与使用规范模块名相同 |
| `alira remove <module> ... --no-sync` | 更新模块安装声明和模块依赖锁，包留待后续同步 |
| `alira remove <module> ... --purge` | 同时移除选定模块源码 |
| `alira uninstall <module> ...` | 与 `remove --purge` 相同 |
| `alira uninstall <alias> ...` | 与 `remove --purge` 相同，可使用别名选择模块 |
| `alira migrate` | 将全局依赖状态文件迁入当前 Alira 安装根对应的状态目录，不安装包 |

`install <source>` 是 `add` 的源码安装入口；源码安装清单可用 `install --manifest <file>`、`--package <file>` 或 `-r <file>`。
`add --manifest` 不能同时接收模块源码位置或命令行 `--ref`；源码安装清单中的 Git 修订须逐项填写。

## 运行和依赖锁定选项

| 命令 | 行为 |
| --- | --- |
| `alira run` | 由 application 启动内核，检查并按需同步模块安装声明要求的环境，不加载业务模块 |
| `alira run <module> ...` | 启动选定模块及其前置模块 |
| `alira run <alias> ...` | 通过 `module.yaml` 中 `alias` 声明的别名启动对应模块，与使用规范模块名等价 |
| `alira run 'hotreload demo'` | 请求当前部署的主进程启动或重载 demo，首次运行可启动[热重载服务](#从另一个终端热重载) |
| `alira run ... --protect-running` | 开启已启动模块保护；默认关闭，对已有进程增量启动使用 Python 接口 |
| `alira run 'module_a --foo value' 'module_b --bar value'` | 按引号组分别向各模块的 `startup` 传递启动参数；模块名和参数需替换为实际模块契约 |
| `alira run ... --sync` | 显式执行业务模块启动前同步，保留无关 Python 包 |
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
同一模块只启动一次，只能在一个引号组中提供参数；参数不符合 startup 签名时，按模块启动失败处理并清理部分资源。
别名与模块名共用同一命名空间：别名不能等于本模块名、其他模块名或任何其他别名，同一模块的别名列表也不能重复。
例如 `hotreload` 声明 `alias: [reload]` 后，`alira run reload` 与 `alira run hotreload` 等价，
带参数的引号组也可以用别名或规范名称开头；`required_modules` 仍只声明规范模块名。
`alira remove` 和 `alira uninstall` 只在当前已声明的模块中解析别名到规范模块名。
`alira add` 和 `alira install` 不解析别名：它们按规范模块名或路径、ZIP、GitHub URL 等来源处理，不会扫描模块声明来猜别名。
`list`、`lock`、`sync`、`tree` 和 `migrate` 不接收模块名。

启动会检查模块的版本约束、内核版本要求、缺失依赖及循环依赖。前置模块就绪后，依赖方才能启动。
每个模块的异步 `startup` 直接接收启动参数，完成后再启动其依赖方。
所有启动任务结束并打印依赖计划后，统一打印模块启动钩子返回的字符串；返回 `None` 时无额外输出。
模块作者的函数契约见[模块启动钩子与参数](../modules/declaration-lifecycle.md#模块启动钩子与参数)。
模块 `startup()` 异常会立即打印日志，失败模块标为红色 `name[x]`，被跳过的模块标为灰色；
汇合分支显示为 `(A -> B, C) -> D`。共享非叶子子图单独展开一次，其他位置引用名称，避免打印全部依赖路径。

### 从另一个终端热重载

在空目录准备一个示例模块，启动当前部署的热重载主进程并保持终端打开。

```bash
alira init ./demo
alira add hotreload ./demo
alira run hotreload
```

在同一台机器上，用同一用户、同一份 Alira 安装打开第二个终端。

```bash
alira run 'hotreload demo'           # 首次启动 demo
# 修改 demo 的源码或 module.yaml 后再执行
alira run 'reload demo'              # 重载 demo 及受影响的后置模块
alira run 'hotreload demo --unload'  # 显式停用 demo，保留部署记录
alira run 'reload --status'          # 查询运行、待恢复和停用状态
alira run 'reload demo'              # 重新启用 demo 并恢复符合条件的后置模块
```

**控制请求必须放在同一个引号组中。** `alira run hotreload demo` 会在新进程中选择两个模块一起启动。单独选择 `hotreload` 或 `reload` 时，CLI 先在本机查找当前部署的主进程。找到后转发请求，打印 JSON 结果并退出。客户端跳过本地环境同步，主进程负责准备依赖和启动。此时省略目标可查询状态。

没有主进程时，`alira run hotreload` 启动服务，`alira run 'hotreload demo'` 还会在服务启动后异步处理首批目标，进程继续运行。`--status` 和 `--unload` 要求已有服务。请求失败或结果中的 `failed` 非空时，客户端以非零状态退出。等待超时或连接中断时操作可能已执行，先查询状态再决定是否重试。端口配置见[系统文件](system-files.md)，结果字段见 [hotreload 使用说明](../../src/alira/modules/hotreload/README.md)。

## 命令封装与公共 Python 接口

CLI 通过 `src/alira/cli/commands/` 中的命令适配器调用公共 Python 接口；适配器负责参数解析、打印和终端确认，直接使用全局单例，不接收管理器实例参数。CLI 主入口只构造参数解析器并分发命令。本文中的 `manager` 指 `alira.kernel.module_manager`。
公共 Python 接口可以在同一 Alira 进程的模块运行期间修改部署文件，并通过 `manager.run(..., protect_running=True)` 增量启动模块。要在当前进程中重载模块，可使用 [hotreload](../../src/alira/modules/hotreload/README.md) 或内核的[定向卸载与重新发现](../modules/declaration-lifecycle.md#定向卸载与重新发现)接口。涉及原生扩展、仍被共享的包或外部保留的旧对象时，重启进程才能可靠采用新代码。

### 状态和职责分离

| 状态 | 读取方式 | 含义 |
| --- | --- | --- |
| 源码存在 | 模块目录和 `module.yaml` | 有来源文件，不证明已登记、依赖已安装或服务已启动 |
| 已登记部署 | `manager.list()`、`manager.deployments` | 安装声明中的模块；`--no-sync` 也会登记，不证明实际包环境就绪 |
| 已注册实例 | `manager.modules` | 已发现并构造的模块实例，或调用方手工注册的实例 |
| 已启动模块 | `manager.loaded` | startup 完成，且尚未关闭 |
| 已启动内核 | `auto_init.running` | 本次注册的内核服务全部完成启动，且尚未进入统一停止流程 |

`add/install` 准备源码、安装声明、模块依赖锁和 Python 包；`discover` 才导入入口并构造实例；`run` 才编排发现并执行接收参数的 startup 钩子。三个阶段不互相替代。
运行发现和通信归属所用的元数据以及 Python 导入对象保留进程内快照，修改磁盘文件不会刷新旧对象；保护启动允许继续发现新增模块，并保留已有实例。安装管理独立读取磁盘上的最新模块声明，不清除或覆盖运行期快照，也不替换已加载代码。

### 接口与参数对照

除 `list()` 外，表中的管理方法均需 `await`。返回 `None` 的部署操作不代表模块已经启动。

| CLI | 公共 Python 接口及默认参数 | 返回值 |
| --- | --- | --- |
| `init` | `manager.init(path)` | 新源码目录的 `Path` |
| `list` | `manager.list()` | 按名称排序的名称到记录版本字典 |
| `add` | `manager.add(*sources, ref=None, manifest=None, no_sync=False, background=False, repair=False)` | `None` |
| `install` | `manager.install(source=None, manifest=None, ref=None, no_sync=False, background=False, repair=False)` | `None` |
| `lock` | `manager.lock(check=False, repair=False)` | `None` |
| `sync` | `manager.sync(locked=False, frozen=False, repair=False, background=False, prune=True)` | `None` |
| `tree` | `manager.tree(locked=False, frozen=False)` | 依赖树文本，CLI 负责打印 |
| `remove` | `manager.remove(*names, purge=False, no_sync=False, background=False, repair=False, confirm_delete=None)` | `None` |
| `uninstall` | `manager.uninstall(*names, background=False, repair=False, confirm_delete=None)` | `None` |
| `migrate` | `manager.migrate()` | `None` |
| `run` | `manager.run(*names, protect_running=False, no_sync=False, locked=False, frozen=False, force_sync=False, module_args=None, module_kwargs=None, preflight=None)` | `None`，启动完成即返回。启动应用的 CLI 随后等待退出并负责统一关闭 |

`install` 的 `--manifest`、`--package`、`-r` 对应同一 `manifest` 参数。`run --sync` 对应 `manager.run(force_sync=True)`；启动位置参数和关键词参数分别使用 `module_args`、`module_kwargs`。
`background=True` 是捕获依赖子进程输出后等待其完成，不是立即返回的后台任务；`prune` 控制是否精确清理无关包。这两项供 Python 集成使用，没有同名 CLI 开关。
`confirm_delete` 是回收站失败后的同步授权回调，CLI 传入终端确认函数；公共删除接口不读取 stdin。

模块管理器用异步操作锁串行化同实例的管理操作，部署写入另用进程文件锁串行化，默认等待上限 30 秒。
`lock`、`sync`、`add/install`、`remove/uninstall` 和 `migrate` 均可在已有模块运行时调用，不刷新注册实例，不调用模块启动或停止钩子。只需更新安装声明与模块依赖锁时，使用 `add/install/remove(..., no_sync=True)` 或 `lock()`；`no_sync` 仍保留源码准备和显式 purge 的行为。`sync()` 始终执行包环境同步，没有只更新部署文件的模式。
默认安装、同步和卸载仍会修改当前解释器的磁盘包环境，显式 purge 仍会删除源码；保留运行实例不代表这些磁盘变更对其后续动态导入没有影响。`tree(frozen=True)` 直接读原模块依赖锁，不经锁定准备。
部署命令不会向已有进程发送控制请求，也不会按运行实例固定 Python 包版本。需要切换运行代码时，使用[热重载请求](#从另一个终端热重载)或重启应用。

### 运行期间准备，重启后使用

在同一 Alira 进程内调用默认的 `add/install/remove/uninstall/sync`，可以在退出前完成源码、安装声明、模块依赖锁和 Python 包环境的变更；这些操作不会因模块已经启动而被拒绝。要完成包环境准备，使用默认的 `no_sync=False`，不要传 `no_sync=True`。

管理操作成功后，正常退出并重新执行 `alira run ...`。新进程按新的部署记录发现和启动模块；输入与包环境均符合模块依赖锁时，默认启动预检无需再次解析或安装包，也无需手工再执行 `add` 或 `sync`。如果使用外层 `uv run` 启动，使用 `uv run --no-sync alira run ...`，避免外层按项目 `uv.lock` 再次同步包环境。

安装管理读取最新 `module.yaml`，包括其版本、前置模块约束和 Python 依赖要求；修改版本后，须显式调用 `add/install` 更新安装声明，普通 `sync/lock` 仍会拒绝源码版本与安装声明不一致。指定 frozen 的操作仍按已有模块依赖锁执行。运行实例和运行期元数据缓存保持原状。已导入的 Python 对象不会自动替换，但后续导入尚未加载的子模块、读取包资源或启动子进程可能使用变更后的磁盘内容。

### `init`：只创建源码仓库

对应 `await manager.init(path)`。

1. 校验目录名合法且目标不存在；相对路径按当前工作目录转为绝对路径。
2. 在临时目录生成 `module.yaml`、`main.py`、包标记、README 和 `src/shared` 骨架，初始版本为 `0.1.0`。
3. 执行 Git 初始化后通过目录重命名发布；CLI 打印返回路径。

刻意设计点：不登记部署、不读依赖记录、不导入业务入口、不安装包、不启动模块，也不要求先关闭已运行模块。已有目标不覆盖；生成或 Git 初始化失败不发布半成品仓库。

### `list`：只读安装声明

对应同步接口 `manager.list()`，CLI 增加表头后打印。

1. 读取并校验当前部署的 `modules.json`；不存在时视为空部署。
2. 按模块名称排序，返回记录版本。

刻意设计点：不扫描源码，不读模块依赖锁，不验证实际包环境，不调用健康检查。因此包含 `add --no-sync` 登记的模块，不能代替 `loaded` 判断服务是否启动。损坏记录直接报错，不用空结果掩盖错误。

### `add`：合并来源和部署，再安装包

对应 `await manager.add(...)`。`manifest` 与位置来源、命令行 `ref` 互斥；清单中的修订逐项填写。

1. 读取输入，校验来源和清单参数组合。
2. 开启部署事务。模块名用于查找已有来源；本地目录按当前工作目录解析路径后原地登记；ZIP/GitHub 来源先暂存校验，再发布到状态目录。`ref` 只用于 GitHub 来源。
3. 合并原部署全部模块、本次请求及其前置依赖，检查缺失模块、版本约束、内核约束和依赖环。同名模块不能直接改指向另一目录。
4. 联合解析 Python 依赖，固定内核包版本，生成并写入安装声明和模块依赖锁。旧锁中的其他版本仅是解析偏好。
5. 默认安装新锁中的包并保留无关包；`no_sync=True` 仍完成源码发布、解析和部署文件写入，只跳过包安装。

刻意设计点：不导入入口、不构造实例、不启动模块；再次 `add` 不会触发运行实例或代码替换。版本冲突直接报错，不暗中更换请求目标或升级运行模块。
失败或取消会恢复本次事务的两个部署文件；已发布源码保留供重试，已发生的包变更不作完整回滚。`repair=True` 用于恢复残留事务，不用于忽略依赖冲突。

### `install`：源码安装的统一入口

对应 `await manager.install(source=..., ...)` 或 `await manager.install(manifest=..., ...)`。

1. 公共 API 校验恰好提供 `source`、`manifest` 之一；使用清单时不得同时传命令行 `ref`。
2. 单个来源委托 `add(source, ...)`，清单经 `install_package(path, ...)` 委托 `add(manifest=path, ...)`。
3. 其他执行步骤、包安装和失败恢复与 `add` 相同。

刻意设计点：只保留一条部署实现；CLI 不重复判断来源组合，也不实现自己的安装算法。公共参数错误抛 `ValueError`，CLI 将其转换为用法错误。`install_package` 保留既有 Python 清单安装入口，没有额外解析或安装过程。

### `lock`：检查或生成模块依赖锁

对应 `await manager.lock(check=False, repair=False)`。

1. 在管理操作锁内读取安装声明并校验其完整前置依赖闭包。
2. `check=True` 只检查现有模块依赖锁新鲜度，缺失或过期直接报错，不解析、不写入。
3. 默认模式进入部署事务：输入未变则复用原锁，否则联合解析并更新声明与模块依赖锁。`repair=True` 允许先恢复中断事务。

刻意设计点：不安装包、不导入入口、不启动模块。新鲜度检查不证明普通模块包已经安装。声明损坏或前置模块未登记时不能凭空推断部署意图；CLI 的 `--check` 与 `--repair` 互斥。

### `sync`：按声明或原锁准备环境

对应 `await manager.sync(...)`。

1. 在部署事务中处理残留恢复记录并读取模块依赖锁。
2. 默认按声明恢复可恢复的缺失来源、校验完整模块依赖图；原锁无效或过期时重新解析。安装声明本身损坏仍报错。
3. `locked=True` 要求原锁最新，先核对仍存在的来源及缺失来源记录，再按原锁恢复缺失来源，不重新解析。`frozen=True` 则直接使用已有有效锁，跳过与当前声明的新鲜度比较。
4. 安装原锁或新锁中的确定包版本。默认 `prune=True` 清理多余包，保留内核及已安装项目 dev 依赖；`prune=False` 保留其他无关包。

刻意设计点：不同于 `add`，显式 `sync` 默认精确清理；启动准备调用它时传 `prune=False`。ZIP/GitHub 发布来源可按记录和摘要恢复，本地目录或内置来源丢失时不创建替代副本。
不重新启用未登记的磁盘源码，不导入或启动业务模块。包操作失败可能部分生效，部署文件恢复不等于 Python 环境回滚；重复同步用于收敛包状态。CLI 的 `--locked` 与 `--frozen` 互斥。

### `tree`：准备一次，再读取依赖树

对应 `await manager.tree(locked=False, frozen=False)`，返回文本而不打印。

1. 默认调用一次 `lock()`；`locked=True` 调用一次 `lock(check=True)`；`frozen=True` 跳过锁定准备。
2. 读取结果锁，按名称显示模块版本、声明的模块依赖和所属传递 Python 包版本；CLI 直接打印。

刻意设计点：普通 `tree` 可能写锁，`locked/frozen` 不生成新锁。锁定准备已经校验输入，渲染阶段不再重复遍历元数据和检查新鲜度。
不安装包，不加载模块；输出是锁记录，不是健康检查或实际包环境验证。两个 API 参数同时为 True 会抛 `ValueError`。

### `remove`：删除部署声明，默认保留源码

对应 `await manager.remove(*names, ...)`。

1. 开启部署事务；所选名称必须在安装声明中。
2. 确认保留的已登记模块不依赖待移除模块；`purge=True` 还检查待删目录没有包含未选中的已知来源。
3. 读取保留模块元数据和旧锁。若 purge，则先备份并删除所选源码；回收站失败时通过 `confirm_delete(directory)` 决定是否永久删除。
4. 解析保留模块的部署并写入新的声明和模块依赖锁。源码删除在解析前，保证包含被删嵌套来源的保留目录摘要按删除后的内容计算。
5. 默认安装新锁所需包，再释放“旧锁拥有、新锁不再拥有”的包；保留内核和已安装 dev 依赖。`no_sync=True` 跳过包操作，仍更新部署文件及处理 purge。

刻意设计点：不自动关闭任何模块，也不自动扩大删除范围；删除运行模块的部署声明后，其已注册实例和启动状态仍然保留，应用退出时仍由原生命周期关闭。默认不删除源码，后续 `sync` 也不重新登记它。
不做全环境精确清理，不把无关手动安装包纳入永久保护。删除和后续解析、包操作失败时恢复本次源码及部署文件，包变更可能需再次同步修复；恢复也失败时异常组保留两类错误。
公共 API 无回调或回调返回 False 时取消永久删除，不读取 stdin；CLI 回调只接受 y/Y。模块元数据、Python 导入对象和既有运行注册不因部署删除而刷新。

### `uninstall`：复用带源码删除的 remove

对应 `await manager.uninstall(*names, background=False, repair=False, confirm_delete=None)`，直接调用 `remove(..., purge=True)`。
执行流程、确认和失败恢复都与 `remove --purge` 相同，没有独立卸载算法，也不清除 Python 导入缓存。当前 CLI 和该接口不提供 `no_sync` 选项；需要只删声明和源码而不动包时，可调用 `remove(..., purge=True, no_sync=True)`。

### `migrate`：转换旧依赖状态文件

对应 `await manager.migrate()`。

1. 要求当前部署没有安装声明和模块依赖锁，读取旧全局 JSON 与 pylock，核对摘要关系。
2. 在部署事务中再次检查目标为空；按现有元数据校验旧版本、依赖指纹和包归属。
3. 直接转换旧锁中的版本与归档，不重新求解或安装包。写入新声明与新 JSON 锁，保留旧文件及内容一致的 `.v1.bak` 备份。

刻意设计点：迁移的是依赖状态，不是业务数据库或运行实例。目标已存在或旧输入不匹配时拒绝；失败恢复新状态并移除本次创建的备份，原文件和原有备份保留。

### `run`：预检、发现和启动

`run` 命令适配器解析模块引号组，把模块名称、启动参数和运行选项交给 `run_application`。[热重载客户端](#从另一个终端热重载)转发请求后直接返回。需要启动应用时，application 打印 Logo 和部署目录、安装 SIGTERM 处理器，登记并启动内核服务，再调用全局 `module_manager.run()`，模块启动完成后等待退出。

`manager.run()` 按以下顺序执行：

1. 使用同步接口 `manager.resolve_names(*names, frozen=False)` 将所选名称和启动参数中的别名键映射到规范名称。优先使用已注册名称和别名，再查部署来源，`frozen=True` 时查模块依赖锁中的来源。未知名称保留原拼写，交给后续检查报错。
2. 以规范名称调用 `prepare_run(*names, no_sync=..., locked=..., frozen=..., force_sync=...)`。默认按需同步部署环境；显式 sync 强制准备，使用 `background=True, prune=False, repair=True`。no_sync 跳过这整个依赖准备阶段。
3. 有模块选择时调用 `discover(names=names, frozen=..., incremental=protect_running, preflight=preflight)`，检查未知或不可用模块。默认复用首次发现结果，保护启动允许发现新增模块及其前置模块。可选的 `preflight` 接收 `manager.select` 的结果，导入前核对声明和来源目录，再重新导入本批未注册模块。详见[组合内核接口](../modules/declaration-lifecycle.md#组合内核接口)。
4. 选择非空时进入内部模块启动阶段，验证模块依赖图和启动参数。依赖准备已经完成，因此不重复执行 Python 包环境验证。
5. 按依赖图执行模块 startup，前置完成后才启动依赖方，独立分支可并行；模块加载完成后返回 `None`。

刻意设计点：`manager.run()` 只管理模块相关流程，不检查、登记、启动或关闭内核服务。CLI 的 application 先启动内核，然后调用这条模块路径；模块依赖预检和发现仍在任何业务模块的 startup 之前完成，部署文件锁在依赖准备结束时释放。启动参数字典按纯模块名索引；Python 调用方无需构造 shell 参数，直接调用同一 `run` 接口。
没有模块名时，`manager.run()` 只准备部署环境，不发现或加载业务模块，也不改变内核生命周期；CLI 的 application 仍负责启动内核并等待退出。启动全部目标时应明确把名称传给 `manager.run(*names)`。

`protect_running=False` 为默认值，仍只允许一次模块启动调用；`True` 允许后续增量加载，跳过已成功启动模块的 startup，传给这些已启动模块的新参数不会执行。新模块复用同一套依赖调度、启动参数、失败隔离和清理流程；失败模块可以再次尝试。整个应用 stop 后不允许再次加载。不提供逐模块加载结果字典或 already_loaded 状态。

运行时 `manager.run()` 由持有内核生命周期的 application 调用，加载结束即返回；它不等待进程退出、不安装信号处理器，也不关闭或重启任何已有模块。独立 Python 应用自行负责登记、启动并关闭内核生命周期：

```python
import asyncio

from alira.kernel import auto_init, module_manager
from alira.kernel.initialize import initialize


async def main():
    initialize()
    await auto_init.start()
    try:
        await module_manager.run("new_module", protect_running=True)
    finally:
        await auto_init.stop()


asyncio.run(main())
```

已有 application 的运行期代码直接调用 `manager.run()`，继续使用 application 所持有的内核生命周期。模块依赖预检、发现或增量启动失败不会通过该接口关闭内核；本次尚在启动的模块按原规则清理，已经成功启动的模块保留到 application 最终统一停止。上例在 `finally` 中调用 `auto_init.stop()` 时才会关闭模块和内核服务。

该接口不会自动 add 未登记模块，调用前仍需按管理流程准备安装声明。依赖解析和既有版本检查保持不变，仍可能拒绝不兼容的请求；保护参数只控制重复启动，不保证被保留实例符合最新部署的版本要求。已有实例及其元数据快照不会被新声明替换。模块启动统一使用 `manager.run()`；`manager.start()` 是内核服务生命周期钩子，只建立依赖版本快照，不启动业务模块。
startup 的普通异常即时记录，跳过依赖方，独立分支继续；因此 CLI 继续运行不证明全部模块成功。依赖预检和入口导入错误直接传播，不纳入钩子的失败隔离。
启动应用的 CLI 在 `run_application` 的 finally 中检查 `auto_init.active`，启动已尝试且仍有待清理服务时统一停止，然后移除信号处理器。SIGTERM 请求退出，模块加载完成后进入统一清理。取消 CLI 任务也执行这条关闭流程，不卸载源码或 Python 包。

### 帮助、空命令与错误处理

`--help` 由参数解析器打印并退出，不调用模块管理方法。没有子命令时先执行 `offer_command_install()` 再显示帮助，没有对应的 ModuleManager 操作。
首次交互可询问安装绑定当前解释器和部署的全局启动器；可能更新用户 PATH，不安装业务模块或复制环境。非交互不询问，安装失败可重试，提示状态按部署记录。
刻意设计点是把终端引导与模块部署分开，Python 服务直接调用管理接口，不调用交互引导。

公共 API 返回数据或抛出异常，不替调用方退出进程；CLI 再转换为退出码：用法错误 2、普通依赖或文件错误通常 1、部署文件锁超时 2、包安装卸载失败 3、Ctrl+C 或取消 130，正常帮助为 0。
源码恢复也失败时异常组保留原错误和恢复错误；CLI 对全为已处理依赖/文件错误的异常组逐项报告并取最大退出码，其他异常仍传播。启动钩子异常按上面的分支隔离规则处理，不保证非零退出。

共同的 repair 处理对象是两个部署文件的事务前快照。取得部署文件锁后，残留 journal 的记录快照与当前文件相同则可清理；已经不同则要求明确修复授权。恢复不是重放原操作，不恢复运行实例或撤销已完成的包操作。

执行依据：[命令适配器](../../src/alira/cli/commands)、[CLI 分发](../../src/alira/cli/entrypoint.py)、[应用启动](../../src/alira/cli/application.py)、[管理器](../../src/alira/kernel/module/module_manager.py)、[源码处理](../../src/alira/kernel/module/sources/archive.py)。内部所有权和实现分析见[模块管理实现](../development/module-management.md)。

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

本地目录以路径原地登记，相对路径按当前工作目录解析并保存为绝对路径，保留独立仓库与 Git 历史；仓库目录名可以不同于 `BaseModule.name`。
裸模块名（例如 `alira add example`）按已登记模块名或内置模块查找，不会推断为当前目录下的同名目录；登记本地源码目录时使用 `./example` 等带路径的写法。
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

Python 删除接口不读取 stdin；回收站失败时由 `confirm_delete(directory)` 返回值决定是否永久删除，未提供回调或返回 False 时取消。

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
| 模块启动钩子 | 模块类的异步 `startup`；直接接收启动参数并可返回待输出文本。 |
| 模块依赖锁 | `modules.lock.json`；由 Alira 管理，记录已登记模块的源码信息、Python 依赖版本和包归属。 |
| 源码安装清单 | 传给 `add --manifest` 等命令的 YAML 文件，如 `package.yml`；列出模块源码位置及可选 Git 修订。 |
| application | 持有内核服务生命周期的应用外层；CLI 中由 `run_application` 启动内核、调用模块接口并负责退出清理。 |
| 热重载主进程 | 当前部署中运行 hotreload 控制服务、接收本机请求并实际操作模块的应用进程。 |
