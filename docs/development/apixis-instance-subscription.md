# Apixis 对象订阅实现思路

> 历史设计草案，不代表当前实现。当前接口及注册、注销时机见[对象订阅](../modules/communication.md#对象订阅)。

新增 `handles`、`subscriber`、`unhandle`，保留现有 `subscribe` / `unsubscribe` 的调用方式和行为。
以下是待实现的方案，尚未修改 Apixis 运行代码。

## 目标接口

```python
from apixis import create_core, handles, subscriber, unhandle


@subscriber
class Worker:
    def __init__(self):
        self.processed = 0

    @handles("job.ready")
    async def handle(self, event):
        self.processed += 1

    @handles("job.saved")
    async def persist(self, event):
        pass


create_core()
first = Worker()
second = Worker()

unhandle(first.handle)  # 取消 first.handle 的自动订阅。
unhandle(first)         # 取消 first 剩余的自动订阅，不影响 second。
```

`handles` 只声明，`subscriber` 在初始化完成后注册，`unhandle` 按对象或绑定方法注销。
每个对象本次登记使用一个自动生成的 `uuid4().hex` 前缀，方法共用此前缀。
不读取对象变量名，不要求对象提供 `name` 或 `__name__`。

## 1. 方法标记：handles

在原函数上保存一份内部订阅声明，返回原函数：

```python
@handles("job.ready", priority=10)
async def handle(self, event):
    ...
```

声明保存事件模式及现有订阅选项，不保存实例、绑定方法或 UUID，不访问事件核心。
输入的事件和过滤列表整理为独立的元组。

不提供 `name` 和 `exist_ok` 参数：内部名字由框架生成，实际注册固定使用 `exist_ok=False`。
其他选项复用 `subscribe` 的含义。第一版每个普通异步实例方法只允许一份声明，
一份声明可以包含多个事件模式；不支持与 `staticmethod`、`classmethod`、`property` 叠加。

## 2. 类接入：subscriber

装饰类时完成两件事：

1. 整理本类有效的方法声明，保存原函数、类中的方法名和订阅配置。
2. 包装原 `__init__`，正常返回后调用内部的 `register_declared_handlers(self)`。

有效声明按 Python 实际查找方法的顺序确定。子类同名方法覆盖父类；
覆盖后未标记 `handles`，就不沿用父类订阅。同一原函数有多个方法别名时只登记一次。
直接读取类中的定义，不遍历对象属性触发其他属性计算。

初始化包装的核心逻辑：

```python
from functools import wraps


def subscriber(cls):
    original_init = cls.__init__

    @wraps(original_init)
    def init_and_subscribe(self, *args, **kwargs):
        original_init(self, *args, **kwargs)
        if type(self) is cls:
            register_declared_handlers(self)

    cls.__init__ = init_and_subscribe
    return cls
```

这里只展示时机，完整实现还需保存声明并拒绝同一类重复装饰。
`register_declared_handlers` 是框架内部函数，不要求业务作者编写初始化后回调。

每个需要自动注册的具体类都标记 `@subscriber`。父类和子类均标记时，
父类包装不提前注册，子类包装在完整初始化后执行一次。未标记的子类不自动注册，
继承父类初始化方法的子类也遵守这一约定。

自动登记属于初始化的一部分，只有 `__init__` 和全部自动登记均成功，才视为初始化成功并返回对象。
`__init__` 失败不开始登记；任何一项登记失败，都视为初始化失败：撤销本次已成功的登记，再向调用方抛出原异常。
这一完成条件不包含后续 `await obj.start()` 的异步资源启动。

## 3. 对象登记：register_declared_handlers

由当前核心的处理器注册表持有对象记录，不向业务对象添加私有运行状态。
新增两份定位关系：

| 定位关系 | 保存内容 | 用途 |
| --- | --- | --- |
| `id(obj) → 对象记录` | 对象引用、UUID、原函数到处理器记录的映射 | 按对象或方法注销 |
| `handler_name → 对象编号、原函数` | 自动登记的反向归属 | 普通注销或替换时同步清理 |

处理器记录直接引用现有注册表中的处理器，不复制派发状态。
对象记录持有对象引用，并用 `is` 确认归属，不依赖对象的自定义相等判断或哈希能力。
因此普通对象、不可哈希对象以及只允许固定属性的对象，都能使用相同机制。

注册流程：

1. 取得当前核心的注册表；若该对象仍有有效自动登记，直接结束，避免单例等场景重复注册。
2. 为有待注册方法的对象生成一次 `uuid4().hex`，建立本次登记记录。
3. 为每个方法生成内部名字 `前缀.方法名`，例如 `<uuid>.handle`。
4. 通过 `getattr(obj, method_name)` 取得绑定方法，调用现有 `subscribe` 注册。
5. 每成功一项，就将实际处理器及其对象归属写入上述定位关系。
6. 全部成功才完成初始化并返回对象；中途失败则撤销本次成功记录，以初始化失败向调用方抛出原异常。

实际注册仍是：

```python
subscribe(
    *event_names,
    name=f"{prefix}.{method_name}",
    exist_ok=False,
    **options,
)(getattr(obj, method_name))
```

## 4. 对象注销：unhandle

接口为 `unhandle(target, *, missing_ok=True)`，只操作自动登记。

| target | 定位方式 | 取消范围 |
| --- | --- | --- |
| `obj.method` | `method.__self__` 找对象，`method.__func__` 找原函数 | 指定方法对应的处理器 |
| `obj` | `id(obj)` 找对象记录，并确认记录中的对象就是它 | 该对象剩余全部自动处理器 |

每次读取 `obj.method` 都可能产生新的绑定方法对象，因此不能用 `id(obj.method)` 定位。
未绑定的 `Worker.handle` 没有指定实例，应报参数错误。

定位成功后，调用当前注册表的 `unregister_handler`。
删除前确认处理器仍是本次记录中的实例，不能删除后来替换进来的其他登记。
不存在时按 `missing_ok` 处理；一次方法注销会取消该方法声明的所有事件模式。

按对象注销只遍历它自己的处理器记录。
遍历时先固定本次待删项，避免删除过程修改正在遍历的映射。

## 5. 所有注销路径共用记录清理

在现有注册表真正删除处理器的位置，统一移除该处理器的自动登记归属：

- `unhandle`、普通按名注销、按组注销都经过同一条删除路径。
- 替换处理器时先清掉旧处理器的对象归属，不能让对象记录指向新的无关处理器。
- 一个对象的最后一项登记被移除时，同时删除对象记录，释放额外引用。
- 注册表整体清空、核心关闭时，一并清空两份定位关系。

不在每个公开注销函数中分别维护这些记录，避免路径遗漏。
自动登记成功后的归属关联与注册在同一次同步调用中完成。

全部注销后若再次显式登记，生成新 UUID，视为新的登记周期。
注销后不重跑初始化回调。
`unhandle` 只处理当前核心中属于传入对象的有效登记。

## 6. 方法引用的转换

`handles` 的 `between_handlers` 支持引用方法函数或绑定方法，不要求调用方知道 UUID：

- 当前对象的方法函数：转换为本次生成的内部名字。
- 其他对象的绑定方法：从该对象当前的有效登记中取得内部名字。
- 字符串：保留既有语义，表示普通 `subscribe` 使用的完整处理器名。

先为本对象的全部声明确定内部名字，再按引用依赖顺序注册。
不存在的引用和循环依赖报错。转换后的名字交给现有注册表处理。

`on_error` 等配置引用本类方法时，初始化后取得对应绑定方法；外部独立函数保持原样。
判断依据是类中的实际函数定义，不猜测参数是否叫 `self`。

## 7. 修改位置

新增方法声明和初始化包装的实现，与 `subscription/subscriber.py` 中的现有注册入口衔接。
对象定位关系由 `handler_registry/registry.py` 所属的注册表管理，
在 `unregister_handler`、处理器替换和 `clear` 等统一路径同步维护。
公开导出补充 `handles`、`subscriber`、`unhandle`，现有订阅与注销接口保持不变。
