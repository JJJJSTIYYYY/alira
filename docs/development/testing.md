# 常用测试命令

从仓库根目录执行，需要 Python 3.12+ 和 uv。以下命令使用 macOS/Linux 路径；部分 CLI pytest 测试夹具依赖 POSIX 环境。
直接使用 `.venv` 的 Python，避免 `uv run` 自动同步项目依赖锁而改动模块包版本；也可使用 `uv run --no-sync python -m pytest`。

## 框架测试

```bash
uv sync --locked --inexact
uv pip install --python .venv/bin/python setuptools 'pydantic>=2,<3'
.venv/bin/python -m pytest -q tests/cli tests/kernel tests/shared tests/utils tests/test_package_exports.py tests/test_distribution.py
```

`--inexact` 保留已安装的模块包。setuptools 用于构建测试，Pydantic 用于序列化测试。

## 全量测试

```bash
.venv/bin/python scripts/install_test_dependencies.py
.venv/bin/python -m pytest -q
```

先完成上述项目同步。脚本从内置模块的 `module.yaml` 读取业务依赖，并安装构建测试使用的 setuptools。CI 使用同一脚本准备环境，并通过 `uv run --no-sync pytest` 执行，避免再次同步移除测试依赖。
全量测试包含业务模块和集成用例；部分外部服务用例依据环境变量跳过。

## 指定文件或用例

```bash
.venv/bin/python -m pytest -q tests/kernel/module/test_module_manager.py
.venv/bin/python -m pytest -q tests/kernel/module/test_module_manager.py -k remove
.venv/bin/python -m pytest -q tests/modules/agent/src
```

独立 CLI 与故障注入测试：

```bash
.venv/bin/python -m pytest -q tests/kernel/module/test_deployment_cli.py tests/kernel/module/test_isolated_commands.py
```

独立 CLI 测试在临时环境离线安装本地 wheel。首次运行或更换 uv 缓存目录后，先执行项目同步和上面的全量测试依赖安装脚本。项目同步下载内核依赖，脚本按已安装的版本补齐离线解析所需的索引记录。

[热重载测试](../../tests/modules/hotreload/)可单独运行。跨进程用例使用临时用户目录和外部示例模块，需要允许子进程在 `127.0.0.1` 上监听和连接 TCP 端口，并支持 SIGTERM。

```bash
.venv/bin/python -m pytest -q tests/modules/hotreload
```

模块通信测试无需通过 `ModuleManager` 登记源码归属。验证[对象订阅](../modules/communication.md#对象订阅)的导入行为时，在含有效 `module.yaml` 的目录下放置测试源码，用独立 Python 进程导入，避免测试夹具提前创建事件核心。默认的 `@bus.subscriber` 允许在创建事件核心前构造 Host。使用 `init=True` 时，构造带订阅声明的对象前须先创建 Apixis 事件核心，无需执行模块发现。

测试函数本身需要发布或订阅时，可使用 `tests/conftest.py` 的 `comlink_test_sources` pytest 测试夹具指定测试目录的模块命名空间。每个测试会隔离共享元数据管理中心的状态，测试源码所属的模块命名空间通过源码归属查询接口提供。独立模块元数据快照测试使用 `ModuleMetadataManager._new_for_tests()`，不提供热重载入口。

## 覆盖率与发行检查

```bash
.venv/bin/python -m pytest tests/cli tests/kernel tests/shared tests/utils tests/test_package_exports.py tests/test_distribution.py --cov=alira.kernel --cov=alira.cli --cov=alira.shared --cov=alira.utils --cov-report=term-missing
uv build
.venv/bin/python scripts/check_distribution.py dist/<wheel文件名>.whl
```

将占位符替换为实际 wheel 文件名。发行检查脚本校验发行名和版本元数据，源码完整性由 `tests/test_distribution.py` 检查。

## 日志基准

```bash
.venv/bin/python benchmarks/logger.py --records 20000 --rounds 6 --batch 100
```

脚本使用临时目录；参数须为正数，records 须能被 batch 整除。快速验证可用 `--records 1000 --rounds 2 --batch 100`。
比较时同时查看生产与排空耗时及各轮范围；结果不代表 fsync 持久化速度。

## 计算进程基准

```bash
.venv/bin/python benchmarks/computer.py --jobs 1200 --rounds 4 --pool-size 4
```

基准先预热全部计算工作协程，排除启动时间，再测量串行同步/异步调用、稀疏调用、并发调用、64 KiB 数据和 CPU 计算；每个返回值都会核对。输出每个任务的耗时、主进程 CPU 时间，以及单独统计的 Future、定时器分配数和任务记录本身的大小，后者不包含业务数据或进程 RSS。稀疏调用的延迟排除主动 sleep，其主进程 CPU 时间包含该阶段的后台开销。

比较前后版本时使用相同参数，交替运行多个独立进程，并同时查看中位数和范围。可将旧版 `computer.py` 保存为可导入模块，通过 `PYTHONPATH` 和 `--module` 指定该实现代码副本。进程通信、系统负载和节能调度会影响耗时；分配次数减少不等于端到端耗时按相同比例下降。

单次图片压缩对照使用 agent 的图片处理依赖，可在安装全量测试依赖后运行：

```bash
.venv/bin/python benchmarks/image_normalization.py --image docs/image/alira-icon.png --normalize-to-px 512
```

该脚本先直接压缩一次，再通过 `computer.compute` 调度相同压缩函数一次，两次写入独立临时文件，避免规范化缓存命中。只输出图片元数据及耗时，校验两份压缩结果相同，不输出图片内容。脚本直接导入 Agent 的 `src/helper/image_helper.py` 中的同步图片处理函数，避免启动子进程时加载消息模型等业务依赖。进程和常见格式读写模块的准备单独计时，使用 `Image.preinit()`，不主动初始化全部 Pillow 格式插件。业务入口使用的异步 `load_image` 同样调度该模块内的同步函数，Pillow 在实际压缩时按需加载，缓存命中不依赖 Pillow。调度与 IPC 开销取调度总耗时减去子进程内实际压缩耗时，避免将两次压缩本身的运行波动全部计入调度。

## 术语说明

| 术语 | 本文含义 |
| --- | --- |
| pytest 测试夹具 | pytest fixture，用于为测试准备和回收运行环境、临时源码或替代状态；不属于生产运行接口。 |
| 源码归属 | 源码文件所属的 Alira 模块，由其祖先目录中的 `module.yaml` 确定；与之后由谁调用该代码无关。 |
