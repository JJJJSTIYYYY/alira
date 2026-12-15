# 运行与通信

[返回框架开发](README.md)

## 内核服务顺序

[`initialize.py`](../../src/alira/kernel/initialize.py)按 Logger、Computer、ComlinkBus、ResourceCleaner、ModuleManager 的顺序登记服务。注册按对象身份去重；`lifespan()` 启动后在 `finally` 中逆序关闭。计算进程在模块与事件总线关闭期间保持可用，随后由 Computer.stop 等待已提交计算并回收全部子进程，最后停止日志。

[AutoInit](../../src/alira/kernel/lifespan/auto_init.py)按注册顺序等待每个服务就绪，启动错误立即记录并传播。退出会消费注册列表，包括启动失败或尚未尝试启动的服务；普通清理错误记录后继续关闭剩余服务。服务被移出列表后不自动重试，整个 registry 只支持一次启动。

[CLI application](../../src/alira/cli/application.py)在应用模式安装 SIGTERM 处理器，将信号转换成结束等待的 Event；上下文退出后移除处理器。SIGTERM 不直接取消正在执行的模块启动；仍须等待 `load()` 返回后进入结束等待与清理。Ctrl+C / asyncio 取消最终按 CLI 的取消路径退出。

## 模块启动和清理

[ModuleRuntime](../../src/alira/kernel/module/runtime/lifecycle.py)只消费预先校验的图，不负责安装依赖。TopologicalSorter 决定可启动节点；无依赖关系的就绪节点创建并发任务，有依赖关系的模块须等所有前置模块成功加入 `loaded`。

`startup()` 的普通异常立即日志化。失败模块清理部分资源，只跳过后继依赖方，其他分支继续；失败不自动使 CLI 退出。导入依赖错误会补充同步提示，但声明入口导入错误发生在 runtime 之外。`ModuleManager.load()` 在操作锁内执行，hook 不应重新进入需要该锁的管理方法。

启动顺序在启动任务开始时记录。退出按逆序逐个调用 `shutdown()`；由于依赖方仅在前置方成功之后启动，逆序满足依赖关闭顺序。失败启动不留待全局 stop 重复清理。单个模块关闭用独立任务和 shield 完成，普通清理失败即时记录；当前没有热加载、单独卸载或失败清理重试。

展示计划不参与调度：汇合分支显示为 `(A -> B, C) -> D`；多次引用的非叶子子图独立展开一次，其余位置引用模块名。生成过程迭代执行，展示存储规模为 `O(V + E)`，避免长链递归或菱形路径枚举。失败显示红色 `name[x]`，未启动显示灰色。

## 通信所有权

[`ComlinkBus`](../../src/alira/kernel/comlink/bus.py)由内核拥有，为发布自动添加调用模块的事件前缀，为订阅按 `module` 添加来源前缀并以调用模块名分组。归属通过调用帧源码与 `ModuleManager.module_name_for_path` 的运行时目录匹配，不依赖调用者传入。发布方法在创建上游协程前解析归属，延迟执行和 `create_task` 不改变发布方。没有第二套事件队列或调度器，元数据查询仍直接使用 Apixis。构造多个门面实例不会产生互相隔离的 bus。内核启动共享 core 后模块再订阅；模块先关闭任务和订阅，内核最后 stop 并 close core。

源码归属由 `ModuleRegistry` 维护每实例独立的 16,384 项 LRU。相对路径先按当前工作目录转为绝对路径；命中直接返回模块名，跳过文件系统解析和目录遍历。未命中时解析符号链接并选择最内层注册目录。新增注册或更新实际源码位置时清空索引，未找到归属的异常不进入缓存。

`subscribe` 和 `unsubscribe` 不接收 group。订阅自动为显式名称或默认函数名添加调用模块前缀，
与事件来源的 `module` 参数独立。`unsubscribe()` 按调用模块名删除整组普通订阅，传局部名称时删除该模块中的单项。
`between_handlers` 中的非 None 边界也使用同模块局部名称；元数据查询和注册检查默认使用调用模块，
可显式指定其他模块进行检查。原函数不改名，元数据与事件错误记录保留完整注册名。
`expect_event` 和 `wait_event` 的临时监听继续由 Apixis 管理，事件模式和过滤模式使用显式 `module` 前缀；
集合结果的键保留完整模式名。删除模块组不会替代临时等待器的退出或取消清理。

`post_event` 等待入队，不等于处理完成；`post_and_wait` 关联本次 event_id，只等待前台处理，调用方检查事件错误栈。后台任务和处理器继续发布的事件不在该完成保证内。超时或等待方取消不撤回已入队事件，也不取消其业务副作用。

`expect_event` 先注册再进入上下文，截止时间从注册开始；`wait_event` 在协程真正运行时才注册。上下文退出、超时、完成或取消释放监听器。订阅 handler 的捕获链可在注销后继续完成，不能把注销理解为强制终止在途业务。接口参数与可运行的等待方式见[模块开发指南](../modules/README.md)。

[`method_comlink`](../../src/alira/kernel/comlink/decorator.py)在装饰时通过 `ModuleManager.module_name_for_path` 将应用装饰器的源码文件匹配到已注册模块的真实目录，自动绑定 `<BaseModule.name>.<extension_name>` 事件名。归属取自装饰器被应用时的调用帧（`sys._getframe(1).f_code.co_filename`），因此是在 `@method_comlink(...)` 那一行所在模块，与被装饰函数的定义位置无关。在 A 模块中装饰从 B 模块导入的函数，事件归属 A。嵌套目录取最内层模块，之后由谁调用不改变归属。绑定只执行一次，不扫描模块目录或读取安装状态，也不依赖固定目录和 Python 包名前缀。内核先读取选中模块的 `module.yaml` 并登记源码目录，再导入入口，因此声明入口可直接装饰函数。装饰处源码未注册时会立即抛出 `ModuleLoadError`，装饰过程不需要事件核心。

装饰器发布 entry/exit WORKFLOW 事件，`ComlinkData` 承载 args、kwargs、returns 和拒绝执行标志。entry 可替换调用参数或跳过函数，exit 可替换结果；异常事件记录日志，业务结果仍按返回载荷处理。`None` 事件会退回原载荷；真正抛出的 TimeoutError 不在 `_completed_data` 中捕获。不能把这些扩展点视为自动回滚的事务。

## 定时清理

[ResourceCleaner](../../src/alira/kernel/lifespan/resource_cleaner.py)只调度已登记的零参数回调，按快照顺序逐个执行。启动后先等待间隔再清理；`stop()` 取消并等待循环，不补最后一轮。回调异常记录后继续，回调取消传播；同步回调运行在事件循环线程，不能阻塞。

手动 `run_once()` 与后台循环不互斥，调用方负责避免重叠。该行为是通用清理器的当前边界，不等于业务缓存具有并发安全性或持久化保证。
