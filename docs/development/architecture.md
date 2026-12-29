# 架构与职责

[返回框架开发](README.md)

## 分层方向

依赖方向为 `modules → kernel → shared → utils`，上层可以直接依赖更低层。

| 层 | 所有权 | 约束 |
| --- | --- | --- |
| `src/alira/utils` | 与业务无关的 YAML、序列化、合并、验证等工具 | 不导入 shared、kernel 或业务模块 |
| `src/alira/shared` | 应用配置、日志、版本和应用级公共类型 | 不导入 kernel 或业务模块 |
| `src/alira/kernel` | 生命周期、模块管理和 Apixis 通信门面 | 不导入具体业务实现；ModuleManager 可发现模块入口 |
| `<module-repository>/src/shared` | 由该模块拥有的公共方法与类型；内置模块仍在 `src/alira/modules` | 不通过公开实例、缓存或服务交换运行时业务数据 |

模块间的业务请求、交付和结果走 Apixis 事件。模块在自身 `required_modules` 中直接声明提供方后，可导入其公共类型并向该前置模块定向发送事件。其余通信按[自身事件](../modules/communication.md#定向发送与自身事件)发布，承载业务数据的实例通过事件传递。
绝对、相对、动态和 `TYPE_CHECKING` 导入都受边界约束。[包导出测试](../../tests/test_package_exports.py)覆盖导入方向和部分导入顺序，移动实现或变更导出时须保留这些检查。

## 入口和启动边界

[`src/alira/main.py`](../../src/alira/main.py) 转入 [`cli/entrypoint.py`](../../src/alira/cli/entrypoint.py)。CLI 解析参数后，管理命令直接调用对应 handler。需要启动应用时，[`run_application`](../../src/alira/cli/application.py) 启动内核，再调用 `manager.run` 执行 `prepare_run → discover → _start_modules → ModuleRuntime.start`。

单独选择 `hotreload` 或 `reload` 时，CLI 在内核启动和部署预检前按需导入 [hotreload 客户端](../../src/alira/modules/hotreload/src/shared/control.py)。转发成功后客户端直接退出。主进程的[本机控制服务](../../src/alira/modules/hotreload/src/server.py)通过进程内 Apixis 事件提交请求，复用同一套模块管理接口。控制端口、认证和恢复意图由 hotreload 模块管理。内核无需导入控制模块的实现。

管理命令不启动内核生命周期或注册进程信号处理器。构造 ModuleManager 单例只建立依赖管理器、统一模块运行时和 asyncio 锁，不扫描模块或启动服务。

| 组件 | 源码 | 负责的事情 |
| --- | --- | --- |
| ModuleManager | [module_manager.py](../../src/alira/kernel/module/module_manager.py) | 串行化公开管理操作，组合模块源码来源、依赖与运行阶段 |
| ModuleMetadataManager / ModuleSpec | [metadata.py](../../src/alira/kernel/module/metadata.py) | 统一定位、读取、校验并持有完整模块元数据 |
| ModuleCatalog | [discovery/catalog.py](../../src/alira/kernel/module/discovery/catalog.py) | 使用管理中心提供的模块元数据，选择模块依赖闭包并排序 |
| resolve_module_graph | [discovery/resolution.py](../../src/alira/kernel/module/discovery/resolution.py) | 迭代收集选中模块依赖闭包，验证版本、缺失依赖和环 |
| ModuleDependencies / DependencyLedger | [dependencies/](../../src/alira/kernel/module/dependencies/) | Python 依赖、模块安装声明与模块依赖锁、事务恢复 |
| ModuleRuntime | [runtime/lifecycle.py](../../src/alira/kernel/module/runtime/lifecycle.py) | 模块发现、实例注册、运行依赖图、启动状态和逆序清理，共同持有一份模块运行状态 |
| sources | [sources/](../../src/alira/kernel/module/sources/) | 模块源码准备、校验、模块源码原子发布、脚手架和源码移除 |

## 实现专题

- [模块管理](module-management.md)：元数据、发现、依赖解析、事务和模块调度。
- [热重载实现与边界](hotreload-readiness.md)说明本机请求转发、内核卸载及 hotreload 的恢复职责。
- [内核运行](kernel-runtime.md)：服务顺序、信号和周期清理。
- [通信实现](communication.md)：Apixis 事件核心、模块命名空间和方法扩展点。
- [计算进程](computer.md)与[日志实现](logging.md)：各自的队列、错误和关闭边界。

## 配置读取

[`YamlConfig`](../../src/alira/utils/config.py)通过 `yaml.safe_load` 读取调用方指定的文件，只接受 YAML mapping；文件缺失或空文件得到空配置。点分路径逐层读取 mapping；缺键或 null 回退到 `defaults` 文件，再使用调用方默认值，不支持表达式执行。不深拷贝或合并配置映射。

[`shared/application/config.py`](../../src/alira/shared/application/config.py)在导入时读取当前 Alira 部署的 `projects/<root-hash>/config.yaml`，以 `~/.alira/config.yaml` 为逐项默认，再导出常量，不提供热重载。shared 中的 `deployment_directory()` 定位实际加载的 Alira 包目录，`deployment_state_directory()` 对该 Alira 部署目录计算状态命名空间。应用配置、ModuleManager 和全局命令安装询问共用此规则，模块发现目录不参与计算。导入只读，不创建文件。应用配置和日志属于 shared；业务模块拥有各自配置结构。内核和业务模块统一使用固定为 `~/.alira` 的 `ALIRA_HOME`；项目状态、日志、临时目录由对应 `ALIRA_HOME_*` 常量定义，均不从配置读取。

`LOG.debug_level`、`LOG.trace`、`LOG.max_log_file_size`、`LOG.log_buffer_size` 控制日志；`RUNTIME.cache_clean_interval` 控制定时清理。配置名、默认值和运行命令见[使用指南](../guides/README.md)。更改默认值或读取位置时同步更新配置测试和用户说明；不要因配置名有全局前缀就把业务服务实现移入 shared。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块入口 | 模块根目录的 `main.py`，定义供内核发现和构造的 `BaseModule` 子类。 |
| 模块依赖闭包 | 所选 Alira 模块及通过 `required_modules` 递归引用的全部前置模块，不是 Python 包依赖集合。 |
