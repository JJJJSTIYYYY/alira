# hotreload 模块

在一个已启动的 Alira 进程中卸载或重载模块，并按最新前置依赖自动恢复受影响的后置模块。控制服务的规范名为 `hotreload`，启动别名为 `reload`。控制请求通过当前进程的 Apixis 事件传递，另开一个 CLI 进程不会向已有进程发送请求。

## 在独立应用中使用

使用同一个 Python 环境和 Alira 安装。已有可用模块时，把示例里的 `demo` 换成它的规范名。也可以在空目录创建示例模块并登记部署。

```bash
alira init ./demo
alira add hotreload ./demo
```

将下列程序保存为 `control.py`，运行 `python control.py`。

```python
import asyncio

from alira.kernel import auto_init, module_manager
from alira.kernel.initialize import initialize
from alira.modules.hotreload.src.shared import reload_modules, unload_modules


async def main():
    initialize()
    try:
        await auto_init.start()
        await module_manager.run("hotreload", "demo")
        stopped = await unload_modules("demo")
        print("本次卸载", stopped.unloaded)
        # 可以在两次请求之间更新 demo 的入口、业务源码或 module.yaml。
        result = await reload_modules("demo")
        print("已恢复", result.restored, "待恢复", result.pending)
        if "demo" not in result.restored:
            raise RuntimeError(f"demo 未启动，启动失败或被跳过的模块为 {result.failed}")
    finally:
        await auto_init.stop()


if __name__ == "__main__":
    asyncio.run(main())
```

业务模块导入这些接口前，必须在自身 `module.yaml` 的 `required_modules` 中直接声明 `hotreload`。使用独立控制任务调用。不要在生命周期钩子、持有管理事务的任务或等待卸载的模块处理器中调用并等待完成，否则可能与管理锁或处理器注销互相等待。公开辅助函数会拒绝从仍然活跃的前台事件链中等待控制操作。

## 两种操作

- `await unload_modules("A", "D")` 显式停用 A 和 D，并级联卸载它们运行中的直接与间接后置模块。保留部署记录、源码、已安装 Python 包和用于恢复的卸载快照。对已处于待恢复状态的模块再次调用此接口会将它改为显式停用。
- `await reload_modules("A")` 可直接重载正在运行的 A，也可重新启用由本服务停用的 A。请求先校验待重载模块的最新声明，再卸载本次受影响的运行实例。服务重新检查全部待恢复模块的前置条件，复用 `add` 更新有版本变化的声明、登记新增前置模块，并用 `run(..., protect_running=True)` 及保存的启动参数启动符合条件的模块。

两个接口至少需要一个目标。已注册模块可用规范名或当前别名，已经卸载的模块使用规范名。控制服务拒绝会卸载自身的请求。恢复记录仅在本次控制服务运行期间保留。直接调用内核 `module_manager.unload()` 时，调用方自行保存返回的快照。

假设 B 依赖 A，C 依赖 B。卸载 A 后 B、C 待恢复。此时显式停用 B，再重载 A，C 仍要等到 B 被重新启用。如果 C 更新后不再依赖 B，后续重载请求会按 C 的新声明重新判断。

等待期间，仅导入或发现 B 会保留它的停用记录和原启动参数。直接通过内核启动 B 成功后，服务在下次请求时清除 B 的旧记录。若已移除 B、C 的部署记录，且 C 仍依赖停用的 B，重载 A 不会重新登记它们。部署记录中仍然存在的模块必须满足常规部署检查。

## 确认结果与处理失败

两个接口返回 `HotreloadResult`。各字段均为规范模块名的 `frozenset[str]`。

| 字段 | 含义 |
| --- | --- |
| `unloaded` | 本次实际注销的模块，含级联卸载的后置模块 |
| `restored` | 本次从卸载快照成功启动的模块。新发现的前置模块可通过 `module_manager.loaded` 查看 |
| `pending` | 仍有恢复意图且尚未启动的模块 |
| `disabled` | 仍被显式停用的模块 |
| `failed` | 本次尝试启动却未成功的恢复目标，含因前置模块启动失败被跳过的模块。这些模块也保留在 `pending` 中 |

请求以 `hotreload.modules.change` 发布。前台处理器提交独立任务，辅助函数继续等待其结果。控制服务尚未注册时抛出 `ModuleNotLoadedError`。取消调用方的等待不会撤销已接收的操作。控制服务关闭时会取消尚在排队的任务。

模块管理事务将一次请求中的多个管理操作串行化。声明预检失败会保留已有运行实例。关闭钩子失败时内核保留注册及包引用，可用相同目标重试。已经完成的卸载无法自动回滚到旧代码。如果声明或来源目录在预检后变化，服务会在导入前中止本次恢复。此类错误以及部署或导入失败会向调用方抛出异常，修复后可用原规范名重试。普通启动异常由内核隔离，检查结果中的 `failed` 和 `pending`。

升级共享依赖、原生扩展或仍被其他代码引用的类型时，进程可能仍有旧对象。需要可靠切换全部实现时重启进程。详见[导入清理与恢复边界](../../../../docs/development/hotreload-readiness.md)。

## 订阅版本升级

之前成功运行过的模块恢复成功，并且版本按 PEP 440 严格升高时，服务在管理事务结束后发布 `hotreload.module.upgraded`。一次升级对应一条 `NotificationDTO(data=ModuleUpgraded(...))`。同版本重启和降级不发送升级通知。控制请求等待通知入队，不等待订阅者处理完成。

下面是订阅通知的业务模块入口。该模块的 `required_modules` 应包含 `hotreload`。

```python
from alira.kernel import BaseModule
from alira.kernel.comlink import ApixEvent, bus
from alira.modules.hotreload.src.shared import HOTRELOAD_UPGRADED, ModuleUpgraded


class Listener(BaseModule):
    async def startup(self):
        @bus.subscribe(HOTRELOAD_UPGRADED, module="hotreload")
        async def on_upgrade(event: ApixEvent) -> None:
            change: ModuleUpgraded = event.context.data
            print(change.name, change.previous_version, change.version)

    async def shutdown(self):
        await bus.aunsubscribe("on_upgrade")
```

## 术语

- **卸载快照**保存原模块声明、来源、启动参数和是否成功启动过，不持有旧模块实例。
- **显式停用**记录用户要求保持卸载的模块，直到再次请求启用。
- **待恢复**表示 hotreload 保留重启意图，后续重载时会重新检查启动条件。
