# 声明与生命周期

[返回模块指南](README.md)

## 模块声明与模块入口

仓库根目录放置 `module.yaml` 和 `main.py`。前者描述模块，后者定义生命周期及可选的启动主函数。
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
`load`、`check_health` 接口；`add`、`install` 按规范模块名或来源处理，不解析别名。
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

## 模块启动主函数与参数

在 `main.py` 中定义可选的 `module_entry`，支持同步函数和异步函数。第一个位置参数固定接收内核已经创建并
完成 `startup()` 的本模块实例，普通 CLI 值作为后续位置参数，`--name value` 作为关键词参数 `name=value`。
可在函数签名中明确声明参数，也可使用 `*args` / `**kwargs` 接收。框架不根据类型注解转换参数值。

```python
def module_entry(
    module: ReportsModule, command: str = "describe", *, label: str = ""
) -> str | None:
    if command == "describe":
        return f"{label or module.name} {module.version}: {module.description}"
    raise ValueError(f"Unknown startup command: {command!r}")
```

每个带参数的模块整体放在一个 shell 引号组中；无参数模块可直接写名称：

```bash
alira run 'reports describe --label "hello world"' database
alira run --no-sync 'reports describe' 'another_module serve --port=8080'
```

框架按 shell 引号规则拆分每组，第一个字段是模块名，再区分模块位置参数与模块关键词参数。
第一个命令相当于 `module_entry(reports_module, "describe", label="hello world")`；
第二个命令向 `another_module` 传入位置参数 `"serve"` 和关键词参数 `port="8080"`。
示例模块名和参数需替换为实际模块契约。

`--name value` 与 `--name=value` 等价；参数名中的连字符转为下划线，例如 `--output-dir /tmp/reports`
对应 `output_dir="/tmp/reports"`。参数值保留为字符串，包括负数和显式的空字符串。
单横线开头的值（例如 `-2`）仍属于模块位置参数或前一个模块关键词参数的值，不声明短选项。
无值选项传入 `True`，例如末尾的 `--verbose` 或后接另一个 `--option` 的 `--verbose`。
若无值选项后紧跟普通值，该普通值会作为其参数值；可用 `--` 明确结束模块关键词参数解析，之后全部作为位置参数。
参数值以 `--` 开头时使用 `--name=--value`。同一模块的关键词参数名不能重复，且归一化后必须是合法的非保留字 Python 标识符。
Alira 的 `--no-sync`、`--sync`、`--locked`、`--frozen`、`--protect-running` 放在模块引号组外，组内同名选项传给模块。
同一模块只能在一个引号组中携带参数；重复的无参数模块名不会重复启动实例或调用启动主函数。
别名与规范名称指向同一模块：同一命令中同时给出二者也只启动一次，参数只能提供一次；`module_args` 和
`module_kwargs` 可以按别名或规范名称索引，执行时统一对应到规范名称的模块。
指定参数但模块未定义 `module_entry` 时，加载在调用任何 `startup()` 前报错。

模块发现只保存启动主函数，不执行它。每个模块的 `startup()` 成功后，框架调用并等待该模块启动主函数，
二者都完成后才启动其依赖方。自动补入的前置模块也会执行自己的启动主函数，没有显式参数时接收空参数列表。
启动主函数应完成有限的参数分发，不应作为长期运行循环；模块后台服务仍由生命周期钩子管理。
启动主函数与生命周期钩子执行时持有模块管理操作锁，不能反向调用获取同一锁的模块管理器操作。

启动主函数返回 `str` 或 `None`。所有启动任务结束后，框架先打印模块依赖计划，再按模块依赖图遍历顺序
逐一 `print` 返回字符串；并发任务的完成先后不改变文本输出顺序。`None` 不输出，空字符串输出空行。
启动主函数自行 `print` 的文本会立即输出，不参与返回字符串收集。
启动主函数抛普通异常、返回不支持的类型或被取消时，沿用 `startup()` 的失败或取消清理流程；
`startup()` 失败时不会调用启动主函数。未定义启动主函数的模块继续只执行生命周期钩子。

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

- `required_modules` 是 Alira 前置模块列表，每项为模块名和可选的 PEP 440 约束。该列表决定启动顺序。
- `requirements` 是 Python 包依赖列表，每项为一条 PEP 508 依赖，可包含 extras、版本范围和环境标记。不要填文件路径或 uv 命令选项。

两个列表默认为空，`required_kernel` 默认为 `">=3.0.0"`。模块运行期间不要修改依赖声明。
内核读取选中模块和全部传递依赖的模块元数据清单，验证名称、版本、内核约束和循环依赖，再导入模块入口。
模块元数据清单或模块依赖图错误会阻止这次导入。模块入口顶层代码在业务模块 startup 前执行，业务依赖导入和资源获取应放在 `startup()`；内核服务的启动由 application 独立管理。
安装与启动命令见[依赖管理](../guides/commands.md)。

## 生命周期钩子

| 钩子 | 调用时机与完成含义 |
| --- | --- |
| `async startup() -> None` | 所有前置模块已成功就绪后调用；等待资源就绪后返回，再执行可选的 `module_entry`，二者都完成才启动依赖方 |
| `async shutdown() -> None` | 正常退出，或启动失败、取消后的部分资源清理；返回即表示该模块拥有的清理工作完成 |
| `async health() -> ModuleStatus` | 调用方主动检查资源；框架不定时调用，不应隐式启动或停止服务 |

独立分支并行启动。某模块 `startup()` 或 `module_entry()` 抛普通异常时，内核立即记录异常，跳过其后继依赖方，
保留成功的前置模块和无关分支。该失败模块立即执行 `shutdown()`；`ImportError` 会附依赖修复提示。
因此资源应随获取随记录，清理必须能处理“只完成了一部分初始化”的状态。

正常退出按实际启动顺序逆序清理，保证依赖方先于前置模块关闭。清理普通异常会立即记录，
其他模块继续清理，该钩子不会重试。已开始的清理受到取消保护；模块应在钩子内等待自己创建的任务和资源结束。
不要依赖内核关闭 Apixis 事件核心来代替模块任务回收。

默认每个进程只尝试一次模块加载。`module_manager.run(..., protect_running=True)` 可显式发现并增量启动新模块及其前置模块，跳过已成功启动模块的 startup 和 module_entry，保留其原实例和元数据。失败模块可以再次尝试；全局 stop 后不能重新加载。不持续扫描目录，不提供运行时单独卸载或代码替换。保护参数不改变既有依赖解析规则，也不保证原实例符合最新版本要求，详见[运行接口](../guides/commands.md#run预检发现和启动)。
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
| `unavailable` | 最近模块发现中没有本地生命周期类的模块入口名称 |
| `deployments` | 模块安装声明中的模块名，不保证当前包已安装或模块已启动 |
| `dependencies` | 模块依赖锁中的 Python 包版本及所属模块，不是实时安装校验结果 |

`module_manager.module_changed()` 返回相对于模块元数据缓存发生变化的模块名列表，按名称排序。
它只比较当前 `module.yaml` 与缓存快照，不刷新缓存、导入入口或改变运行中的模块。
当前声明缺失或无效时抛 `DependencyError`。

`module_manager.pypkg_changed()` 检查缓存模块的 Python 依赖声明变化是否需要依赖准备。
管理器在首次 `start()` 或首次 `discover()` 导入模块入口前，保存解释器实际安装的 Python 包启动版本快照。
它把变化的 `requirements` 中每条适用直接版本约束与该启动版本快照比较，
存在缺失版本或不满足约束的版本时返回 `True`；后续依赖锁或安装环境的变化不改变比较基准。
新增 extras 或新增、更换直接下载 URL 时，启动版本快照不足以确认兼容性，也保守返回 `True`。
没有依赖声明变化、直接版本约束仍兼容或环境标记不适用时返回 `False`；保留已有 extras/URL 或移除 extras 本身不触发变化。
该接口只读取声明和启动版本快照，不刷新缓存、解析完整传递依赖图或安装包，也不改变运行中的模块。
当前声明缺失或无效时抛 `DependencyError`；已有缓存声明发生依赖变化、但尚未调用 `start()` 或 `discover()` 建立启动版本快照时抛 `RuntimeError`。

实现依据：[BaseModule](../../src/alira/kernel/module/base_module.py)、
[ModuleManager](../../src/alira/kernel/module/module_manager.py)、
[声明解析](../../src/alira/kernel/module/discovery/catalog.py)、
[运行时](../../src/alira/kernel/module/runtime/lifecycle.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
| 模块入口 | 模块根目录的 `main.py`，定义供内核发现和构造的 `BaseModule` 子类及可选的启动主函数。 |
| 启动主函数 | `main.py` 的 `module_entry`；在本模块 `startup()` 成功后接收实例及 CLI 参数，返回待统一输出的文本或 `None`。 |
| 模块位置参数 | 模块引号组中未被关键词选项消耗的普通值；按出现顺序传给启动主函数的后续位置参数。 |
| 模块关键词参数 | 模块引号组中的 `--name` 选项；以归一化后的参数名传给启动主函数的关键词参数。 |
| 前置模块 | 在 `required_modules` 中声明的 Alira 模块；依赖方须等待这些模块成功启动后再启动。 |
| 模块发现 | 校验所选模块及其前置模块的元数据，挂接 Python 导入路径、导入模块入口并创建模块实例；不执行启动钩子。 |
| 启动版本快照 | 管理器首次 `start()` 或 `discover()` 时读取的实际已安装 Python 包版本，后续不替换；不是模块依赖锁中的期望版本。 |
| extras | Python 发行包的可选依赖集合，例如 `demo-pkg[feature]` 请求的 `feature`。 |
| application | 持有内核服务生命周期的应用外层；模块通过其中的 `run` 调用启动，应用退出时统一关闭内核服务。 |
