# 声明与生命周期

[返回模块指南](README.md)

## 声明入口

每个独立模块仓库使用一个 `main.py` 入口，导出恰好一个完成初始化的 `BaseModule` 实例。
多个变量指向同一实例只计一次；只有类、没有实例的入口不能作为可启动声明。
名称是合法 Python 标识符，不能是关键字或以 `__` 开头。内置模块名与目录名一致；
外部仓库目录名可以不同于模块名，内核按登记名称挂接 Python 包。

从 `alira.kernel.module` 导入 `BaseModule`、`ModuleStatus`。构造函数只保存元数据，
不导入业务实现、不建立连接、不注册订阅、不创建后台任务。业务导入和资源获取放在 `startup()` 中。
`main.py` 会被运行时导入，顶层副作用会发生在模块真正启动之前。

| `BaseModule` 参数 | 契约 |
| --- | --- |
| `name: str` | 注册模块名，决定依赖名称与 `alira.modules.<name>` 包名 |
| `version: str` | 符合 PEP 440 的模块版本 |
| `description: str = ""` | 模块用途说明 |
| `required_modules: list[str] \| None = None` | 前置模块名及可选 PEP 440 约束；默认无前置模块 |
| `required_kernel: str = ">=3.0.0"` | 内核版本约束 |
| `requirements_txt: str \| Path \| None = None` | 显式依赖文件路径，或自动查找入口旁的 `requirements.txt` |
| `author: str \| None = None` | 可选作者信息 |

依赖管理命令以 AST 读取声明，不执行任意计算。名称、版本、前置依赖和显式依赖路径应使用字面量，
或当前静态解析器支持的顶层常量；显式依赖路径在入口中使用字符串，不通过函数调用计算。
需要自定义构造函数时，保证静态解析器能识别基类初始化中的声明。

## 两种依赖

Python 包依赖写入模块的 `requirements.txt`；运行时模块依赖写入 `required_modules`。
二者不能互相替代。`required_modules` 中可写 `"<module>>=1.0,<2.0"`，其中 `<module>` 替换为实际模块名；
不接受 Python 包 extras、URL 或环境标记。

`requirements_txt=None` 时，默认依赖文件不存在表示无 Python 包依赖；显式路径不存在则失败。
显式相对路径以当前模块仓库目录为基准，与启动工作目录无关。
运行中的声明不应修改 `required_modules`；传入的非空列表由实例直接持有。

加载前会验证选中模块的前置闭包：所有前置模块存在、每个消费者的版本约束都成立、内核兼容且图无环。
元数据或依赖图错误会阻止此次加载。模块声明保证启动顺序，不会验证消费者与提供方的事件契约是否一致。
源码目录存在也不表示已经加入部署声明；声明、安装和启动命令见 [依赖管理](../guides/README.md)。

## 生命周期钩子

| 钩子 | 调用时机与完成含义 |
| --- | --- |
| `async startup() -> None` | 所有前置模块已成功就绪后调用；返回即表示该模块就绪，不能只是启动一个尚未就绪的后台任务 |
| `async shutdown() -> None` | 正常退出，或启动失败、取消后的部分资源清理；返回即表示该模块拥有的清理工作完成 |
| `async health() -> ModuleStatus` | 调用方主动检查资源；框架不定时调用，不应隐式启动或停止服务 |

独立分支并行启动。某模块 `startup()` 抛普通异常时，内核立即记录异常，跳过其后继依赖方，
保留成功的前置模块和无关分支。该失败模块立即执行 `shutdown()`；`ImportError` 会附依赖修复提示。
因此资源应随获取随记录，清理必须能处理“只完成了一部分初始化”的状态。

正常退出按实际启动顺序逆序清理，保证依赖方先于前置模块关闭。清理普通异常会立即记录，
其他模块继续清理，该钩子不会重试。已开始的清理受到取消保护；模块应在钩子内等待自己创建的任务和资源结束。
不要依赖内核关闭事件核心来代替模块任务回收。

当前运行时每个进程只尝试一次模块加载；成功发现后不持续扫描目录，不提供运行时单独卸载或重新加载。
`shutdown()` 不会卸载 Python 包、删除源码或清除 Python import 缓存。

## 请求订阅的归属

事件登记和注销统一放在模块 `main.py` 的 `startup()` / `shutdown()` 中。
Host 使用 `@bus.subscriber` 声明类、`@bus.handles(..., module=...)` 声明接收 `ApixEvent` 的异步方法，
显式读取请求并写入响应。事件名传模块内名称，来源模块通过 `module` 指定，group 按声明处自动设置。
`@bus.subscriber` 默认不在构造时登记，创建对象不需要事件核心或已完成的模块发现。
数据结构定义在所属模块的
`src/shared/events.py`，继承内核的 `Request`、`Response` 或 `Notification`，见[通信接口](communication.md)。

启动时先 `await host.start()` 等待资源就绪，再调用 `bus.handle(host)` 登记声明的前台处理器。
关闭时先 `await bus.aunhandle(host)`，再 `await host.stop()` 释放资源。
`bus.aunhandle` 仅移除该对象的声明订阅，并等待已捕获的处理链、取消回调和该处理器的后台任务结束；
等待期间资源保持可用，已经捕获但尚未进入方法的调用也能完成。
Host 无需自行维护在途请求计数或关闭期间的入口拦截，模块也无需保存处理器名称列表。
重复启动不重复注册；启动失败或取消后，先执行关闭清理再重试。

AgentModule 与 DatabaseModule 按此顺序管理各自的 Host。
直接业务调用、独立后台任务和另外手工登记的处理器不在对象注销的等待范围内，仍由模块自行管理。
清理应由模块生命周期任务执行，不在处理器内部等待自身注销。
若 `bus.aunhandle` 被取消，资源尚不能释放；保留对象，重新等待注销完成后再关闭资源。

## 健康与状态

`ModuleStatus` 包含 `health: bool`、`message: str`。基类 `health()` 返回不健康并说明未实现检查，
不根据“已注册”或“已加载”推断业务健康。覆写时应考虑启动前、部分初始化和关闭后的资源状态。

`await module_manager.check_health(*names)` 检查指定已注册模块；省略名称检查全部已注册模块，
包括未加载的模块，不隐式补前置模块。名称先全量验证，再依次调用各模块的 `health()`。
某个健康钩子抛普通异常时，该项转为 `health=False` 和异常说明，其余检查继续。

健康检查持有管理器操作锁且无内置超时：钩子不能反向调用获取同一锁的管理器操作；
调用者可用 `asyncio.timeout(...)` 限定整个检查。取消会向外传播并释放管理器锁。

| 管理器属性 | 含义 |
| --- | --- |
| `modules` | 当前已注册实例的只读映射；实例本身仍可变，读取不触发发现 |
| `loaded` | 成功启动且尚未完成关闭的模块名快照 |
| `unavailable` | 最近发现中没有有效实例的入口名称 |
| `deployments` | 依赖声明中的模块名，不保证当前包已安装或模块已启动 |
| `dependencies` | 模块锁中的 Python 包版本和归属，不是实时安装校验结果 |

实现依据：[BaseModule](../../src/alira/kernel/module/base_module.py)、
[ModuleManager](../../src/alira/kernel/module/module_manager.py)、
[声明解析](../../src/alira/kernel/module/discovery/catalog.py)、
[运行时](../../src/alira/kernel/module/runtime/lifecycle.py)。
