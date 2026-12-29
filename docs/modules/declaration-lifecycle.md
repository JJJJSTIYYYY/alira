# 声明与生命周期

[返回模块指南](README.md)

## 模块声明与模块入口

仓库根目录放置 `module.yaml` 和 `main.py`。前者描述模块，后者定义生命周期及可选的启动钩子。
依赖管理命令读取模块元数据清单，无需解析或导入 Python 模块入口。下面是一个依赖数据库的模块元数据清单。

```yaml
name: reports
version: "1.0.0"
alias:
  - report
description: 生成报表
required_modules:
  - "database>=3,<4"
required_kernel: ">=3.0.0"
requirements:
  - "httpx[socks]>=0.28,<1"
author: Example
email: dev@example.org
repository: https://example.org/reports
issue: https://example.org/reports/issues
```

`name` 和 `version` 是必填字符串，版本遵循 PEP 440，建议加引号以免 YAML 将版本解析成数字。
名称必须是合法的 Python 标识符，不能是关键字或以 `__` 开头。内置模块名与目录名一致。
外部仓库目录可任意命名，内核使用模块元数据清单里的名称挂接 `alira.modules.<name>`。
`alias` 是可选的别名列表，默认为空；每项也必须是合法的模块名，不能等于本模块的 `name`，列表内不能重复。
同一部署内，别名不能与其他模块的 `name` 或任何模块的别名重名；模块名本身仍保持唯一。
别名可用于 `run`、`remove`、`uninstall` 等接受模块名的命令，以及接受已注册模块名的
`run`、`check_health`、`preview_unload`、`unload` 接口。`add`、`install` 按规范模块名或来源处理，不解析别名。
`required_modules`、`alira.modules.<name>` 导入路径和事件归属始终使用规范名称 `name`。
例如把 `hotreload` 的别名设为 `reload` 后，`alira run reload` 与 `alira run hotreload` 启动同一个模块实例。
`description` 默认是空字符串，作者、邮箱和链接可省略。模块元数据清单中不能出现重复或未定义的字段。

在 `main.py` 中定义一个 `BaseModule` 子类，继承基类构造函数即可。内核用模块元数据清单字段创建实例，
例如在 `startup()` 中可直接使用 `self.name` 和 `self.version`。不要在模块入口顶层创建实例。
从其他文件导入的类不参与模块入口选择，同一个类的别名只计一次。

```python
from alira.kernel.module import BaseModule
from alira.shared import logger

class ReportsModule(BaseModule):
    async def startup(self) -> None:
        logger.info(f"Starting {self.name} {self.version}")

    async def shutdown(self) -> None:
        logger.info(f"Stopping {self.name}")
```

## 模块启动钩子与参数

模块类的异步 `startup` 同时获取资源和处理启动参数。普通 CLI 值作为位置参数，
`--name value` 作为关键词参数 `name=value`。可明确声明参数，也可使用 `*args` / `**kwargs`；
框架不根据类型注解转换参数值。例如，将上例 ReportsModule 的 startup 定义为：

```python
async def startup(self, command: str = "describe", *, label: str = "") -> str | None:
    if command == "describe":
        return f"{label or self.name} {self.version}: {self.description}"
    raise ValueError(f"Unknown startup command: {command!r}")
```

每个带参数的模块整体放在一个 shell 引号组中；无参数模块可直接写名称：

```bash
alira run 'reports describe --label "hello world"' database
alira run --no-sync 'reports describe' 'another_module serve --port=8080'
```

框架按 shell 引号规则拆分每组，第一个字段是模块名，再区分模块位置参数与模块关键词参数。
第一个命令相当于 `await reports_module.startup("describe", label="hello world")`；
第二个命令向 `another_module` 传入位置参数 `"serve"` 和关键词参数 `port="8080"`。
示例模块名和参数需替换为实际模块契约。

`--name value` 与 `--name=value` 等价；参数名中的连字符转为下划线，例如 `--output-dir /tmp/reports`
对应 `output_dir="/tmp/reports"`。参数值保留为字符串，包括负数和显式的空字符串。
单横线开头的值（例如 `-2`）仍属于模块位置参数或前一个模块关键词参数的值，不声明短选项。
无值选项传入 `True`，例如末尾的 `--verbose` 或后接另一个 `--option` 的 `--verbose`。
若无值选项后紧跟普通值，该普通值会作为其参数值；可用 `--` 明确结束模块关键词参数解析，之后全部作为位置参数。
参数值以 `--` 开头时使用 `--name=--value`。同一模块的关键词参数名不能重复，且归一化后必须是合法的非保留字 Python 标识符。
Alira 的 `--no-sync`、`--sync`、`--locked`、`--frozen`、`--protect-running` 放在模块引号组外，组内同名选项传给模块。
同一模块只能在一个引号组中携带参数；重复的无参数模块名不会重复启动实例或调用启动钩子。
别名与规范名称指向同一模块：同一命令中同时给出二者也只启动一次，参数只能提供一次；`module_args` 和
`module_kwargs` 可以按别名或规范名称索引，执行时统一对应到规范名称的模块。
模块发现只构造实例，不执行 startup。框架把启动参数直接传给绑定的异步 startup 方法，等待其返回后才启动依赖方。
自动补入的前置模块也执行 startup，没有显式参数时接收空参数列表。
startup 应在资源就绪和有限的参数分发完成后返回，不应作为长期运行循环；后台服务由模块持有任务并在 shutdown 中清理。
startup 执行时持有模块管理操作锁，不能反向调用获取同一锁的管理操作。

startup 返回 `str` 或 `None`。所有启动任务结束后，框架先打印模块依赖计划，再按模块依赖图遍历顺序
逐一打印返回字符串；并发完成顺序不改变文本输出顺序。`None` 不输出，空字符串输出空行。
startup 自行打印的文本立即输出，不参与返回字符串收集。
参数不符合 startup 签名、返回不支持的类型或其他普通异常均按启动失败处理：立即记录、清理部分资源并跳过依赖方；
取消则完成对应清理后传播。shutdown 必须能处理 startup 尚未执行函数体就因参数错误而失败的情况。

Python 调用通过与 CLI 共用的 `run` 接口启动，使用 `module_args` 和 `module_kwargs` 分别传递位置参数与关键词参数。以下代码放在异步函数中，假定 reports 及其前置模块已经通过 `alira add` 登记：

```python
from alira.kernel import auto_init, module_manager
from alira.kernel.initialize import initialize

initialize()
await auto_init.start()
try:
    await module_manager.run(
        "reports",
        module_args={"reports": ["describe"]},
        module_kwargs={"reports": {"label": "hello world"}},
    )
finally:
    await auto_init.stop()
```

参数只能指向这次加载选中的模块及其前置模块；Python 调用直接提供已解析的参数名与参数值。示例按有限的 describe 调用结束后关闭内核；长期运行的应用应在结束自身工作后统一关闭。
`run` 只负责模块依赖预检、发现和启动，不检查或管理内核生命周期。无模块名时只准备模块部署环境，不加载业务模块，也不启动内核。接口加载结束即返回，不安装进程信号处理器或等待进程退出。内核由 application 或显式 `initialize()` / `auto_init.start()` 持有；CLI 的 application 先启动内核，再调用相同的 `run` 接口，并负责等待退出和统一关闭。

## 两种依赖

- `required_modules` 是 Alira 前置模块列表，每项为模块名和可选的 PEP 440 约束。该列表决定启动顺序。跨模块导入公共包时，只能导入列表中直接声明的前置模块的公共包。
- `requirements` 是 Python 包依赖列表，每项为一条 PEP 508 依赖，可包含 extras、版本范围和环境标记。不要填文件路径或 uv 命令选项。声明预检会在当前 Python 环境中计算环境标记。条件不成立的依赖不参与当前环境的引用统计，无法求值的标记会使预检失败。

两个列表默认为空，`required_kernel` 默认为 `">=3.0.0"`。模块运行期间不要修改依赖声明。
内核读取选中模块和全部传递依赖的模块元数据清单，验证名称、版本、内核约束和循环依赖，再导入模块入口。
模块元数据清单或模块依赖图错误会阻止这次导入。模块入口顶层代码在业务模块 startup 前执行，业务依赖导入和资源获取应放在 `startup()`；内核服务的启动由 application 独立管理。
安装与启动命令见[依赖管理](../guides/commands.md)。

没有前置依赖关系的模块之间不允许互相导入公共包。仅经由第三模块存在传递依赖也不构成直接导入的依据。各种导入形式的约束与处理方式见[导入方向](conventions.md#导入方向)。

## 生命周期钩子

| 钩子 | 调用时机与完成含义 |
| --- | --- |
| `async startup(*args, **kwargs) -> str \| None` | 所有前置模块已成功就绪后传入本模块启动参数。等待资源就绪和参数处理完成后返回，依赖方随后启动 |
| `async shutdown() -> None` | 正常退出、定向卸载，或启动失败、取消后的部分资源清理。返回即表示该模块拥有的清理工作完成 |
| `async health() -> ModuleStatus` | 调用方主动检查资源；框架不定时调用，不应隐式启动或停止服务 |

独立分支并行启动。某模块 `startup()` 抛普通异常时，内核立即记录异常，跳过其后继依赖方，
保留成功的前置模块和无关分支。该失败模块立即执行 `shutdown()`；`ImportError` 会附依赖修复提示。
因此资源应随获取随记录，清理必须能处理“只完成了一部分初始化”的状态。

正常退出按实际启动顺序逆序清理，保证依赖方先于前置模块关闭。清理普通异常会立即记录，
其他模块继续清理，该钩子不会重试。已开始的清理受到取消保护；模块应在钩子内等待自己创建的任务和资源结束。
不要依赖内核关闭 Apixis 事件核心来代替模块任务回收。

默认每个进程只尝试一次模块加载。`module_manager.run(..., protect_running=True)` 可显式发现并增量启动新模块及其前置模块，跳过已成功启动模块的 startup，保留其原实例和元数据。失败模块可以再次尝试。全局 stop 后不能重新加载。增量启动本身不会持续扫描目录或刷新仍在运行的模块代码。保护参数不改变既有依赖解析规则，也不保证原实例符合最新版本要求，详见[运行接口](../guides/commands.md#run预检发现和启动)。
内核首次启动失败或被取消时，由 application 的内核生命周期流程清理服务。运行时 `manager.run` 的增量启动被取消时，仍在启动的模块执行部分资源清理；此前或本次已成功启动的模块继续运行，模块接口不会关闭内核。若 application 随后退出，才执行统一关闭。
`shutdown()` 不会卸载 Python 包、删除源码或清除 Python import 缓存。

## 请求订阅的归属

事件登记和注销统一放在模块 `main.py` 的 `startup()` / `shutdown()` 中。
Host 使用 `@bus.subscriber` 声明类、`@bus.handles(..., module=...)` 声明接收 `ApixEvent` 的异步方法，
显式读取请求并写入响应。事件名传模块内名称，事件来源模块通过 `module` 指定，订阅组 group 按订阅声明处的源码归属自动设置。
`@bus.subscriber` 默认不在构造时登记，创建对象不需要 Apixis 事件核心。`@bus.handles` 通过源码所属的 `module.yaml` 确定源码归属，导入不依赖模块发现或启动。
数据结构定义在所属模块的
`src/shared/events.py`，继承内核的 `Request`、`Response` 或 `Notification`，见[通信接口](communication.md)。

启动时先 `await host.start()` 等待资源就绪，再调用 `bus.handle(host)` 登记声明的前台事件处理器。
关闭时先 `await bus.aunhandle(host)`，再 `await host.stop()` 释放资源。
`bus.aunhandle` 仅移除该对象的声明订阅，并等待已捕获的处理链、取消回调和该处理器的后台事件任务结束；
等待期间资源保持可用，已经捕获但尚未进入方法的调用也能完成。
Host 无需自行维护在途请求计数或关闭期间的入口拦截，模块也无需保存处理器名称列表。
重复启动不重复注册；启动失败或取消后，先执行关闭清理再重试。

AgentModule 与 DatabaseModule 按此顺序管理各自的 Host。
直接业务调用、独立模块后台任务和另外手工登记的处理器不在对象注销的等待范围内，仍由模块自行管理。
清理应由模块生命周期任务执行，不在处理器内部等待自身注销。
若 `bus.aunhandle` 被取消，资源尚不能释放；保留对象，重新等待注销完成后再关闭资源。

## 健康与状态

`ModuleStatus` 包含 `health: bool`、`message: str`。基类 `health()` 返回不健康并说明未实现检查，
不根据“已注册”或“已加载”推断业务健康。覆写时应考虑启动前、部分初始化和关闭后的资源状态。

`await module_manager.check_health(*names)` 检查指定已注册模块；省略名称检查全部已注册模块，
包括未加载的模块，不隐式补前置模块。名称先全量验证，再依次调用各模块的 `health()`。
某个健康钩子抛普通异常时，该项转为 `health=False` 和异常说明，其余检查继续。

健康检查持有模块管理操作锁且无内置超时：钩子不能反向调用获取同一模块管理操作锁的管理器操作；
调用者可用 `asyncio.timeout(...)` 限定整个检查。取消会向外传播并释放模块管理操作锁。

| 管理器属性 | 含义 |
| --- | --- |
| `modules` | 当前已注册实例的只读映射；实例本身仍可变，读取不触发模块发现 |
| `loaded` | 成功启动且尚未完成关闭的模块名快照 |
| `unavailable` | 已发现且尚未注销的无生命周期类入口名称 |
| `deployments` | 模块安装声明中的模块名，不保证当前包已安装或模块已启动 |
| `dependencies` | 模块依赖锁中的 Python 包版本及所属模块，不是实时安装校验结果 |

`module_manager.module_changed()` 直接转发 `module_metadata_manager.changes()` 返回的字典，结构为
`{name: {"before": ModuleSpec, "after": ModuleSpec}}`，按缓存中的模块名排序。
`before` 是缓存声明，`after` 是当前磁盘声明。声明更名时，字典键仍使用缓存中的模块名。
没有变化时返回空字典。
它只比较当前 `module.yaml` 与缓存快照，不刷新缓存、导入入口或改变运行中的模块。
当前声明缺失或无效时抛 `DependencyError`。

`module_manager.pypkg_changed()` 检查缓存模块的 Python 依赖声明变化是否需要依赖准备。
管理器在首次 `start()`、首次 `discover()` 或首次手工注册带 Python 依赖的模块时，保存解释器实际安装的 Python 包启动版本快照。
它把变化的 `requirements` 中每条适用直接版本约束与该启动版本快照比较，
存在缺失版本或不满足约束的版本时返回 `True`；后续依赖锁或安装环境的变化不改变比较基准。
新增 extras 或新增、更换直接下载 URL 时，启动版本快照不足以确认兼容性，也保守返回 `True`。
没有依赖声明变化、直接版本约束仍兼容或环境标记不适用时返回 `False`；保留已有 extras/URL 或移除 extras 本身不触发变化。
该接口只读取声明和启动版本快照，不刷新缓存、解析完整传递依赖图或安装包，也不改变运行中的模块。
当前声明缺失或无效时抛 `DependencyError`。若检测到缓存声明中的依赖发生变化，且尚未建立启动版本快照，则抛 `RuntimeError`。

## 定向卸载与重新发现

在同一进程中更新模块时，通常使用 [hotreload 模块](../../src/alira/modules/hotreload/README.md)提供的卸载和重载请求。它保存待恢复模块的卸载快照、恢复启动参数，并在版本升级后发出通知。内核只处理本次管理调用，直接调用 `await module_manager.run("database", protect_running=True)` 不会自动恢复曾经依赖 database 的其他模块。

### 确认卸载范围

`module_manager.preview_unload(*names)` 只读内存，返回 `ModuleUnloadPlan`。预查和卸载都要求至少一个模块名或别名，接受已注册模块及已发现但没有生命周期类的入口。空选择或未知名称抛出 `ModuleLoadError`，全局关闭开始后抛出 `RuntimeError`。

| 字段 | 含义 |
| --- | --- |
| `targets` | 显式指定的模块，按请求顺序转为规范名称并去重。 |
| `dependents` | 目标之外所有运行中的直接和间接后置模块，也包含上次卸载中已关闭但尚未注销的后置模块。它们将与目标一同卸载。 |
| `packages` | 整批模块涉及的 Python 发行包，键为规范化发行包名，值为 `RuntimePackageInfo`。 |

`RuntimePackageInfo.version` 保存启动版本快照，启动时缺包为 `None`。`modules` 和 `remaining_modules` 分别记录当前持有者和卸载整批模块后的预计持有者，`ref_count` 和 `remaining_ref_count` 是对应数量。统计覆盖当前环境适用的直接依赖及从已安装包元数据可识别的传递依赖，每个模块对同一发行包只计一次。

### 执行卸载

`await module_manager.unload(*names)` 在操作锁内重新确认范围，按逆启动顺序逐个关闭运行实例。全部关闭成功后，内核批量注销、释放包引用并使相关模块元数据快照失效，返回以规范模块名为键的 `dict[str, UnloadedModule]`。结果先列显式目标，再按启动顺序列后置模块。例如 reports 依赖 database 且两者均在运行，卸载 database 会先关闭 reports，再关闭 database，结果中先列 database，再列 reports。

`UnloadedModule` 可从 `alira.kernel` 或 `alira.kernel.module` 导入。每个值保留原模块声明的所有字段，包括 `version`、`required_modules` 和 `requirements`，另有以下信息。调用方可保留这些数据，无需持有旧的模块实例。

| 字段 | 类型 | 用途 |
| --- | --- | --- |
| `directory` | `Path \| None` | 模块源码目录。手工注册的实例可能没有目录，重新启动前需提供可发现的源码或再次注册。 |
| `was_loaded` | `bool` | 区分曾经运行的模块与只登记未启动的模块或无生命周期类入口。 |
| `args` | `tuple[str, ...]` | 模块启动位置参数。 |
| `kwargs` | `dict[str, str \| bool]` | 模块启动关键词参数。 |

关闭钩子抛普通异常时，卸载中断并抛出 `ModuleLoadError`。调用任务被取消时会等待当前关闭钩子结束。这两种情况下，内核保留整批注册、元数据和包引用。已成功关闭的模块退出 `loaded`。以相同目标重试时跳过这些关闭钩子，返回结果仍保留原来的 `was_loaded` 和启动参数。失败的钩子可能已经释放了部分资源，模块应支持再次清理。

卸载只影响当前进程，保留磁盘源码、部署记录和已安装的发行包。内核清理已卸载模块的导入，尽力清理引用归零且归属明确的纯 Python 依赖。其他模块共享的包、内核依赖、原生扩展及归属不明的导入可能仍在内存中。旧对象的外部引用不会自动更新，遇到这些限制时应重启进程。

### 组合内核接口

以下示例供应用在独立控制任务中重启 reports 和所有已启动的后置模块。假设 reports 正在运行，涉及的模块均有可发现的源码，模块安装声明已与源码版本一致。切勿在启动、关闭、健康检查钩子或本次将被注销的事件处理器内等待这些操作。

```python
from alira.kernel import UnloadedModule, module_manager

async def restart_reports() -> dict[str, UnloadedModule]:
    async with module_manager.transaction():
        plan = module_manager.preview_unload("reports")
        print("一并关闭", sorted(plan.dependents))
        removed = await module_manager.unload(*plan.targets)
        running = {name: item for name, item in removed.items() if item.was_loaded}
        if running:
            await module_manager.run(
                *running,
                protect_running=True,
                module_args={name: item.args for name, item in running.items()},
                module_kwargs={name: item.kwargs for name, item in running.items()},
            )
            failed = running.keys() - module_manager.loaded
            if failed:
                raise RuntimeError(f"未能启动 {sorted(failed)}")
        return removed
```

`async with module_manager.transaction()` 让同一个 asyncio 任务在持有操作锁期间组合多次管理调用。其他任务的加锁操作会等待，同步的 `register()` 和 `discover()` 则抛出 `RuntimeError`。不要在事务中等待需要同一把锁的子任务。事务退出时释放操作锁，已完成的关闭、部署和启动各自生效。重新启动失败时，内核不会恢复旧实例。

需要在卸载前检查新依赖时，使用 `module_manager.select(*names, refresh=(), exclude=())`。传入规范模块名，得到按前置模块优先排序的 `dict[str, ModuleMetadata]`。已注册模块沿用运行声明，未注册模块和 `refresh` 指定的模块读取磁盘声明。`exclude` 列出的模块及依赖它们的目标不进入结果。选择过程不改写缓存、不导入入口、不启动模块。声明无效、所需依赖缺失或版本冲突会抛出 `DependencyError`。

例如 `selection = module_manager.select("reports", refresh={"reports"})` 会检查新版 reports 与保留的前置模块是否兼容。卸载后向 `run` 传入 `preflight=selection`，内核会在导入前核对声明和来源目录，并重新导入所选的未注册模块。若核对失败，内核抛出 `ModuleLoadError`，调用方应重新预检。模块版本变化时先通过 [add 或 install](../guides/commands.md) 更新部署，随后 `run` 仍按常规规则检查依赖。

实现依据：[BaseModule](../../src/alira/kernel/module/base_module.py)、
[ModuleManager](../../src/alira/kernel/module/module_manager.py)、
[声明解析](../../src/alira/kernel/module/discovery/catalog.py)、
[运行时](../../src/alira/kernel/module/runtime/lifecycle.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
| 模块入口 | 模块根目录的 `main.py`，定义供内核发现和构造的 `BaseModule` 子类及可选的启动钩子。 |
| 启动钩子 | 模块类的异步 `startup`；直接接收 CLI 参数，获取资源并返回待统一输出的文本或 `None`。 |
| 模块位置参数 | 模块引号组中未被关键词选项消耗的普通值；按出现顺序传给启动钩子的后续位置参数。 |
| 模块关键词参数 | 模块引号组中的 `--name` 选项；以归一化后的参数名传给启动钩子的关键词参数。 |
| 前置模块 | 在 `required_modules` 中声明的 Alira 模块；依赖方须等待这些模块成功启动后再启动。 |
| 模块发现 | 校验所选模块及其前置模块的元数据，挂接 Python 导入路径、导入模块入口并创建模块实例；不执行启动钩子。 |
| 后置模块 | 通过 `required_modules` 直接或间接依赖目标的模块。 |
| 定向卸载 | 关闭并注销显式目标及其运行中的后置模块，保留磁盘源码、部署记录和 Python 发行包。 |
| 启动版本快照 | 管理器首次初始化包状态时读取的实际安装版本，后续不替换。 |
| extras | Python 发行包的可选依赖集合，例如 `demo-pkg[feature]` 请求的 `feature`。 |
| application | 持有内核服务生命周期的应用外层；模块通过其中的 `run` 调用启动，应用退出时统一关闭内核服务。 |
