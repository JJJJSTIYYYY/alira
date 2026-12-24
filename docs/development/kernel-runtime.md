# 内核运行与退出

[返回框架开发](README.md)

本文说明进程、内核服务和周期清理的所有权。模块依赖图调度见[模块管理实现](module-management.md#模块启动和清理)，Apixis 事件核心归属见[通信实现](communication.md)。

## 内核服务顺序

[`initialize.py`](../../src/alira/kernel/initialize.py)按 Logger、Computer、ComlinkBus、ResourceCleaner、ModuleManager 的顺序登记内核服务。内核服务登记按对象身份去重；application 调用 `initialize()` 后通过 `auto_init.start()` 启动，并负责在 `finally` 中 `stop()` 逆序关闭。计算进程在模块与事件总线关闭期间保持可用，随后由 Computer.stop 等待已提交计算并回收全部子进程，最后停止日志。

[AutoInit](../../src/alira/kernel/lifespan/auto_init.py)按注册顺序等待每个内核服务就绪；并发调用等待并复用已运行服务。启动错误立即记录并传播，首次启动失败或取消时清理已登记服务。退出会消费注册列表，包括启动失败或尚未尝试启动的内核服务；普通清理错误记录后继续关闭剩余内核服务。内核服务被移出列表后不自动重试，整个内核服务注册表只支持一次启动。

[CLI application](../../src/alira/cli/application.py)在应用模式安装 SIGTERM 处理器，将信号转换成结束等待的 Event；应用生命周期结束后移除处理器。SIGTERM 不直接取消正在执行的模块启动；仍须等待 `module_manager.run()` 返回后进入结束等待与清理。Ctrl+C / asyncio 取消最终按 CLI 的取消路径退出。

## 定时清理

[ResourceCleaner](../../src/alira/kernel/lifespan/resource_cleaner.py)只调度已登记的零参数回调，按清理回调列表快照顺序逐个执行。启动后先等待间隔再清理；`stop()` 取消并等待循环，不补最后一轮。回调异常记录后继续，回调取消传播；同步回调运行在事件循环线程，不能阻塞。

手动 `run_once()` 与后台清理循环不互斥，调用方负责避免重叠。该行为是通用清理器的当前边界，不等于业务缓存具有并发安全性或持久化保证。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 内核服务 | 由 AutoInit 登记并统一启停的应用基础设施，如 Logger、Computer 和 ComlinkBus。 |
