# 依赖管理实现

[返回框架开发](README.md)

## 源码、声明和环境分开管理

内置模块根优先使用 `ALIRA_MODULES_DIR`；否则由已安装 Alira 包的位置确定，不搜索当前目录。状态固定存于 `~/.alira/projects/<sha256(realpath(modules_root))[:16]>/`。外部仓库的位置记录在 source 中：`directory` 来源原地使用绝对 `path`，其他来源记录发布后的绝对 `directory`。Python 包始终安装到执行命令的 `sys.executable`，所以状态隔离不等于解释器隔离。

静态目录和运行发现共用这些位置。运行阶段的 [ModuleFinder](../../src/alira/kernel/module/runtime/imports.py) 只映射注册包名 `alira.modules.<name>` 到仓库目录，其子包由 Python 标准导入机制查找，支持相对导入和跨模块公共契约导入。已从其他路径导入的同名包会被拒绝，不清除或替换正在使用的实例。

| 文件 | 内容与作用 |
| --- | --- |
| `modules.json` | format 2 期望声明：模块成员、版本、来源、模块依赖和 requirements 指纹 |
| `modules.lock.json` | format 1 解析结果：包版本、模块拥有者、来源与归档哈希、内核和 Python 身份 |
| `.lock` | filelock 使用的进程锁文件；文件存在不等于锁仍被持有 |
| `lock.info` | 当前操作的 pid、hostname、开始时间和操作名，只用于诊断 |
| `journal.json` | 操作前声明与锁的原始字节快照，以及本次发布的来源名称 |

源码存在不代表已经声明；移除声明默认不删除源码。项目 `uv.lock` 与模块锁属于不同管理路径，不能互相替换，见[使用指南](../guides/README.md)。

## 声明校验和解析

requirements 指纹计算遍历本地 `-r` / `-c` 包含，每个文件只处理一次；嵌套最多 100 层，根文件不计入层数。超限时以 `DependencyError` 报告根文件、超限文件及简化嵌套的处理建议。

[ModuleCatalog](../../src/alira/kernel/module/discovery/catalog.py)读取选中模块闭包，公共图解析器验证模块名、每个消费者的 PEP 440 约束、内核版本和环。静态管理与运行注册表共用该图算法；它使用迭代遍历，不枚举所有依赖路径。

[requirements.py](../../src/alira/kernel/module/dependencies/requirements.py)对 requirements 的字节、相对路径及本地 `-r` / `-c` 包含文件计算指纹。重复或循环包含只访问一次；远端 URL 作为父文件文本参与指纹，不在检查新鲜度时下载远端内容。深度上限及处理建议见[审查结论](review-notes.md#requirements-文件嵌套包含最多-100-层)。

[ModuleDependencies.resolve](../../src/alira/kernel/module/dependencies/deployment.py)先固定已安装内核运行依赖版本，再调用 uv 联合求解。随后用联合结果作为约束，计算每个 requirements 文件的完整包闭包和模块拥有关系。多个独立文件的闭包解析可在 TaskGroup 内并发；相同文件复用一次求解结果。

上一次模块锁用于优先保留可用版本，不是不可变约束。声明、源码摘要、requirements、解析器策略版本、Alira 版本和 Python 完整版本共同影响锁的新鲜度。无需解析时复用已有锁，不自动追逐仓库的新发行版本。

## 锁与安装

uv 输出的 PEP 751 数据转换成唯一持久的 JSON 模块锁。归档 URL/本地路径、SHA256、上传时间等信息保留；本地归档会补齐字节哈希。安装时仅由模块锁生成临时 `pylock.toml`，不把临时文件作为另一份持久真相。

[`run_uv`](../../src/alira/kernel/module/dependencies/uv.py)使用独立 argv 启动 `uv pip`，显式传入当前解释器。前台操作继承终端输出；后台准备捕获输出并在失败时报告。两者都等待子进程完成。调用取消会杀死并回收 uv 子进程，已发生的包变更可能部分保留。

内核发行包 `alira-harness` 的适用运行依赖闭包受保护；同解释器中安装的 uv 也受保护。模块包解析不得改动这些版本，内核包不写入受管 packages。卸载其他发行包前，还会解除其 RECORD 中对内核文件的重叠声明，避免删除仍由内核拥有的文件。

显式 `sync` 精确清理模块锁和内核集合以外的包，同时保留最近祖先 `pyproject.toml` 的 dev 组已安装闭包。`remove` / `uninstall` 根据模块锁确定卸载候选，与 `sync` 共用卸载入口，统一排除内核包和 dev 闭包。该保护遍历包含组、extras 和环境标记，只决定保留哪些包，不安装缺失 dev 包、不协调项目锁版本。`run`、`add` 等安装操作使用非精确模式保留无关包。

## 事务、恢复和来源

ModuleManager 的 asyncio 锁串行化同实例操作，DependencyLedger 的 filelock 串行化同源码根的进程写入，等待上限默认 30 秒。取得独占锁后，残留 journal 才进入恢复流程；不依据 PID 是否仍存活或 hostname 是否相同决定恢复资格。

若声明与锁未变，可清理残留 journal。若状态变化，一般修改命令要求 `--repair` 先恢复旧快照；应用 `prepare_run` 的同步路径自动携带 `repair=True`。`run --no-sync` 跳过整个准备过程。恢复与后续解析是不同步骤：恢复成功不保证当前输入满足 `--locked` 或 `--frozen`。

失败或取消时，声明和锁在 shield 保护下恢复；源码发布和 Python 包变更不做完整事务回滚。已发布源码保留供重试，包变更通过后续同步收敛。来源发布在 `ALIRA_HOME_PROJECTS/.alira-staging` 中准备并用原子替换发布；跨文件系统时先复制到源码根下的临时目录，再原子替换目标。临时源码目录在退出时清理；收据按源码根和输入标识隔离，支持同一项目内容相同的重试。源码不同则拒绝覆盖现有目录。

`remove --purge` / `uninstall` 备份所选源码并先处理回收站；回收站失败后仅精确的 `y` / `Y` 接受永久删除，其余输入或无可读 stdin 取消。确认完成前不更改 Python 包。后续失败会尝试从备份恢复源码；源码恢复也失败时使用异常组保留两类错误。普通 `remove` 不进入源码删除路径。

外部仓库可相互嵌套。源码删除前会拒绝包含未选中模块的目录；同时选中内外模块时，只处理最外层目录。删除后才生成剩余模块的锁，确保保留外层、删除内层时，外层源码指纹反映实际保留的文件。解析或安装失败仍通过同一备份和文件快照恢复。
