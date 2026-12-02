# 常见问题

## 为什么每次运行都卸载并重新安装同一个包？

项目和模块分别使用 `uv.lock` 与 `modules.lock.json`。同一个包可能同时是开发工具和模块的传递依赖，
但两份锁记录了不同版本。例如，项目锁中的 `pygments==2.20.0` 由 pytest 引入，模块锁要求 `pygments==2.21.0`。

执行 `uv run alira sync` 时，外层 uv 先按项目锁切换到 `2.20.0`，随后 Alira 按模块锁安装 `2.21.0`；
下次执行重复切换。`add` 和 `run` 也可能遇到同样情况。
Alira 的 dev 保护避免 `sync`、`remove` 和 `uninstall` 清理这些包，不统一两份锁的版本。这是当前依赖管理的限制。

可以按环境需要选择处理方式：

1. **更新项目锁，对齐共享包版本。** 确认项目依赖允许该版本，再定向更新。以下以模块锁中的 `2.21.0` 为例，实际版本以当前锁为准：

   ```bash
   uv lock --upgrade-package 'pygments==2.21.0'
   uv sync --locked --inexact
   uv run alira sync
   ```

   `--inexact` 保留由 Alira 单独安装的模块包。不要为消除这条日志直接删除整个锁文件。
   后续重新解析模块依赖时仍可能产生新的版本差异，需要再次核对两边约束。

2. **跳过外层 uv 同步。** 项目和开发依赖已经安装时，可执行：

   ```bash
   uv run --no-sync alira sync
   ```

   `--no-sync` 位于 `alira` 前，属于 uv；Alira 自己的同步仍会执行。
   同样可用于 `alira add` 或 `alira run`。这不统一锁文件，项目依赖变更后仍需主动维护环境。

3. **直接使用当前虚拟环境的命令。** 激活项目虚拟环境后执行 `alira sync`，
   或在 macOS/Linux 上执行 `.venv/bin/alira sync`，也能避免外层 uv 同步。

`uv run alira run --no-sync` 中的选项控制的是 Alira，不能阻止外层 uv 切换版本。
日志中的 `--pylock` 实验性警告与版本反复切换无关。

## 为什么 `sync` 清掉了很多已安装的包？

`sync` 以已声明模块和模块锁为准；磁盘上存在源码不代表已声明启用。
空声明上执行精确同步，会清除内核与已安装 dev 依赖之外的包。先用 `add` 声明实际需要的模块。

当前 dev 保护只覆盖最近项目配置中的 `[dependency-groups].dev` 及其已安装闭包，不覆盖任意额外依赖组、
手动安装包或未声明模块的依赖，也不负责补装缺包。开发环境补齐使用：

```bash
uv sync --locked --inexact
```

包版本与模块锁不符时，`alira sync` 会按模块锁修复，可能重新切换共享包版本；先核对本页的双锁说明。

## requirements 文件嵌套包含过深怎么办？

本地 `-r` / `--requirement` 和 `-c` / `--constraint` 最多嵌套 100 层，根文件不计入层数。
超限错误会指出根文件和超限文件；将深层文件中的依赖或包含声明移至较浅层级，缩短包含链后重试。
此限制针对 requirements 文件的包含层数，不是模块依赖数量。

## 为什么有源码却报模块未声明或无法加载？

`init` 和准备源码都不声明部署。使用 `alira add <module>` 或 `alira add /absolute/path/module` 登记后再运行。
`list` 只读取安装记录中的名称和版本；源码目录存在不会使模块自动出现在列表中，也不保证入口可正常加载。
修改了源码中的声明版本后，需要重新 `add` 对应模块，不能只修改锁文件中的版本值。
模块图存在缺失依赖、版本冲突或循环时，在任何模块启动前报错。

## 为什么 `--locked` 报错，`--frozen` 却能执行？

`--locked` 要求当前声明、requirements 和源码指纹与锁一致；`--frozen` 跳过这些新鲜度检查，直接使用已有锁。
两者都不能凭空生成缺失的锁，也不是绕过运行模块图约束的选项。
需要接受输入变更时，先运行 `alira lock`，或让普通 `alira sync` 重锁；只想校验使用 `alira lock --check`。

## 另一个命令没有运行，为什么仍有 `.lock` 或 journal？

`.lock` 是长期保留的锁文件，其存在不能证明有进程持锁。竞争超时以实际文件锁和 `lock.info` 诊断为准。
journal 是中断记录；恢复不会凭记录里的 PID 仍存活而拒绝，PID 可能已经被复用。
查看[中断恢复](configuration.md#中断后的恢复)区分自动恢复、显式 `--repair` 和损坏记录。

## 容器没有回收站，如何移除模块源码？

使用 `remove --purge` 或 `uninstall` 时，回收站调用失败后会提示是否永久删除剩余源码。
只有输入 `y` 或 `Y` 才继续；其他输入、空输入和 stdin 不可用都会取消。
取消不会卸载依赖包，并恢复本次源码、声明和锁。非交互部署需要明确提供确认输入，不能假定无回收站时会自动删除。

## 为什么修改公共配置后没有生效？

公共配置从启动工作目录下的 `config.yaml` 读取，并在导入时固定。确认工作目录、YAML 映射结构和配置项拼写，再重启进程。
`ALIRA_HOME` 固定为 `~/.alira`；应用目录不从配置文件或环境变量读取。

实现依据：[依赖解析与安装](../../src/alira/kernel/module/dependencies/deployment.py)、
[启动准备](../../src/alira/kernel/module/module_manager.py)、[源码删除](../../src/alira/kernel/module/sources/archive.py)。
