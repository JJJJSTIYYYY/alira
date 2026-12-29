# hotreload 模块

hotreload 在本机提供模块控制服务。它可以启动新模块、重载已运行的模块、显式停用模块，并根据最新声明自动恢复后置模块。规范模块名为 `hotreload`，启动别名为 `reload`。

## 两个终端操作同一个进程

在空目录中创建示例模块，登记部署后启动热重载主进程。保持第一个终端运行。

```bash
alira init ./demo
alira add hotreload ./demo
alira run hotreload
```

在同一用户、同一份 Alira 安装的第二个终端中执行以下命令。两边的工作目录可以不同。

```bash
alira run 'hotreload demo'
# 修改 demo 的源码或 module.yaml，然后重载
alira run 'reload demo'
alira run 'hotreload demo --unload'
alira run 'reload --status'
alira run 'hotreload demo'
```

每次转发完成后，第二个终端都会输出一行 JSON 并退出。查看 `pid` 和 `instance` 可确认请求由同一个主进程处理。首次启动 demo 后它出现在 `started`，再次重载后它出现在 `unloaded` 和 `restored`。如果 `failed` 非空，客户端仍输出结果，并以非零状态退出。收到异常或等待超时时，先用 `alira run 'reload --status'` 核对运行状态。

- 一次请求多个模块可以用 `alira run 'hotreload demo worker'`。没有引号的 `alira run hotreload demo` 会启动一个新应用并选择两个模块，适合首次启动时一同运行。
- 未找到主进程时，`alira run hotreload` 会启动服务。`alira run 'hotreload demo'` 会启动服务并异步处理首批目标，结果输出在主进程终端。首批目标失败时服务仍可接收修正后的请求。`--status` 和 `--unload` 只操作已有主进程。
- 已有主进程时，单独执行 `alira run hotreload` 相当于查询状态。客户端在本地部署预检前完成转发，外层 `run` 参数只影响本地应用启动。主进程使用常规部署规则准备目标的依赖。
- 可以直接点名内置模块或已登记的外部模块。新的外部仓库要先用 `alira add ./demo` 登记。若主进程停止期间修改了已部署模块的版本，冷启动仍须通过全局部署预检，可先执行 `alira add demo`。
- 在第一个终端按 Ctrl+C 关闭主进程。下次启动时会重新选主，待恢复记录只保留到本次服务关闭。

## 端口注册表

默认使用 `127.0.0.1` 上的 17460 至 17469 端口。可在[部署配置文件或用户配置文件](../../../../docs/guides/system-files.md)设置 `HOTRELOAD.ports`。部署配置优先，列表包含 1 到 32 个整数端口。重复端口只计一次，列表顺序不影响选择。

```yaml
HOTRELOAD:
  ports: [17480, 17481, 17482]
```

客户端并发探测所有候选端口。一旦确认某条连接上的服务属于当前部署，客户端就通过该连接提交一次命令，取消其余探测，无需等待其他端口响应。

找不到服务时，取得选主锁的进程随机打乱候选端口的顺序，逐个尝试监听，跳过已占用的端口。端口全部被占用时，换用可用的端口列表并重试。修改列表前先停止原主进程，避免客户端无法找到仍在运行的服务。

## 在独立应用中使用

独立应用也可以启动 hotreload 并直接通过进程内事件提交请求。先按上例登记模块，确保没有其他主进程占用该部署。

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

## 进程内接口

- `await unload_modules("A", "D")` 显式停用 A 和 D，并级联卸载它们运行中的直接与间接后置模块。保留部署记录、源码、已安装 Python 包和用于恢复的卸载快照。对已处于待恢复状态的模块再次调用此接口会将它改为显式停用。
- `await reload_modules("A")` 可首次启动、重载或重新启用 A。服务先检查最新声明和部署依赖，确认可用后关闭受影响的实例。它会重新检查全部待恢复模块的前置条件，用原启动参数恢复符合条件的模块。首次启动的模块使用默认启动参数。
- `await module_status()` 查询当前运行、显式停用及待恢复的模块。三个接口均从 `alira.modules.hotreload.src.shared` 导入。

卸载和重载至少需要一个目标。已注册模块可用规范名或当前别名。已卸载的模块建议使用规范名，重载时也会查找最新声明中的别名。控制服务拒绝会卸载自身的请求。恢复记录仅在本次控制服务运行期间保留。直接调用内核 `module_manager.unload()` 时，调用方自行保存返回的快照。

假设 B 依赖 A，C 依赖 B。卸载 A 后 B、C 待恢复。此时显式停用 B，再重载 A，C 仍要等到 B 被重新启用。如果 C 更新后不再依赖 B，后续重载请求会按 C 的新声明重新判断。

等待期间，仅导入或发现 B 会保留它的停用记录和原启动参数。直接通过内核启动 B 成功后，服务在下次请求时清除 B 的旧记录。若已移除 B、C 的部署记录，且 C 仍依赖停用的 B，重载 A 不会重新登记它们。部署记录中仍然存在的模块必须满足常规部署检查。

## 确认结果与处理失败

进程内接口返回 `HotreloadResult`。各字段均为规范模块名的 `frozenset[str]`。CLI 中对应字段为排序后的 JSON 数组。

| 字段 | 含义 |
| --- | --- |
| `unloaded` | 本次实际注销的模块，含级联卸载的后置模块 |
| `restored` | 本次从卸载快照成功启动的模块 |
| `started` | 本次新启动且没有卸载快照的模块，含新增前置模块 |
| `loaded` | 管理事务结束时正在运行的所有模块 |
| `pending` | 仍有恢复意图且尚未启动的模块 |
| `disabled` | 仍被显式停用的模块 |
| `failed` | 本次未成功启动的目标，包括首次启动受阻、钩子失败或因前置启动失败而被跳过的目标。已有快照的失败目标保留在 `pending` 中，全新目标需点名重试 |

请求以 `hotreload.modules.change` 发布。前台处理器提交独立任务，辅助函数继续等待其结果。控制服务尚未注册时抛出 `ModuleNotLoadedError`。取消调用方的等待不会撤销已接收的操作。控制服务关闭时会取消尚在排队的任务。

模块管理事务将一次请求中的多个管理操作串行化。声明预检失败会保留已有运行实例。预检可以更新部署记录和依赖锁，关闭失败时这些变更仍然有效。关闭钩子失败时内核保留注册及包引用，可用相同目标重试。已经完成的卸载无法自动回滚到旧代码。如果声明或来源目录在预检后变化，服务会在导入前中止本次恢复。此类错误以及部署或导入失败会向调用方抛出异常，修复后可用原规范名重试。普通启动异常由内核隔离，检查结果中的 `failed` 和 `pending`。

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

- **主进程**是当前部署中持有选主锁、监听回环端口并管理模块的进程。
- **卸载快照**保存原模块声明、来源、启动参数和是否成功启动过，不持有旧模块实例。
- **显式停用**记录用户要求保持卸载的模块，直到再次请求启用。
- **待恢复**表示 hotreload 保留重启意图，后续重载时会重新检查启动条件。
