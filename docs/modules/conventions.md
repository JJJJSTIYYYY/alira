# 模块结构与边界

[返回模块指南](README.md)

## 源码组织

`alira init path` 创建独立 Git 仓库和最小源码骨架；相对路径基于当前工作目录，例如 `alira init module` 在当前目录创建 `module`。不声明部署、不安装依赖、不启动模块。
通过 `alira add path` 原地登记，相对路径基于当前工作目录；模块无需位于 Alira 源码仓库内。初始化需要 Git 命令可用。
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

`module.yaml` 声明模块元数据和依赖，`main.py` 定义生命周期类，异步 `startup(*args, **kwargs)` 负责资源初始化和启动参数处理。
生成的异步启动钩子默认返回 `None`，可按[启动参数契约](declaration-lifecycle.md#模块启动钩子与参数)补充参数分发与返回文本。
业务实现按模块自身职责组织到 `src`，骨架不强制为每个模块建立无用服务层。
`src/shared/events.py` 定义模块拥有的公开事件名称和 payload 契约，`src/shared/model` 放可复用的公共模型。
生成的 `src/shared/__init__.py` 只重导出事件定义；新增公共模型时由作者明确决定导出面。
运行时的包名为 `alira.modules.<BaseModule.name>`，与仓库目录名无关；内部优先使用相对导入。
其他模块在 `required_modules` 中直接声明依赖后，可通过此包名导入 `src/shared` 的模块接口契约，路径挂接由内核完成。没有声明依赖的模块不允许导入。

共享内容放在所有消费者可访问的最低所属层：只供一个模块复用的类型与方法留在该模块 `src/shared`；
应用全局配置、日志、版本支持属于 `alira.shared`；与业务无关的通用工具属于 `alira.utils`。
跨模块复用不等于把领域模型搬到全局 shared。

## 独立仓库间导入 shared

两个模块的源码可以分别放在不同目录和 Git 仓库中，无需复制到 Alira 项目内。
例如 module_B 依赖 module_A，先创建两个仓库；下面的绝对路径替换为自己的目标路径：

```bash
alira init /work/module_A
alira init /other/module_B
```

在 `/work/module_A/src/shared/model/__init__.py` 中定义公共模型：

```python
from dataclasses import dataclass

@dataclass(frozen=True, slots=True)
class SharedItem:
    item_id: str
```

在 `/work/module_A/src/shared/__init__.py` 中保留已有事件导出，并添加模型导出：

```python
from .events import *
from .model import SharedItem
```

module_A 使用生成的模块元数据清单即可；在 `/other/module_B/module.yaml` 中将 `required_modules` 改为：

```yaml
required_modules:
  - "module_A>=0.1,<1" # 版本要求视实际版本号来定
```

保留模块元数据清单中的 `name: module_B`、`version` 等其他字段。
`required_modules` 声明 Alira 模块依赖，不会自动查找外部仓库；两个源码位置都需要登记。
在 `/other/module_B/main.py` 中使用提供方的公共类型：

```python
from alira.kernel.module import BaseModule
from alira.shared import logger

class Module(BaseModule):
    async def startup(self) -> None:
        from alira.modules.module_A.src.shared import SharedItem

        logger.info(f"Shared type: {SharedItem.__module__}.{SharedItem.__name__}")
```

通过同一个 Alira 部署执行登记和运行：

```bash
alira add /work/module_A /other/module_B
alira run module_B
```

`add` 原地登记两个仓库并准备 Python 依赖；`run module_B` 发现选中模块及其前置模块，
挂接导入路径，再按依赖顺序启动 module_A、module_B。导入路径中的名称来自 `module.yaml` 的 `name`，
与仓库目录名无关。`alira.modules` 是运行时的包名映射，不要求源码位于 Alira 安装目录。
模块自身的代码优先用相对导入，跨模块导入统一使用 `alira.modules.<name>.src.shared`，
不混用 `module_A.src.shared` 等顶层包名。

登记源码不会让普通 Python 进程自动获得外部包的导入路径。Python 已能解析的公共包可直接导入。独立脚本或测试需要 Alira 为外部仓库建立包名映射时，可以先在同一部署发现 module_B，再导入前置模块 module_A 的公共类型。

```python
from alira.kernel.module import module_manager

module_manager.discover(names=["module_B"])

from alira.modules.module_A.src.shared import SharedItem
```

`discover()` 会导入选中模块及其前置模块的入口、创建模块实例，但不调用 `startup()`。
因此 shared 只提供公共类型、事件常量和纯方法；导入不代表服务已经就绪。
业务数据仍通过事件交付，不能借 shared 访问另一个模块的运行时实例。
依赖与启动约定见[声明与生命周期](declaration-lifecycle.md)，源码来源和管理选项见[命令参考](../guides/commands.md#源码来源)。

## 导入方向

依赖只能朝较低层：`modules -> kernel -> shared -> utils`，允许跳过中间层。

| 所属层 | 允许依赖 | 不允许依赖 |
| --- | --- | --- |
| `utils` | 标准库、第三方基础依赖、同层工具 | `shared`、`kernel`、业务模块 |
| 全局 `shared` | `utils` 和本层 | `kernel`、业务模块 |
| `kernel` | 全局 `shared`、`utils` | 具体业务实现；模块发现按约定导入声明入口除外 |
| 业务模块 | `kernel`、全局 `shared`、`utils`，以及已在自身 `required_modules` 中直接声明的其他模块的公开契约定义 | 未声明前置依赖的其他模块公共包、其他模块的内部服务、私有缓存和运行时实例 |

绝对导入、相对导入、动态导入和 `TYPE_CHECKING` 导入都遵守同一边界。

跨模块导入公共包时，模块作者必须在 `module.yaml` 的 `required_modules` 中直接声明提供方。内核按依赖顺序启动双方。传递依赖不能代替直接声明。条件导入、函数内导入、动态导入和 `TYPE_CHECKING` 下的类型导入同样受限。若声明会形成 `required_modules` 环，应调整模块依赖或把公共契约移到合适的共享层，不能用延迟导入规避。依赖与启动关系见[声明与生命周期](declaration-lifecycle.md#两种依赖)。

变更导出或移动实现时应保留 `tests/test_package_exports.py` 的依赖方向和导入顺序检查。

## 模块间事件数据约定

模块通过 Apixis 事件请求、交付业务数据和返回结果。后置模块只能向自身 `required_modules` 直接声明的前置模块定向发送事件，其余通信均发布自身事件，供其他模块自主订阅。示例见[定向发送与自身事件](communication.md#定向发送与自身事件)。

模块可以导入其直接前置模块的公开类型、纯方法和事件常量，
但不能用共享模块访问所属模块的单例服务、缓存或可变运行时状态。携带业务数据的模型实例通过事件交付。

模块通信统一通过 `alira.kernel.comlink.bus` 发布，context 显式使用 `ReqRespDTO` 或 `NotificationDTO`。
业务请求参数和结果分别放入 `request`、`result`，通知数据放入 `data`；处理器不能用响应替换整个 context。
请求读写、结果读写、发布方式和插件观察规则见[通信接口](communication.md#统一事件模型)。

事件名建议采用 `<module>.<domain>.<action>`。事件数据约定至少说明：

- 生产者、消费者，以及事件代表通知还是请求。
- payload 类型、必填字段、回复类型与关联方式。
- 失败、超时、取消和重复请求的语义。
- 消费者必须完成的副作用，及其完成确认方式。

等待得到的 event 是同一个可变事件对象，不是独立快照。处理器负责事件接口约定允许的变更；
等待者只消费结果，不修改 event 或 payload。`frozen=True` 数据类也不会冻结字段中的列表和字典，
不能据此推断嵌套内容不可变。

先使用 Apixis 的等待、事件关联和图执行能力，不自行复制调度器或另建一套事件总线。
对业务协议的补充应留在拥有该协议的模块，而不是塞入通用中间件参数。

## 边界字段校验

`alira.utils.validate_typed_dict_fields(data, schema, *, non_empty=False) -> None`
适用于数据进入模块边界时检查必填字段；内部已满足该字段校验约定时不重复检查。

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

- 模块入口定义生命周期类；业务导入、订阅、资源创建和启动参数分发统一在异步 `startup()` 中完成。
- 名称、版本、Python 包依赖和模块前置依赖分别声明，管理命令能读取 `module.yaml`。
- `shutdown()` 能清理部分初始化状态，注销处理器并等待模块自己的任务和连接结束。
- 公共模型和事件接口约定归属于提供方模块，运行时业务数据通过事件传递。
- 等待使用正确的注册时机、关联方式和完成语义，并明确超时不自动取消已交付业务。
- 测试验证模块对外契约，不重复测试 Apixis 或 MyLLM 内部实现。

实现依据：[骨架生成](../../src/alira/kernel/module/sources/scaffold.py)、
[全局公共接口](../../src/alira/shared/__init__.py)、[配置](../../src/alira/shared/application/config.py)、
[层级检查](../../tests/test_package_exports.py)。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
| 启动钩子 | 模块类的异步 `startup`；获取资源并直接处理启动参数。 |
| 模块发现 | 校验所选模块及其前置模块的元数据，挂接 Python 导入路径、导入模块入口并创建模块实例；不执行启动钩子。 |
