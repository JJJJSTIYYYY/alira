# 模块结构与边界

[返回模块指南](README.md)

## 源码组织

`alira init /absolute/path/module` 创建独立 Git 仓库和最小源码骨架，不声明部署、不安装依赖、不启动模块。
通过 `alira add /absolute/path/module` 原地登记；模块无需位于 Alira 源码仓库内。初始化需要 Git 命令可用。
目标路径已存在或是符号链接时初始化失败，不创建替代目标；Git 初始化使用模块自己的仓库路径，不继承 `GIT_DIR`、`GIT_WORK_TREE` 等仓库路径覆盖。

```text
<module>/
├── .git/
├── .gitignore
├── __init__.py
├── main.py
├── README.md
├── module.yaml
└── src/
    ├── __init__.py
    └── shared/
        ├── __init__.py
        ├── events.py
        └── model/
            └── __init__.py
```

`module.yaml` 声明元数据和依赖，`main.py` 定义生命周期类；业务实现按模块自身职责组织到 `src`，骨架不强制为每个模块建立无用服务层。
`src/shared/events.py` 定义模块拥有的公开事件名称和 payload 契约，`src/shared/model` 放可复用的公共模型。
生成的 `src/shared/__init__.py` 只重导出事件定义；新增公共模型时由作者明确决定导出面。
运行时的包名为 `alira.modules.<BaseModule.name>`，与仓库目录名无关；内部优先使用相对导入。
其他模块可通过此包名导入 `src/shared` 的公共契约，路径挂接由内核完成。

共享内容放在所有消费者可访问的最低所属层：只供一个模块复用的类型与方法留在该模块 `src/shared`；
应用全局配置、日志、版本支持属于 `alira.shared`；与业务无关的通用工具属于 `alira.utils`。
跨模块复用不等于把领域模型搬到全局 shared。

## 导入方向

依赖只能朝较低层：`modules -> kernel -> shared -> utils`，允许跳过中间层。

| 所属层 | 允许依赖 | 不允许依赖 |
| --- | --- | --- |
| `utils` | 标准库、第三方基础依赖、同层工具 | `shared`、`kernel`、业务模块 |
| 全局 `shared` | `utils` 和本层 | `kernel`、业务模块 |
| `kernel` | 全局 `shared`、`utils` | 具体业务实现；模块发现按约定导入声明入口除外 |
| 业务模块 | `kernel`、全局 `shared`、`utils`，以及其他模块的公开契约定义 | 其他模块的内部服务、私有缓存和运行时实例 |

绝对导入、相对导入、动态导入和 `TYPE_CHECKING` 导入都遵守同一边界。
变更导出或移动实现时应保留 `tests/test_package_exports.py` 的依赖方向和导入顺序检查。

## 模块间数据契约

模块通过 Apixis 事件请求、交付业务数据和返回结果。其他模块可以导入公开类型、纯方法和事件常量，
但不能用共享模块访问所属模块的单例服务、缓存或可变运行时状态。携带业务数据的模型实例通过事件交付。

模块通信统一通过 `alira.kernel.comlink.bus` 发布，context 显式使用 `ReqRespDTO` 或 `NotificationDTO`。
业务请求参数和结果分别放入 `request`、`result`，通知数据放入 `data`；处理器不能用响应替换整个 context。
请求读写、结果读写、发布方式和插件观察规则见[通信接口](communication.md#统一事件模型)。

事件名建议采用 `<module>.<domain>.<action>`。契约至少说明：

- 生产者、消费者，以及事件代表通知还是请求。
- payload 类型、必填字段、回复类型与关联方式。
- 失败、超时、取消和重复请求的语义。
- 消费者必须完成的副作用，及其完成确认方式。

等待得到的 event 是同一个可变事件对象，不是独立快照。处理器负责契约允许的变更；
等待者只消费结果，不修改 event 或 payload。`frozen=True` 数据类也不会冻结字段中的列表和字典，
不能据此推断嵌套内容不可变。

先使用 Apixis 的等待、事件关联和图执行能力，不自行复制调度器或另建一套事件总线。
对业务协议的补充应留在拥有该协议的模块，而不是塞入通用中间件参数。

## 边界字段校验

`alira.utils.validate_typed_dict_fields(data, schema, *, non_empty=False) -> None`
适用于数据进入模块边界时检查必填字段；内部已满足该契约时不重复检查。

| 项目 | 行为 |
| --- | --- |
| 必填字段 | 使用 TypedDict 的 `__required_keys__`，遵循继承、`total=False`、`Required`、`NotRequired` |
| 可选与额外字段 | 允许省略可选字段，保留额外字段 |
| `non_empty=True` | 拒绝必填值为 `None`、空字符串或空容器；`0`、`False` 有效 |
| 字段值 | 不检查或转换字段值类型，不复制或修改输入 |
| 成功 | 返回 `None`，调用方继续使用原映射 |
| 失败 | 输入不是 mapping 或 schema 不是 TypedDict 时抛 `TypeError`；缺失或不符合非空要求时抛 `ValueError` |

这是结构完整性检查，不替代业务校验或完整类型验证。
实现见[validation.py](../../src/alira/utils/validation.py)，契约测试见[test_validation.py](../../tests/utils/test_validation.py)。

## 模块配置与公共支持

复用应用级支持时从 `alira.shared` 导入 `config`、`logger` 和已公开配置常量。
应用配置从当前部署的 `projects/<root-hash>/config.yaml` 加载，缺项回退到 `~/.alira/config.yaml`；模块自有配置的解释、默认值和生命周期由模块负责，
框架没有承诺配置热更新。

`ALIRA_HOME` 固定为 `~/.alira`，供内核和业务模块使用，不从配置文件读取。
项目状态、日志和临时目录分别由 `ALIRA_HOME_PROJECTS`、`ALIRA_HOME_LOGS`、`ALIRA_HOME_TMP` 定义。
不要为了访问内置模块配置而导入其业务实现；未对齐模块的现有代码不能作为跨层访问的规范。

`ModuleNotLoaded` 是一个布尔值为假的不可用标记，`ModuleNotLoadedError` 用于说明缺少已加载模块。
它们不会自动触发安装、启动或依赖声明，也不授权直接读取其他模块运行时状态。

日志调用和显式文件导出见[日志接口](logging.md)，配置字段见[使用者配置指南](../guides/configuration.md)。

## 提交前检查

- 入口只定义生命周期类；业务导入、订阅和资源创建在 `startup()`。
- 名称、版本、Python 包依赖和模块前置依赖分别声明，管理命令能读取 `module.yaml`。
- `shutdown()` 能清理部分初始化状态，注销处理器并等待模块自己的任务和连接结束。
- 公共模型和事件契约归属于提供方模块，运行时业务数据通过事件传递。
- 等待使用正确的注册时机、关联方式和完成语义，并明确超时不自动取消已交付业务。
- 测试验证模块对外契约，不重复测试 Apixis 或 MyLLM 内部实现。

实现依据：[骨架生成](../../src/alira/kernel/module/sources/scaffold.py)、
[全局公共接口](../../src/alira/shared/__init__.py)、[配置](../../src/alira/shared/application/config.py)、
[层级检查](../../tests/test_package_exports.py)。
