# 通信实现与所有权

[返回框架开发](README.md)

本文说明 Alira 通信门面与 Apixis 的职责分工。公开调用参数、示例和完成语义集中在[模块通信接口](../modules/communication.md)。

## 通信所有权

[`ComlinkBus`](../../src/alira/kernel/comlink/bus.py)由内核拥有，为发布自动添加调用模块的事件前缀，为订阅按 `module` 添加事件来源模块前缀并以调用模块名分组。源码归属通过调用帧源码与 `ModuleMetadataManager.find` 查找的模块元数据清单确定，不依赖调用者传入或模块生命周期。发布方法在创建上游协程前解析源码归属，延迟执行和 `create_task` 不改变发布方。没有第二套事件队列或调度器，元数据查询仍直接使用 Apixis。构造多个通信门面实例不会产生互相隔离的 bus。内核启动共享 Apixis 事件核心后模块再订阅；模块先关闭任务和订阅，内核最后停止并关闭 Apixis 事件核心。

模块元数据清单和源码归属索引统一由 [`ModuleMetadataManager`](module-management.md#元数据所有权) 持有。源码查询命中目录前缀后不访问文件系统，模块不支持嵌套。定向卸载成功后，内核使本批已注销模块的运行元数据快照失效，后续查询可读取新声明。

[定向发送与自身事件](../modules/communication.md#定向发送与自身事件)约束业务契约。总线按发布方的源码归属补齐前缀，不持有业务依赖图。

订阅分组、事件等待、前台事件处理完成及取消边界统一见[通信接口](../modules/communication.md)。

## 方法扩展点

[`method_comlink`](../../src/alira/kernel/comlink/decorator.py)在装饰时通过 `ModuleMetadataManager.find` 将应用装饰器的源码文件匹配到所属 `module.yaml` 模块元数据清单，自动绑定 `<name>.<extension_name>` 事件名。源码归属取自装饰器被应用时的调用帧（`sys._getframe(1).f_code.co_filename`），因此是在 `@method_comlink(...)` 那一行所在模块，与被装饰函数的定义位置无关。在 A 模块中装饰从 B 模块导入的函数，事件的源码归属为 A，之后由谁调用不改变源码归属。绑定只执行一次，不读取模块安装或加载状态。找不到有效模块元数据清单时立即抛出 `ModuleLoadError`。装饰不需要模块实例、发现流程或 Apixis 事件核心。

装饰器发布 entry/exit WORKFLOW 事件，`ComlinkData` 承载 args、kwargs、returns 和拒绝执行标志。entry 可替换调用参数或跳过函数，exit 可替换结果；异常事件记录日志，业务结果仍按返回载荷处理。`None` 事件会退回原载荷；真正抛出的 TimeoutError 不在 `_completed_data` 中捕获。不能把这些扩展点视为自动回滚的事务。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| 通信门面 | `ComlinkBus` 提供的 Alira 通信接口，在 Apixis 上补充事件前缀和源码归属，不拥有第二套事件调度器。 |
| 源码归属 | 源码文件所属的 Alira 模块，由其祖先目录中的 `module.yaml` 确定；与之后由谁调用该代码无关。 |
| 模块元数据清单 | `module.yaml`；由模块作者维护，描述模块名称、版本、依赖及作者等信息。 |
