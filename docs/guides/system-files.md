# 系统文件与读写流程

[返回使用指南](README.md)

`module.yaml` 声明模块自身的完整元数据，`modules.json` 记录当前 Alira 部署要管理哪些模块及其来源，`modules.lock.json` 保存这些模块的依赖解析结果。源码存在、已登记、包已安装和模块正在运行是四种不同状态；这些文件不记录模块的实时启动状态。

## 文件在哪里

本文用以下路径缩写：

- `<module>`：某个模块的源码根目录，包含 `module.yaml`、`main.py` 和 `src/`。
- `<deployment>`：当前实际加载的 Alira 包目录；源码或 editable 安装为 `src/alira/`，wheel 安装为解释器中的 `site-packages/alira/`。路径规范化后作为 Alira 部署身份。
- `<modules_root>`：`<deployment>/modules/`，是该 Alira 部署的内置模块根；独立模块仓库不要求放在这里。
- `<state>`：`~/.alira/projects/<sha256(realpath(deployment))[:16]>/`。

```text
<module>/module.yaml                      模块元数据
<module>/config.yaml                      模块自有业务配置（由模块选择是否支持）
~/.alira/
  config.yaml                             用户全局默认应用配置
  projects/
    <root-hash>/
      config.yaml                        当前 Alira 部署的应用配置覆盖
      command-install.json               当前 Alira 部署的全局命令安装询问记录
      modules.json                       模块安装声明
      modules.lock.json                  模块依赖锁
      .lock                              并发修改文件锁
      lock.info                          当前修改操作的诊断信息
      journal.json                       未完成事务的恢复快照
      hotreload.lock                     热重载主进程持有的文件锁
      hotreload.key                      热重载主进程与本机客户端的认证密钥
      database/token_keys.json           database 自动生成的 JWT 当前及备用验证密钥
      database/token_keys.lock           密钥首次生成时的并发文件锁
      sources/<name>/                    ZIP / GitHub 发布的模块源码
    .alira-staging/
      receipt-<hash>.json                 模块源码发布的重试收据
  tmp/                                   解析、安装和源码备份的临时目录
  logs/<logger-name>/                     运行日志
```

本地模块仓库原地登记，路径可以位于任意位置，不复制进 `sources/`。不同的 Alira 部署目录对应不同的 `<state>`。工作目录、模块发现位置和登记的外部仓库不决定 Alira 部署身份；应用配置、模块安装声明、模块依赖锁和首次安装询问记录均按 Alira 部署隔离。

不同 `<state>` 仍使用执行 Alira 的同一个 Python 解释器安装包，状态隔离不等于 Python 环境隔离。

应用路径常量固定，不从配置文件或环境变量读取：

| 常量 | 目录 |
| --- | --- |
| `ALIRA_HOME` | `~/.alira` |
| `ALIRA_HOME_PROJECTS` | `~/.alira/projects` |
| `ALIRA_HOME_LOGS` | `~/.alira/logs` |
| `ALIRA_HOME_TMP` | `~/.alira/tmp` |

框架不支持跨主机共享 .alira。Alira 部署状态隔离不隔离业务数据库和日志；Python 包仍安装到当前解释器。

## 配置与模块元数据清单：谁维护，什么时候读

| 文件 | 维护方与写入时机 | 读取时机 | 缺失时 |
| --- | --- | --- | --- |
| `~/.alira/config.yaml` | 使用者维护，Alira 不自动生成或写回 | 首次导入应用配置模块时读取日志、计算池等默认设置 | 使用代码内置默认值 |
| `<state>/config.yaml` | 使用者维护，Alira 不自动生成或写回 | 同时读取，按配置项覆盖全局默认；缺失或 `null` 回退，保留 `false`、`0` 和空字符串 | 使用全局及代码默认值 |
| `<module>/config.yaml` | 模块或部署者维护，内核不统一生成或写回 | 模块自己的 `config.py` 被导入时；内置 agent、database、web 使用同目录文件 | 这三个内置模块使用各自默认值 |
| `<module>/module.yaml` | 模块作者维护；`alira init` 创建初始模板；`add` 不改写其内容 | 管理命令选择模块、启动前校验与发现，以及通信组件首次解析源码归属时，统一经 `ModuleMetadataManager` 读取 | 需要该模块元数据的操作报错 |
| 源码安装清单，如 `package.yml` | 使用者编写，文件名任意 | `add --manifest` 或 `install --manifest` / `--package` / `-r` 明确传入时读取 | 该次安装报错 |
| 项目的 `pyproject.toml`、`uv.lock` | 项目维护者与 uv 管理；Alira 管理命令不写入 | 外层 `uv sync` / `uv run` 准备项目环境；Alira 还从内置模块根的最近祖先 `pyproject.toml` 读取 dev 组，以保护已安装开发依赖 | 模块依赖锁仍独立工作；找不到项目配置时没有 dev 组保护 |

`module.yaml` 包含名称、别名、版本、描述、模块依赖、内核约束、Python 依赖列表及作者和仓库信息；字段见[模块元数据声明](../modules/declaration-lifecycle.md)。`<module>/config.yaml` 则存放模块业务选项，字段由各模块定义，见[模块业务配置](configuration.md#模块业务配置)。

源码安装清单只列来源及可选 Git 修订，不代替每个来源中的 `module.yaml`。其中的本地路径相对于源码安装清单所在目录，格式见[源码来源](commands.md#源码来源)。

应用配置不读取工作目录的 `config.yaml`。日志、计算池和上述三个模块的配置在导入时读取，修改后启动新进程生效。

[热重载服务](commands.md#从另一个终端热重载)和客户端优先读取 `<state>/config.yaml` 中的 `HOTRELOAD.ports`。缺失时读取 `~/.alira/config.yaml` 的同名配置，默认使用 `127.0.0.1` 的 TCP 端口 17460 至 17469。列表可配置 1 至 32 项，每项为 1 至 65535 的整数。端口去重后，主进程随机选择一个可用端口监听，客户端并发探测所有候选端口。更改端口列表后重启服务，确保客户端能找到监听端口。

```yaml
HOTRELOAD:
  ports: [17460, 17461]
```

运行发现和通信归属所用的模块元数据按规范化目录缓存并复用完整对象。安装管理和启动依赖预检则读取磁盘上的最新模块元数据清单，不覆盖运行期缓存。按已有模块依赖锁执行的 frozen 模式不检查最新声明。模块启动和全局停止保留元数据缓存。[定向卸载](../modules/declaration-lifecycle.md#定向卸载与重新发现)成功后，显式目标和一同注销的后置模块的运行元数据快照失效，部署文件仍保留。

## 模块安装声明与模块依赖锁的关系

| 文件 | 保存什么 | 谁会写入 | 谁会读取 |
| --- | --- | --- | --- |
| `<state>/modules.json`，`format: 2` | 模块成员、版本、绝对来源位置、模块依赖、Python requirements 指纹，以及部署级 `requires-kernel` 约束 | `add` / `install`、`remove` / `uninstall`；需要重新解析的 `lock` / `sync` / `tree` / `run`；`migrate` | `list`、常规依赖操作、普通运行发现、运行依赖状态恢复 |
| `<state>/modules.lock.json`，`format: 1` | 模块来源和源码摘要、requirements 指纹、各模块拥有的受管 Python 包及其传递依赖、包版本及归档哈希、Alira/Python/解析器身份 | 与上述模块安装声明一起生成；`migrate` 也可从迁移输入转换得到 | 依赖输入一致性检查、安装与释放包、`tree`、运行准备；`run --frozen` 还从这里取模块位置 |

`modules.json` 缺失时按空模块安装声明处理，不会扫描源码并自动登记。`modules.lock.json` 缺失时，普通解析路径可以创建它；需要检查或使用模块依赖锁的 `--locked`、`--frozen` 和 `lock --check` 流程会报错。`run --no-sync` 的例外见命令表。已有文件格式损坏时按命令模式报错或重新解析，不把损坏模块安装声明当作空模块安装声明。

CLI 和热重载主进程通过内核的部署接口维护这两份文件。`modules.json` 是期望 Alira 部署状态，不能从现有模块依赖锁反向推断一次新的部署选择。模块依赖锁中的版本也不表示当前解释器已经安装到位。内核包另行保护，不计入模块依赖锁的受管 Python 包集合。模块描述、作者等完整信息仍以 `module.yaml` 为准，部署文件只保存其管理所需字段。

```mermaid
flowchart TD
    P["源码安装清单 / 模块名 / 本地路径 / ZIP / GitHub"] --> A["add / install：选择来源和前置模块"]
    Y["module.yaml：完整元数据"] --> A
    A --> D["modules.json：期望模块安装声明"]
    D --> R["按已登记位置读取 module.yaml 并解析依赖"]
    Y --> R
    I["源码摘要、Alira / Python / 解析器身份"] --> R
    R --> L["modules.lock.json：解析结果"]
    R -->|更新模块安装声明中的元数据摘要| D
    L --> T["临时 pylock.toml"]
    T --> E["当前解释器中的 Python 包"]
    D --> S["run：选择模块源码位置"]
    L -->|run --frozen 的位置来源| S
    S --> YR["读取选中 module.yaml、校验模块依赖图"]
    YR --> M["导入 main.py，按模块元数据清单构造实例，再启动"]
```

解析成功后先写 `modules.json`，再写 `modules.lock.json`；这也是 `lock`、`sync` 可能同时更新两份文件的原因。模块依赖锁输入一致性还包含源码摘要：只修改实现文件也可能使模块依赖锁过期，并不只有依赖列表改变才重新生成模块依赖锁。无需重新生成模块依赖锁时复用现有版本，不主动追逐新发行版本。

项目 `uv.lock` 约束外层项目环境，模块依赖锁约束 Alira 管理的模块包。两者可以给同一个包锁定不同版本，导致 `uv run` 与 Alira 交替安装；处理方式见[双锁版本切换](troubleshooting.md#为什么每次运行都卸载并重新安装同一个包)。

## 按命令查看读写时机

表中“写模块安装声明和模块依赖锁”均指成功后的结果；失败后的处理见[中断恢复](troubleshooting.md#中断后的恢复)。管理命令不导入业务 `main.py`，只有运行发现阶段会导入入口。

| 命令 | 主要读取 | 持久写入 | Python 包 / 模块启动 |
| --- | --- | --- | --- |
| `init <path>` | 目标路径及 Git 环境 | 目标仓库的 `module.yaml`、`main.py` 等骨架 | 不安装、不启动、不写部署文件 |
| `list` | `modules.json` | 无 | 不检查包或源码 |
| `add` / `install` | 已有模块安装声明、所选模块元数据清单及全部传递前置模块、可用的旧模块依赖锁；可选源码安装清单 | 写模块安装声明和模块依赖锁；归档来源还可能发布源码及重试收据 | 安装依赖，保留无关包；不启动 |
| `add` / `install ... --no-sync` | 同上 | 同上 | 跳过包安装 |
| `lock` | 模块安装声明、模块元数据清单、源码摘要和旧模块依赖锁 | 模块依赖锁缺失或过期时写模块安装声明和模块依赖锁 | 不安装、不启动 |
| `lock --check` | 同上 | 无，缺少模块依赖锁或过期则失败 | 不安装、不启动 |
| `sync` | 模块安装声明、模块元数据清单和旧模块依赖锁、当前已安装包 | 必要时写模块安装声明和模块依赖锁；可按记录恢复缺失的归档来源 | 按模块依赖锁安装并清理多余包；不启动 |
| `sync --locked` | 模块安装声明和模块元数据清单与模块依赖锁的一致性、当前包 | 不替换模块安装声明或模块依赖锁；可恢复模块依赖锁指定的源码 | 过期即失败；模块依赖锁最新时可补齐包 |
| `sync --frozen` | 现有模块依赖锁、当前包，跳过模块安装声明输入一致性检查 | 不替换模块安装声明或模块依赖锁；可恢复模块依赖锁指定的源码 | 按模块依赖锁同步包 |
| `tree` | 先执行普通 `lock` 流程，再读依赖树 | 缺少模块依赖锁或过期时写模块安装声明和模块依赖锁 | 不安装、不启动 |
| `tree --locked` / `tree --frozen` | 前者检查依赖输入一致性，后者只读已有模块依赖锁 | 无 | 不安装、不启动 |
| `remove` / `uninstall` | 模块安装声明、旧模块依赖锁、保留模块的模块元数据清单 | 写剩余模块安装声明和模块依赖锁；`uninstall` / `remove --purge` 还删除选中源码 | 释放不再需要的受管 Python 包；只有 `remove` 支持用 `--no-sync` 跳过包变更 |
| `run [modules...]` | Alira 部署状态、模块元数据清单、源码摘要和当前包；同步后再读取选中模块元数据清单和入口 | 启动准备按需同步，过期时可写模块安装声明和模块依赖锁 | 准备环境时保留无关包；仅启动指定模块及前置模块，无模块名只启动内核 |
| `run 'hotreload …'` 转发至已有服务 | 端口配置、`hotreload.key` | 客户端不写部署文件。主进程在启动或重载时按需更新模块安装声明和模块依赖锁 | 主进程按需准备依赖。查询和停用保留部署记录和磁盘包 |
| `run ... --locked` / `--frozen` | 前者校验模块依赖锁最新，后者用现有模块依赖锁跳过依赖输入一致性检查；运行模块依赖图仍须校验 | 不重新解析模块安装声明或模块依赖锁 | 可补齐包，再启动 |
| `run ... --no-sync` | 跳过依赖准备；有选中模块时仍读模块安装声明中的位置和 `module.yaml`，组合 `--frozen` 时位置取模块依赖锁 | 无部署写入，不恢复依赖恢复记录 | 不安装包；校验所选模块依赖图后启动 |
| `migrate` | `~/.alira/modules.json`、`~/.alira/pylock.toml` 和对应模块元数据清单 | 在当前 `<state>` 写模块安装声明和模块依赖锁；原输入旁保留 `.v1.bak` 备份 | 不安装、不启动 |

`--no-sync` 在 `add` / `install` / `remove` 上只跳过包变更，仍更新模块安装声明和模块依赖锁；在 `run` 上跳过整个依赖准备阶段，包括 `--locked` 的模块依赖锁检查。`run --no-sync --frozen` 只有选择了模块、进入发现时才需要读取模块依赖锁中的位置。`--frozen` 跳过依赖输入一致性检查，不跳过实际运行时的模块元数据清单和模块依赖图校验。

修改 `module.yaml` 的版本后，应重新 `add <module>` 或 `add /absolute/path/module` 更新登记版本；普通 `lock` / `sync` 会拒绝登记版本与源码版本不一致。新增模块前置依赖时也应重新 `add`，将前置模块一并登记；普通 `lock` / `sync` 不自动添加未登记的模块。修改 requirements 或普通实现文件后，可用 `lock` 更新解析结果，或由普通 `sync` 按需完成，再安装到环境。

## 辅助文件的生命周期

需要修改 Alira 部署状态的命令先取得 `<state>/.lock`，然后处理旧依赖恢复记录、写 `lock.info`，并把模块安装声明和模块依赖锁的原始字节保存到 `journal.json`。即使模块依赖锁已经最新，普通 `lock` / `tree` 也会进入这个事务；“未更新模块安装声明和模块依赖锁”不代表没有辅助文件操作。`list`、`lock --check`、`tree --locked` 和 `tree --frozen` 不进入修改事务。

| 文件或目录 | 写入 / 删除时机 | 读取与用途 |
| --- | --- | --- |
| `<state>/.lock` | 进入修改操作时由 filelock 使用；操作结束释放并发修改文件锁，文件可继续存在 | 操作系统并发修改文件锁串行化同一 Alira 部署的修改，文件存在不等于正在占用 |
| `<state>/hotreload.lock` | 热重载主进程在服务运行期间持有，关闭时释放，文件可继续存在 | 限制同一部署只运行一个热重载主进程，独立于部署修改锁 |
| `<state>/hotreload.key` | 主进程启动时生成并替换上次异常退出遗留的密钥，正常关闭时删除 | 本机客户端与主进程相互认证。请勿共享该文件 |
| `<state>/lock.info` | 取得并发修改文件锁并完成旧事务恢复后写入；本次操作退出时移除 | 其他命令等待并发修改文件锁超时后用于展示 PID、主机、时间和操作名 |
| `<state>/journal.json` | 修改开始前记录模块安装声明与模块依赖锁的文件快照；新源码发布后追加名称；成功或成功回滚后删除 | 下次取得并发修改文件锁后判断是否需要恢复；恢复失败时保留以便处理 |
| `projects/.alira-staging/receipt-<hash>.json` | 源码准备通过校验后、原子发布前写入，操作后保留 | 重试同一模块源码来源时，用于复用相同的已发布内容；不是部署登记，不能代替 `modules.json` |
| `~/.alira/tmp/<临时子目录>/` | 解析时写 `requirements-*.txt`、`constraints.txt`、临时 `pylock.toml`；安装时从 JSON 模块依赖锁生成临时 `pylock.toml`；清理源码时保存备份 | 供当次 uv 操作或源码回滚使用；临时目录的管理作用域结束后清理，不是另一份持久依赖锁文件 |
| `projects/.alira-staging/source-*/` 等源码暂存目录 | 下载、解压时创建；`init` 在目标父目录暂存；跨文件系统发布还在目标根下暂存 | 发布或失败后清理临时树；已发布的正式源码可以保留 |

修改失败或取消时会恢复模块安装声明和模块依赖锁的快照，已发生的包变更可能保留。处理步骤和退出码见[故障排查](troubleshooting.md#中断后的恢复)，快照与恢复机制见[模块管理实现](../development/module-management.md#事务恢复和来源)。

## 其他持久文件

- `<state>/command-install.json`：无参数交互命令只检查当前 Alira 部署是否已经询问，不解析 JSON 内容。用户拒绝或安装成功后写入 `prompted` 标记；非交互、EOF 或安装失败不写。其他部署独立询问，拒绝不改变现有全局命令；接受后全局启动器切换到这次配置的部署和解释器。
- `~/.alira/logs/`：日志器接收记录后由后台线程写入，命名和排空语义见[日志](configuration.md#日志)。
- `~/.alira/sqlite/alira.sqlite3` 等数据库与业务导出文件属于模块运行数据，由模块生命周期和业务调用写入，不参与模块依赖解析。database 使用进程内 LRU 缓存，存储线程停止时清空，后续查询从 SQLite 重新加载。Alira 部署状态隔离不会自动隔离这些业务数据。数据库配置见[database 配置](configuration.md#database)。
- `migrate` 显式读取全局 `modules.json` 和 `pylock.toml` 作为转换输入；常规命令使用当前 `<state>`。迁移不会覆盖已经存在的目标模块安装声明或模块依赖锁，输入校验规则见[命令说明](commands.md#删除源码与恢复)。

内部职责与恢复机制见[模块管理实现](../development/module-management.md)，配置读取实现见[架构与职责](../development/architecture.md#配置读取)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
| 源码安装清单 | 传给 `add --manifest` 等命令的 YAML 文件，如 `package.yml`；列出模块源码位置及可选 Git 修订。 |
| 模块安装声明 | `modules.json`；记录当前 Alira 部署要管理的模块、版本及源码位置，不表示模块已经启动。 |
| 模块依赖锁 | `modules.lock.json`；由 Alira 管理，记录已登记模块的源码信息、Python 依赖版本和包归属。 |
