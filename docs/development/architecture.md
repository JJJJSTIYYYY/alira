# 架构与职责

[返回框架开发](README.md)

## 分层方向

依赖方向为 `modules → kernel → shared → utils`，上层可以直接依赖更低层。

| 层 | 所有权 | 约束 |
| --- | --- | --- |
| `src/alira/utils` | 与业务无关的 YAML、序列化、合并、验证等工具 | 不导入 shared、kernel 或业务模块 |
| `src/alira/shared` | 应用配置、日志、版本和应用级公共类型 | 不导入 kernel 或业务模块 |
| `src/alira/kernel` | 生命周期、模块管理和 Apixis 通信门面 | 不导入具体业务实现；ModuleManager 可发现声明入口 |
| `<module-repository>/src/shared` | 由该模块拥有的公共方法与类型；内置模块仍在 `src/alira/modules` | 不通过公开实例、缓存或服务交换运行时业务数据 |

模块间的业务请求、交付和结果走 Apixis 事件；共享类型可导入，承载业务数据的实例通过事件传递。
绝对、相对、动态和 `TYPE_CHECKING` 导入都受边界约束。[包导出测试](../../tests/test_package_exports.py)覆盖导入方向和部分导入顺序，移动实现或变更导出时须保留这些检查。

## 入口和启动边界

[`src/alira/main.py`](../../src/alira/main.py) 转入 [`cli/entrypoint.py`](../../src/alira/cli/entrypoint.py)。CLI 先解析参数；管理命令直接调用对应 handler，应用启动才进入 `prepare_run → discover → run_application`。

管理命令不启动内核生命周期或注册进程信号处理器。构造 ModuleManager 单例只建立注册表、依赖管理器、运行时和 asyncio 锁，不扫描模块或启动服务。

| 组件 | 源码 | 负责的事情 |
| --- | --- | --- |
| ModuleManager | [module_manager.py](../../src/alira/kernel/module/module_manager.py) | 串行化公开管理操作，组合来源、依赖与运行阶段 |
| ModuleCatalog / ModuleSpec | [discovery/catalog.py](../../src/alira/kernel/module/discovery/catalog.py) | 读取和校验 `module.yaml`，选择传递依赖 |
| resolve_module_graph | [discovery/resolution.py](../../src/alira/kernel/module/discovery/resolution.py) | 迭代收集选中闭包，验证版本、缺失依赖和环 |
| ModuleRegistry | [runtime/registry.py](../../src/alira/kernel/module/runtime/registry.py) | 先登记源码归属，再导入入口并构造 BaseModule 子类 |
| ModuleDependencies / DependencyLedger | [dependencies/](../../src/alira/kernel/module/dependencies/) | Python 依赖、持久声明与模块锁、事务恢复 |
| ModuleRuntime | [runtime/lifecycle.py](../../src/alira/kernel/module/runtime/lifecycle.py) | 已校验图的启动与逆序清理 |
| sources | [sources/](../../src/alira/kernel/module/sources/) | 来源准备、校验、原子发布、脚手架和源码移除 |

## 静态声明与运行实例

依赖命令和运行时共用 `ModuleCatalog.select` 与 `ModuleSpec.read`。`module.yaml` 是模块元数据的唯一来源。管理命令无需导入入口，无法由清单推断服务健康状态。

`run` 不带模块名时只启动内核。有选择时，`discover(names=...)` 先校验所选模块及其前置闭包的清单，再一次性登记这些源码目录。外部仓库通过 ModuleFinder 挂接，入口按前置顺序导入。入口顶层执行的 `@bus.handles` 已能解析自己的订阅组。Apixis 负责声明收集、对象注册和注销。

内核查找每个 `main.py` 本地定义的唯一 `BaseModule` 子类，用清单字段构造实例。没有实现类的入口记入 `unavailable`。成功发现后复用同一批实例。入口导入或构造失败会释放本次查找器并撤销待登记的路径和实例。Python 已成功导入的模块仍可能被缓存。入口异常直接传播，`startup()` 的失败隔离仅适用于启动钩子。

`modules` 是只读映射视图，所含实例仍可变；`loaded` 是运行状态快照；`deployments` 是持久声明中的期望成员；`dependencies` 来自模块锁，不是实时安装验证。这些视图承担不同职责，不能互相替代。
