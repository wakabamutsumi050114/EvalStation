> 旧版 CLI 存档。首次使用请先读 [当前入口](../README.md) 和 [Agent 操作说明](../AGENTS.md)。

# RC4 快速开始

目标：让没有项目上下文的操作者或 Agent 仅凭本文件完成**诊断 → 免费演示 → 报告 → 清理**。真实考试额外需要 WSL2、Docker 和 DSH。

> Python 最低版本为 **3.11**：RC4 产品层直接使用标准库 `tomllib`。OpenSandbox server/SDK 自身支持 3.10+，不等于本项目产品 CLI 支持 3.10。

## 0. 前置条件

| 路径 | 最低要求 |
|---|---|
| 免费模拟 | Windows PowerShell 5.1+ 或 Python 3.11+；不需要 Docker/DSH/API Key |
| 真实沙箱 | WSL2 Ubuntu、Docker Desktop/Engine、项目 `.venv` |
| 真实考生页面 | DSH 0.2.2-rc.5、Node 22+、Edge/Chrome、每个 provider 的凭据 ref |

不要先把 API Key 放进 `.env` 或环境变量。RC3/RC4 要求从操作者 DSH_HOME 读取**单个 ref**，由启动器写入考生/监考隔离 home。

## 0. PowerShell 执行策略

文档示例统一使用 `powershell -NoProfile -File`，不默认要求 `ExecutionPolicy Bypass`。如果本机策略阻止本地脚本：

```powershell
Get-ExecutionPolicy -List
Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned
```

`Process` 范围只影响当前终端，不修改用户或机器全局策略。不要为了运行项目而永久放宽执行策略。

## 1. 诊断

```powershell
powershell -NoProfile -File scripts\examctl.ps1 doctor --json
```

成功标志：`ok=true`，`summary.fail=0`。`WARN` 允许存在，但真实开考前必须处理影响真实运行的项。

需要在线探测 Docker/server 时：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 doctor --deep --json
```

## 2. 零成本演示

```powershell
powershell -NoProfile -File scripts\examctl.ps1 demo --json
```

默认输出到 `reports/rc4/demo-latest/`。重复执行同一路径会返回已有结果，不覆盖文件；需要新一场时指定新目录：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 demo --output "reports/rc4/demo-02" --json
```

预期结果：

- `mode="simulation"`、`real_sandbox=false`、`security_validation=false`；
- `model_calls=0`、`api_key_used=false`；
- 正常考生得分 `1/1`，异常考生得分 `0/1`；
- 两份模拟封存产物均 `verify.ok=true`；
- 至少一条 `AUTO_CUT` 干预记录；
- 临时 `runtime/` 已删除，权威模拟答卷和报告保留。

> 这不是真实安全验证。不要把它写成“沙箱隔离通过”。

## 3. 生成与查看报告

```powershell
powershell -NoProfile -File scripts\examctl.ps1 grade --demo-report reports/rc4/demo-latest/report.json --json
powershell -NoProfile -File scripts\examctl.ps1 report --source reports/rc4/demo-latest/report.json --output reports/rc4/demo-latest/acceptance.json --json
```

打开 `reports/rc4/demo-latest/acceptance.md` 查看人读报告。

## 4. 初始化真实环境（仅在需要真实考试时）

```powershell
powershell -NoProfile -File scripts\examctl.ps1 setup --install-deps --json
powershell -NoProfile -File scripts\examctl.ps1 doctor --deep --json
```

`setup` 默认只建项目目录和示例计划；`--install-deps` 才会调用 WSL 安装脚本。默认 venv 为项目 `.venv`；旧安装的 `$HOME/.examctl-venv` 仅作为兼容回退。需要 apt 包时必须额外显式传 `--install-os-packages`。

## 5. 生成真实考试计划

```powershell
powershell -NoProfile -File scripts\examctl.ps1 plan `
  --mode real --name rc4-test --candidates 2 --duration-minutes 45 `
  --package packages/demo-task-2026 `
  --credential-ref QUEN_API_KEY --proctor-credential-ref PROCTOR_API_KEY `
  --model "DeepSeek-V4.1-Flash" --output exam-plan.json --json

powershell -NoProfile -File scripts\examctl.ps1 run --config exam-plan.json --dry-run --json
```

真实计划默认 dry-run。确认命令、资源估算和 session id 后，才由操作者明确执行：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 run --config exam-plan.json --execute --json
```

RC4 当前一个批次只支持一个 provider ref 和一个模型；不同 provider/模型请拆计划。

## 6. 截止提醒与收尾

在监督终端运行：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 watch --run-id <run-id> --json
```

`watch` 会把 30/10/5 分钟提醒和人工/自动干预写入运行 journal。截止时自动调用 teardown：未交卷场次先封存，再验卷、销毁、残留检查和归档。

手动安全停止：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 stop --run-id <run-id> --execute --reason "operator stop" --json
```

停止本地服务：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 stop --services --execute --json
```

## 7. 清理边界

- `demo` 自动删除自己新建的 `runtime/`，保留报告和模拟权威答卷。
- 真实 `stop` 只清理验证成功的场次；验卷/销毁/残留/归档失败会保留对应答卷并非零退出。
- 浏览器临时 profile 只按 `exam-browser-*` 拥有根守卫删除。
- 不自动删除历史 `state-test/`、`reports/evidence/`、`answer-keys/` 或旧答卷；这些需要所有者批准。

## 8. 预计耗时

| 操作 | 首次预计 |
|---|---|
| 诊断 | < 5 秒 |
| 免费模拟 | < 2 秒 |
| 报告生成 | < 2 秒 |
| 依赖安装 | 5–20 分钟，取决于镜像/网络 |
| 真实单考生准备 | 1–3 分钟，不含模型作答 |

实际验收耗时会记录在 RC4 验收报告中。
