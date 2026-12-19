# 声明与生命周期

[返回模块指南](README.md)

## 模块声明与模块入口

仓库根目录放置 `module.yaml` 和 `main.py`。前者描述模块，后者定义生命周期。
依赖管理命令读取模块元数据清单，无需解析或导入 Python 模块入口。下面是一个依赖数据库的模块元数据清单。

```yaml
name: reports
version: "1.0.0"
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

## 两种依赖

- `required_modules` 是 Alira 前置模块列表，每项为模块名和可选的 PEP 440 约束。该列表决定启动顺序。
- `requirements` 是 Python 包依赖列表，每项为一条 PEP 508 依赖，可包含 extras、版本范围和环境标记。不要填文件路径或 uv 命令选项。

两个列表默认为空，`required_kernel` 默认为 `">=3.0.0"`。模块运行期间不要修改依赖声明。
内核读取选中模块和全部传递依赖的模块元数据清单，验证名称、版本、内核约束和循环依赖，再导入模块入口。
模块元数据清单或模块依赖图错误会阻止这次导入。模块入口顶层代码在服务启动前执行，业务依赖导入和资源获取应放在 `startup()`。
安装与启动命令见[依赖管理](../guides/commands.md)。

## 生命周期钩子

| 钩子 | 调用时机与完成含义 |
| --- | --- |
| `async startup() -> None` | 所有前置模块已成功就绪后调用；返回即表示该模块就绪，不能只是启动一个尚未就绪的模块后台任务 |
| `async shutdown() -> None` | 正常退出，或启动失败、取消后的部分资源清理；返回即表示该模块拥有的清理工作完成 |
| `async health() -> ModuleStatus` | 调用方主动检查资源；框架不定时调用，不应隐式启动或停止服务 |

独立分支并行启动。某模块 `startup()` 抛普通异常时，内核立即记录异常，跳过其后继依赖方，
保留成功的前置模块和无关分支。该失败模块立即执行 `shutdown()`；`ImportError` 会附依赖修复提示。
因此资源应随获取随记录，清理必须能处理“只完成了一部分初始化”的状态。

正常退出按实际启动顺序逆序清理，保证依赖方先于前置模块关闭。清理普通异常会立即记录，
其他模块继续清理，该钩子不会重试。已开始的清理受到取消保护；模块应在钩子内等待自己创建的任务和资源结束。
不要依赖内核关闭 Apixis 事件核心来代替模块任务回收。

当前模块运行时每个进程只尝试一次模块加载；成功模块发现后不持续扫描目录，不提供运行时单独卸载或重新加载。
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

实现依据：[BaseModule](../../src/alira/kernel/module/base_module.py)、
[ModuleManager](../../src/alira/kernel/module/module_manager.py)、
[声明解析](../../src/alira/kernel/module/discovery/catalog.py)、
[运行时](../../src/alira/kernel/module/runtime/lifecycle.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
| 模块入口 | 模块根目录的 `main.py`，定义供内核发现和构造的 `BaseModule` 子类。 |
| 前置模块 | 在 `required_modules` 中声明的 Alira 模块；依赖方须等待这些模块成功启动后再启动。 |
| 模块发现 | 校验所选模块及其前置模块的元数据，挂接 Python 导入路径、导入模块入口并创建模块实例；不执行启动钩子。 |
