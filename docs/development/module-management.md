# 模块管理实现

[返回框架开发](README.md)

本文面向维护元数据、模块发现、依赖环境和模块生命周期的框架开发者。作者填写的模块元数据清单与钩子契约见[声明与生命周期](../modules/declaration-lifecycle.md)，文件位置与命令读写表见[系统文件与读写流程](../guides/system-files.md)。

## 元数据管理

### 元数据所有权

[`ModuleMetadataManager`](../../src/alira/kernel/module/metadata.py) 是模块基础设施的元数据管理中心，统一定位、读取、校验和持有 `module.yaml` 中的完整模块元数据。
它不依赖 `BaseModule`、`ModuleManager`、`ModuleRegistry`、`ComlinkBus` 或依赖图解析器。
元数据读取不导入 Python 入口，不创建业务实例，不启动服务，不解析模块的全部传递前置依赖或安装 Python 包。

`ModuleMetadata` 定义模块元数据清单字段，`ModuleSpec` 在这些字段之外携带模块元数据清单所在的规范化绝对目录。两者独立于生命周期类，`BaseModule` 继承字段定义。

| 消费方 | 使用元数据的目的 |
| --- | --- |
| `ComlinkBus`、`method_comlink` | 确定源码所属模块，为事件、处理器和订阅组添加模块命名空间 |
| `ModuleCatalog` | 读取模块元数据清单，调用 `resolve_module_graph` 选择全部传递前置模块并排序 |
| `ModuleRegistry` | 使用选中元数据导入入口，用模块元数据清单字段构造 `BaseModule` 子类 |
| `ModuleManager` | 查找内置来源、校验管理操作的输入，协调来源、依赖和生命周期 |
| 模块源码准备 | 验证解压或下载后的模块元数据清单 |
| 测试依赖脚本 | 经由同一目录选择流程收集内置模块的 Python 依赖 |

`ModuleMetadataManager` 与现有内核单例使用相同的 `__new__` 和一次性初始化模式。
每次正常构造都返回 `module_metadata_manager`，重复构造保留已读取的模块元数据。各组件直接使用这个单例，不通过构造参数传递或保存另一个引用字段。

### 元数据接口

- `read(directory, name=None, use_cache=True)` 读取指定目录的模块元数据清单，返回完整的 `ModuleSpec`。可用 `name` 检查模块元数据清单中的模块名称是否与选中的来源名称一致。默认复用并填充进程缓存；`use_cache=False` 每次从磁盘读取和校验，不查询、不填充、不覆盖进程缓存，返回独立的最新声明。
- `has_changes(directory)` 将磁盘上的最新模块声明与该规范化目录已缓存的声明比较，返回 `bool`。按 `ModuleMetadata` 的全部字段比较值，包含名称、版本、描述、依赖和作者信息，列表按顺序比较；降版本也算变化。源码、时间戳、YAML 格式和 `ModuleSpec.directory` 不参与比较。未缓存、文件缺失或声明无效时抛 `DependencyError`；比较不填充或覆盖缓存，重复调用始终与原快照比较。
- `find(source)` 查询源码文件所属模块，返回同一份 `ModuleSpec`。首次查询向上查找第一个 `module.yaml`，模块不支持嵌套。
- `names(directory)` 列出具有模块元数据清单的可见直接子目录名，不解析模块元数据清单，不校验依赖图。结果是来源目录键，外部仓库的真实模块名以模块元数据清单为准。

字段格式、重复键和 Python 依赖项格式在每次实际解析时校验；无缓存读取也使用同一套校验。内核版本约束、模块版本关系和依赖环由 `resolve_module_graph` 检查。
元数据读取不要求 `main.py` 存在。入口可用性由目录选择和来源安装流程在需要导入或安装时校验。

### 进程内一致性

缓存路径对每个规范化模块目录只解析一次，成功读取后保存完整模块元数据。默认读取、源码归属查询、运行期依赖选择和实例构造复用同一个对象。
元数据按来源目录区分，来源之间的名称冲突由选择和安装流程检查。

安装管理使用独立的无缓存读取路径。`ModuleCatalog.select(..., use_cache=False)` 对本次选择的全部传递前置模块读取最新声明，同一次选择内仍复用已读取的声明。`add/install` 的本地来源、清单来源、归档源码准备，以及 `lock/sync/tree/remove/uninstall/migrate` 和启动依赖预检均使用无缓存路径；显式 frozen 模式继续以已有模块依赖锁为准，纯读取安装记录的 `list` 不读取模块元数据清单。

因此，安装管理可以在已有模块运行期间按最新版本及依赖要求更新部署文件和 Python 包环境，同时保留运行发现和通信归属所用的旧元数据缓存。新声明损坏或缺失时直接报错，不退回旧缓存，也不替换已注册实例。

源码归属查询使用带目录边界的前缀匹配。缓存命中不读取文件或解析符号链接，新的源码文件及子目录也复用已知源码归属。
相对路径按当前工作目录转为绝对路径，冷查询解析符号链接。
缺失或无效的模块元数据清单不会进入缓存，纠正输入后可以重试。

框架不支持模块热重载。元数据在管理中心存活期间固定，调用方应将返回对象及其列表字段视为只读。
修改模块元数据清单后，安装管理通过无缓存路径读取新的元数据；运行发现和通信归属的缓存内容仍保留到进程结束。没有缓存刷新或失效接口，模块启动、停止及 Apixis 事件核心关闭均不清空元数据。

安装记录、模块依赖锁和运行状态仍由各自组件管理。它们不是元数据缓存，读取这些记录不会隐式刷新运行期模块元数据缓存。版本变更仍须通过显式 `add/install` 更新安装声明；普通 `sync/lock` 不自动接受声明与源码之间的版本不一致。

### 元数据测试隔离

元数据单元测试使用 `_new_for_tests()` 创建隔离实例，不替换进程单例。只创建 `module.yaml` 即可验证读取，无需模块入口、注册表或 Apixis 事件核心。
集成测试沿用生产单例，确认多个消费者一致使用已读取的模块元数据。测试 fixture 隔离单例状态，模拟新的进程时也由测试准备新的状态。生产接口不提供刷新能力。
测试本身的临时命名空间通过 `comlink_test_sources` fixture 提供。

## 发现与实例构造

发现流程使用同一份静态模块元数据，不从模块实例反推模块元数据。管理命令无需导入入口，也无法由模块元数据清单推断服务健康状态。

`manager.run()` 不带模块名时只执行模块部署预检，不发现或加载业务模块；CLI 的内核启动由 application 独立负责。有选择时，`discover(names=...)` 先校验所选模块及其全部传递前置模块的模块元数据清单，外部仓库通过 ModuleFinder 挂接，模块入口按前置顺序导入。`ComlinkBus` 通过元数据管理中心查询源码归属。源码归属解析与模块发现、实例化和启动相互独立。Apixis 负责事件订阅声明收集、对象注册和注销。

内核查找每个 `main.py` 本地定义的唯一 `BaseModule` 子类，用模块元数据清单字段构造实例。没有实现类的入口记入 `unavailable`。成功发现后复用同一批实例。入口导入或构造失败会释放本次查找器并丢弃本次待登记的实例。Python 已成功导入的模块仍可能被缓存。入口异常直接传播，`startup()` 的失败隔离仅适用于启动钩子。

`modules` 是只读映射视图，所含实例仍可变；`loaded` 是运行状态快照；`deployments` 是模块安装声明中的期望成员；`dependencies` 来自模块依赖锁，不是实时安装验证。这些视图承担不同职责，不能互相替代。

## 依赖环境

### 源码、模块安装声明和环境分开管理

Alira 部署身份是实际加载的包目录，源码安装为 `src/alira/`，wheel 安装为 `site-packages/alira/`。状态固定存于 `~/.alira/projects/<sha256(realpath(deployment))[:16]>/`。内置模块从该包的 `modules/` 发现，改变发现目录不会更换 DependencyLedger。`ALIRA_MODULES_DIR` 已废弃，不读取配置项或同名环境变量。外部仓库的位置记录在 source 中：`directory` 来源原地使用绝对 `path`，其他来源记录发布后的绝对 `directory`。Python 包始终安装到执行命令的 `sys.executable`，所以状态隔离不等于解释器隔离。

静态目录和运行发现共用这些位置。运行阶段的 [ModuleFinder](../../src/alira/kernel/module/runtime/imports.py) 只映射注册包名 `alira.modules.<name>` 到仓库目录，其子包由 Python 标准导入机制查找，支持相对导入和跨模块公共契约导入。已从其他路径导入的同名包会被拒绝，不清除或替换正在使用的实例。

文件位置、读写命令和输入关系统一见[系统文件与读写流程](../guides/system-files.md)。源码存在不代表已经登记；移除模块安装声明默认不删除源码。项目 `uv.lock` 与模块依赖锁属于不同管理路径。

### 模块安装声明校验和依赖解析

[ModuleCatalog](../../src/alira/kernel/module/discovery/catalog.py)读取选中模块及其全部传递前置模块，公共模块依赖图解析器验证模块名、每个消费者的 PEP 440 约束、内核版本和环。静态管理与运行注册表共用该模块依赖图算法；它使用迭代遍历，不枚举所有依赖路径。

[requirements.py](../../src/alira/kernel/module/dependencies/requirements.py) 对模块元数据清单中按行拼接的 Python 依赖计算 SHA-256，空列表不产生指纹。源码摘要单独覆盖整个模块元数据清单。

[ModuleDependencies.resolve](../../src/alira/kernel/module/dependencies/deployment.py) 固定已安装的内核运行依赖版本，将各模块的非空依赖列表写入临时工作目录，交给 uv 联合求解。随后以联合版本为约束，并发计算各模块所需 Python 包的全部传递依赖及其所属模块。只有一个模块声明 Python 依赖时直接复用联合结果。临时文件随工作目录清理。

上一次模块依赖锁用于优先保留可用版本，不是不可变约束。模块安装声明、源码摘要、requirements、解析器策略版本、Alira 版本和 Python 完整版本共同影响模块依赖锁的输入一致性。无需解析时复用已有模块依赖锁，不自动追逐仓库的新发行版本。

### 模块依赖锁与安装

uv 输出的 PEP 751 数据转换成唯一持久的 JSON 格式的模块依赖锁。归档 URL/本地路径、SHA256、上传时间等信息保留；本地归档会补齐字节哈希。安装时仅由模块依赖锁生成临时 `pylock.toml`，不把临时文件作为另一份持久真相。

[`run_uv`](../../src/alira/kernel/module/dependencies/uv.py)使用独立 argv 启动 `uv pip`，显式传入当前解释器。前台依赖操作继承终端输出；后台依赖准备捕获输出并在失败时报告。两者都等待子进程完成。调用取消会杀死并回收 uv 子进程，已发生的包变更可能部分保留。

`run_uv`、`resolve_requirements` 和求解结果类型 `ModuleRequirements` 属于内部实现，不从依赖包入口公开导出。CLI 与运行时集成通过 `ModuleManager` 的公共管理方法执行同一条部署流程；直接在 Alira 外执行 `pip` 或 `uv pip` 属于外部环境操作，不是另一条 Alira 管理入口。

内核发行包 `alira-harness` 的适用运行时直接及传递依赖受保护；同解释器中安装的 uv 也受保护。模块包解析不得改动这些版本，内核包不写入受管 Python 包集合。卸载其他发行包前，还会解除其 RECORD 中对内核文件的重叠声明，避免删除仍由内核拥有的文件。

显式 `sync` 精确清理模块依赖锁和内核集合以外的包，同时保留最近祖先 `pyproject.toml` 的 dev 组已安装的直接及传递依赖。`remove` / `uninstall` 根据模块依赖锁确定卸载候选，与 `sync` 共用卸载入口，统一排除内核包和 dev 直接及传递依赖。该保护遍历包含组、extras 和环境标记，只决定保留哪些包，不安装缺失 dev 包、不协调项目依赖锁版本。`run`、`add` 等安装操作使用非精确模式保留无关包。

### 事务、恢复和来源

ModuleManager 的 asyncio 锁串行化同实例操作，DependencyLedger 的并发修改文件锁串行化同部署的进程写入，等待上限默认 30 秒。取得独占并发修改文件锁后，残留依赖恢复记录才进入恢复流程；不依据 PID 是否仍存活或 hostname 是否相同决定恢复资格。

若模块安装声明与模块依赖锁未变，可清理残留的依赖恢复记录。若状态变化，一般修改命令要求 `--repair` 先恢复旧依赖状态文件快照；应用 `prepare_run` 的同步路径自动携带 `repair=True`。`run --no-sync` 跳过整个准备过程。恢复与后续解析是不同步骤：恢复成功不保证当前输入满足 `--locked` 或 `--frozen`。

失败或取消时，模块安装声明和模块依赖锁在 shield 保护下恢复；模块源码发布和 Python 包变更不做完整事务回滚。已发布源码保留供重试，包变更通过后续同步收敛。模块源码发布在 `ALIRA_HOME_PROJECTS/.alira-staging` 中准备并用原子替换发布；跨文件系统时先复制到源码根下的临时目录，再原子替换目标。临时源码目录在退出时清理；收据按源码根和输入标识隔离，支持同一项目内容相同的重试。源码不同则拒绝覆盖现有目录。

`remove --purge` / `uninstall` 备份所选源码并先处理回收站。公共 Python 接口在回收站失败后调用 `confirm_delete(directory) -> bool`，没有回调或返回 `False` 时取消永久删除，不读取 stdin；CLI 提供终端确认回调，仅精确的 `y` / `Y` 接受永久删除，其余输入或无可读 stdin 取消。确认完成前不更改 Python 包。后续失败会尝试从备份恢复源码；源码恢复也失败时使用异常组保留两类错误。普通 `remove` 不进入源码删除路径。

模块不支持嵌套。源码删除仍检查已登记路径，拒绝删除包含未选中源码的目录。删除后才生成剩余模块的模块依赖锁；解析或安装失败通过同一源码备份和依赖状态文件快照恢复。

## 模块启动和清理

`ModuleManager.run` 是 CLI 与运行时调用共用的模块启动编排入口：先完成 `prepare_run`，再按需发现和检查所选模块，最后调用 `load(verify_dependencies=False)`。空模块选择只执行部署预检，不调用业务模块加载。该接口不读取内核启动状态，不登记或启停内核服务，不打印应用 Logo。依赖解析、版本检查与冻结模块依赖锁模式沿用原规则。

内核生命周期由 application 或显式 `initialize()` / `auto_init.start()` 持有。CLI 的 `run_application` 在内核尚未尝试启动时调用 `initialize()`，按 Logger、Computer、ComlinkBus、ResourceCleaner、ModuleManager 的顺序登记全局服务，再执行 `auto_init.start()`；已启动内核由它复用。模块管理器不依赖这条内核组装路径。AutoInit 的 `status` 按 `idle` → `starting` → `running` → `stopping` → `stopped` 转移，并暴露同名布尔属性供状态判断复用，`transition_to()` 拒绝其他转移；`auto_init.started` 表示曾尝试启动，`auto_init.running` 表示全部服务已经就绪，`auto_init.active` 表示仍有待清理的注册服务。`start()` 串行化并发启动检查，返回 `True` 表示本次完成启动、`False` 表示复用已运行服务；负责首次服务启动的调用在失败或取消时清理已登记服务后传播错误，取消等待启动锁的其他调用不会取消实际启动。

CLI 的 `entrypoint.run` 只解析和分发命令，所有命令适配器直接使用全局单例，不接受管理器实例。`commands.run` 适配器完成引号组解析和 CLI 用法错误转换，再调用 `run_application`；application 打印应用输出、安装信号处理器并登记和启动内核后，将全部模块选项转发给全局 `module_manager.run`，并负责退出等待和最终关闭。因此 CLI 的模块依赖预检、模块发现发生在内核服务启动之后，但在业务模块 startup 之前。application 的 finally 在 `auto_init.active` 为真时调用统一 stop，继续清理中断后剩余的服务；模块接口本身不执行内核关闭。显式 Python 应用先调用 `initialize()`，再以 `await auto_init.start()` 和 `finally` 中的 `await auto_init.stop()` 包围 `manager.run()`，或由自己的 application 以同样职责管理内核。

`protect_running` 默认关闭；开启后允许增量发现与加载，复用已注册实例，调度器直接完成已 loaded 的节点，不再次执行 startup 或入口。新增模块仍经过原有依赖图校验，保护参数不提供已有实例与最新声明的版本一致性保证。模块管理操作锁串行化加载请求；取消新增模块启动仅清理本次未完成节点，既有内核和已经成功启动的模块保留到全局 stop。退出时按注册逆序停止内核服务，先关闭模块，再依次关闭 ResourceCleaner、ComlinkBus、Computer 和 Logger；stop 后禁止再次加载。

[ModuleRuntime](../../src/alira/kernel/module/runtime/lifecycle.py)只消费预先校验的模块依赖图，不负责安装依赖。TopologicalSorter 决定可启动节点；为当前依赖已满足的模块节点创建并发任务，有依赖关系的模块须等所有前置模块成功加入 `loaded`。

`startup()` 的普通异常立即日志化。失败模块清理部分资源，只跳过后继依赖方，其他分支继续；失败不自动使 CLI 退出。导入依赖错误会补充同步提示，但模块入口导入错误发生在 runtime 之外。`ModuleManager.load()` 在模块管理操作锁内执行，hook 不应重新进入需要该模块管理操作锁的管理方法。

启动顺序在启动任务开始时记录。退出按逆序逐个调用 `shutdown()`；由于依赖方仅在前置方成功之后启动，逆序满足依赖关闭顺序。失败启动不留待全局 stop 重复清理。单个模块关闭用独立任务和 shield 完成，普通清理失败即时记录；当前没有热加载、单独卸载或失败清理重试。

展示计划不参与调度：汇合分支显示为 `(A -> B, C) -> D`；多次引用的非叶子子图独立展开一次，其余位置引用模块名。生成过程迭代执行，展示存储规模为 `O(V + E)`，避免长链递归或菱形路径枚举。失败显示红色 `name[x]`，未启动显示灰色。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
| 模块安装声明 | `modules.json`；记录当前 Alira 部署要管理的模块、版本及源码位置，不表示模块已经启动。 |
| 模块依赖锁 | `modules.lock.json`；记录模块源码信息、Python 依赖版本和包归属，由 Alira 管理。 |
| 依赖恢复记录 | `journal.json`；保存修改依赖状态前的文件快照等恢复信息，不是应用运行日志。 |
| application | 持有内核服务生命周期的应用外层；模块启动接口在其管理的内核生命周期内运行。 |
