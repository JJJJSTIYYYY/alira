# 常用测试命令

从仓库根目录执行，需要 Python 3.12+ 和 uv。以下命令使用 macOS/Linux 路径；部分 CLI 测试夹具依赖 POSIX 环境。
直接使用 `.venv` 的 Python，避免 `uv run` 自动同步项目锁而改动模块包版本；也可使用 `uv run --no-sync python -m pytest`。

## 框架测试

```bash
uv sync --locked --inexact
uv pip install --python .venv/bin/python setuptools 'pydantic>=2,<3'
.venv/bin/python -m pytest -q tests/cli tests/kernel tests/shared tests/utils tests/test_package_exports.py tests/test_distribution.py
```

`--inexact` 保留已安装的模块包。setuptools 用于构建测试，Pydantic 用于序列化测试。

## 全量测试

```bash
uv pip install --python .venv/bin/python -r tests/requirements.txt
.venv/bin/python -m pytest -q
```

先完成上述项目同步。依赖清单包含业务测试依赖与构建测试使用的 setuptools。CI 使用同一清单准备环境，并通过 `uv run --no-sync pytest` 执行，避免再次同步移除测试依赖。
全量测试包含业务模块和集成用例；部分外部服务用例依据环境变量跳过。

## 指定文件或用例

```bash
.venv/bin/python -m pytest -q tests/kernel/module/test_module_manager.py
.venv/bin/python -m pytest -q tests/kernel/module/test_module_manager.py -k remove
```

独立 CLI 与故障注入测试：

```bash
.venv/bin/python -m pytest -q tests/kernel/module/test_deployment_cli.py tests/kernel/module/test_isolated_commands.py
```

独立 CLI 测试在临时环境离线安装本地 wheel，内核依赖的锁定版本需已在 uv 缓存中。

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
