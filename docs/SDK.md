# OPTHarness Harness SDK

开发 SDK 接收 Composer 生成的 YAML 或手写的同格式配置。它按[公共注册表](../src/optharness/registry/registry.json)校验组件，在当前进程执行通用任务，在临时 Docker 容器内执行仓库任务。调用方提供任务文本和模型。SDK 不读取评测答案，也不启动实验调度与官方评分。

## 安装和离线验证

需要 Python 3.10 或更高版本。从源码目录执行 `python -m pip install .`，也可在其他项目中安装构建好的 wheel。

```bash
python -m pip install /path/to/optharness-0.2.1-py3-none-any.whl
```

将 [direct.yaml](../tests/fixtures/harnesses/direct.yaml) 复制到调用项目，或使用自己的 YAML。以下例子使用内置离线模型验证安装。

```python
from optharness.sdk import Harness, list_components

print(list_components().keys())
harness = Harness.from_yaml("direct.yaml", model="local-heuristic")
result = harness.run("What is the capital of France?")
assert result.answer == "Paris", result.error
print(result.to_dict())
```

同一实例可多次运行。每次通用任务调用默认创建独立的内存数据库。需要跨任务复用记忆或注入工具时，可在 `with Store("sessions.db") as store:` 中调用 `harness.run(task, store=store)`，由调用方负责关闭 Store。记忆机制是否启用由 YAML 决定。

## 为单个 Harness 导出独立 SDK

在项目环境中对每份 YAML 分别导出 wheel。Builder 校验 YAML 并生成固定配置的 SDK，不会启动 Harness Runtime。每个包包含该配置及其运行所需代码，使用独立的 Python 包名，可与其他导出的 Harness 一起安装。调用方执行 `Harness.run()` 时，SDK 才加载对应 Runtime。

```bash
optharness export --yaml tests/fixtures/harnesses/direct.yaml \
  --name customer_support_harness --version 1.0.0 --output dist/sdk
python -m pip install dist/sdk/customer_support_harness-1.0.0-py3-none-any.whl
```

在调用项目中按包名导入并提供模型。配置无需在调用项目中另行提供。

```python
from customer_support_harness import Harness

harness = Harness(model="local-heuristic")
result = harness.run("What is the capital of France?")
print(result.answer)
```

另一份 YAML 可使用不同包名导出，例如 `coding_harness`。仓库运行时的 SDK 仍需要本机 Node.js、Docker 和包含 Git checkout 的本地镜像，详见下文。

\n## 在仓库任务中取得补丁

使用 [repository.yaml](../tests/fixtures/harnesses/repository.yaml) 或 Composer 生成的 `runtime: repository-v1` 配置。旧版 `workbuddy-v1` YAML 仍可读取。该运行环境需要 Node.js 22+ 和 Docker，推荐 Linux 或 WSL2。传入已存在于本地的可信镜像，镜像的 `/workspace` 必须是有 HEAD 提交的干净 Git 仓库。镜像还需提供 Git、Python、shell、timeout、sleep 和任务所需的测试依赖。

```python
import os
from pathlib import Path
from optharness.sdk import Harness, OpenAICompatibleClient

client = OpenAICompatibleClient(
    base_url=os.environ["OPTHARNESS_BASE_URL"],
    api_key=os.environ["MODEL_API_KEY"],
    model=os.environ["OPTHARNESS_TARGET_MODEL"],
    max_tokens=8192,
)
harness = Harness.from_yaml("repository.yaml", model=client)
result = harness.run("修复空输入处理并运行相关测试", image="my-repo:dev", difficulty="medium")
if result.error:
    raise RuntimeError(result.error)
print(result.details.get("verification"))
Path("changes.patch").write_text(result.patch or "", encoding="utf-8")
```

SDK 创建禁用网络的临时容器，在返回前读取 Git 补丁，随后移除容器。不会挂载或直接修改调用方的工作目录。模型请求在宿主机发出，工具观察和仓库内容可能发送给配置的模型服务。请选用允许处理该项目内容的服务。

## 接口约定

| 接口 | 行为 |
| --- | --- |
| `list_components()` | 返回注册表副本，通用组件在 `general`，仓库组件在 `repository.mechanisms`，预设在 `repository.presets` |
| `Harness.from_yaml(path, model=...)` | 接受文件路径和模型名或模型客户端，加载时校验机制、参数和约束 |
| `harness.run(task, *, image=None, difficulty=None, store=None)` | 同步返回 `HarnessResult`。仓库模式需要 image，可传 easy、medium、hard。通用模式可传 Store |
| `result.to_dict()` | 返回包括 answer、termination_reason、error、usage、steps、tool_calls、details、patch 在内的字典 |

配置错误、容器启动失败等异常由调用方捕获。执行完成后应检查 `result.error` 和 `result.termination_reason`。仓库的内部验证见 `result.details["verification"]`，执行结束并不保证所有检查通过。通用任务的 `patch` 为 None。两个运行环境共用注册表和调用接口，组件仍受各自执行环境约束。

## 组件行为与验证

通用 Python 组件使用 [assembly.py](../src/optharness/runtime/assembly.py) 中的工厂映射。仓库组件由 [Builder](../src/optharness/builder/repository.mjs) 按注册表的 `implementation` 解析。YAML 只能选择已注册的 ID。执行策略共享 ReAct 的动作循环，各自定义阶段、工具、失败反馈、修复和候选选择。具体入口见 [执行策略目录](../src/optharness/components/execution/index.mjs)、[规划](../src/optharness/components/planning/planning.mjs)、[记忆](../src/optharness/components/memory/memory.mjs)、[停止策略](../src/optharness/components/stopping/stopping.mjs)和[重组](../src/optharness/runtime/node/recompose.mjs)。

仓库任务可以查看以下字段。

```python
verification = result.details.get("verification") or {}
print(verification.get("status"), verification.get("stopAllowed"))
print(verification.get("skill"))
```

* `natural` 接受首次提交并记录验证结果。`verified` 要求至少一条有效检查或审查结果。需要手动登记检查且尚未登记时，执行器会提醒一次。仍无证据时返回 `verification_missing`。检查运行后失败也是有效证据，是否通过请看 `status`。
* `cases_covered` 检查每个用例 ID 是否已登记。达到工具预算后允许收尾，仍可通过 `stopAllowed` 查看覆盖要求是否满足。
* [Skill 组件](../src/optharness/components/skills/index.mjs) 将 Markdown 指导与工具调用、验证记录相结合，首次观察到修改后可提醒一次。结果中的 `observed` 和 `missing` 描述执行器能观察到的证据，例如修改前的文件读取或调用方搜索。未观察到证据不等于任务失败。复杂脚本、未记录的操作和语义正确性不能仅靠这些信号判断。Skill 提醒不改变官方评分，`skill: none` 关闭此功能。
* `iterative` 最多运行三轮，不能和旧版 `recompose` 或 `repair_once` 同时启用。重组失败时继续使用原配置，验证器和验收清单保持冻结。
