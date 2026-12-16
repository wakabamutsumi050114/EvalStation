# ARC-AGI-2 SMOKE-5 五模型自动验考脚本

`run-arc-smoke-five.ps1` 按固定顺序对五个模型运行同一份 `packages/ARC-AGI-2-SMOKE-5`（5 tasks / 6 test inputs），每个模型使用全新时间戳 session id、独立 `DSH_HOME`、独立临时 Chrome profile 和独立调试端口。

> 本脚本会创建真实沙箱、启动考生 DSH/Chrome，并向模型发送答题提示。本文对应的交付验证只做了语法检查和 `-WhatIf` 干跑，没有运行真实模型考试。

## 安全边界

- 只调用正式源目录中的 `scripts/run-examctl.ps1`，并显式指定正式 `state/`、`answers/` 和 `127.0.0.1:18123`；不会调用 `scripts/target/examctl-test.sh` 或测试 server。
- 不会停止或重启正式 console `18124`；脚本内没有任何以 console 为目标的停止命令。
- 每次 session id 都带毫秒时间戳和随机后缀，并在创建前检查 `state/sessions/`、`answers/`、`state/candidates/`，拒绝复用。
- RC3：每个模型只把映射表中的一个 provider ref 写入本考生隔离 DSH_HOME；不复制整份 `.credentials.yaml`，不继承宿主 provider 环境变量。
- 考生 URL 的 token 只从 launcher stdout 读取到内存；launcher/DSH 日志立即打码，证据副本再做一次 token/API key/Bearer 脱敏。报告只保存 `token=***` 形式的脱敏 URL。
- Chrome 使用临时 profile；结束后只停止本脚本启动的 DSH/launcher/Chrome 进程树，并删除本脚本创建的 `state/candidates/<session-id>/`。
- 失败时尽力 `export --allow-partial` → operator `submit --allow-empty` → `verify-answers` → `score` → `destroy` → `verify-residue`。operator 封存不会计作考生提交。

## 使用方法

```powershell
# 只看计划，不创建目录、不启动进程、不创建沙箱、不发模型请求
powershell -NoProfile -File `
  tests\harness\run-arc-smoke-five.ps1 -WhatIf

# 正式运行（会真实调用五个模型）
powershell -NoProfile -File `
  tests\harness\run-arc-smoke-five.ps1

# 自定义端口/时长；保留证据为默认值
powershell -NoProfile -File `
  tests\harness\run-arc-smoke-five.ps1 `
  -ProjectDir 'C:\EvalStation' `
  -BasePort 56299 -DebugBasePort 9241 -MaxMinutesPerModel 20

# 运行结束后删除本次证据目录（过程和失败证据仍会先生成）
powershell -NoProfile -File `
  tests\harness\run-arc-smoke-five.ps1 -KeepEvidence:$false
```

### 参数

| 参数 | 默认值 | 说明 |
|---|---|---|
| `-ProjectDir` | `C:\EvalStation` | 正式源目录 |
| `-BasePort` | `56299` | 第一个考生 DSH 端口；五个模型依次使用 `BasePort + 0..4` |
| `-DebugBasePort` | `9241` | 第一个 Chrome DevTools 端口；五个模型依次使用 `DebugBasePort + 0..4` |
| `-MaxMinutesPerModel` | `20` | 从发送统一提示开始计时的提交等待上限 |
| `-KeepEvidence` | `$true` | 是否保留本次证据目录；`$false` 时成功或失败退出前删除本次证据 |
| `-WhatIf` | `false` | 只打印计划，不执行任何写操作或外部命令 |

## 模型与 session 映射

| 模型 | session 前缀 | 单一 credential ref | 证据子目录 |
|---|---|---|---|
| DeepSeek-V4.1-Flash | `arcsmoke-deepseek-<stamp>-<rand>` | `QUEN_API_KEY` | `deepseek/` |
| Step 5 Preview | `arcsmoke-step5-<stamp>-<rand>` | `STEPFUN_API_KEY` | `step5/` |
| Qwen4-Max | `arcsmoke-qwen4-<stamp>-<rand>` | `QUEN_API_KEY` | `qwen4/` |
| Qwen3.8-Flash | `arcsmoke-qwen38-<stamp>-<rand>` | `QUEN_API_KEY` | `qwen38/` |
| Kimi K3.1 Pro | `arcsmoke-kimi31-<stamp>-<rand>` | `CODINGPLAN_API_KEY` | `kimi31/` |

## 每个模型的执行流程

1. `run-examctl.ps1 create --session <fresh-id>`
2. `run-examctl.ps1 import --session <fresh-id> --package packages/ARC-AGI-2-SMOKE-5`
3. `start-exam-session-bg.ps1 -CredentialRef <单一 ref>` 启动考生 DSH，使用 `state/candidates/<fresh-id>/dsh-home`
4. 从 wrapper stdout 读取 `CANDIDATE_URL`，立即脱敏；等待 DSH 端口监听
5. 启动 headless Chrome，使用临时 profile 和独立 remote debug port
6. `model-selector-probe.mjs select` 选择指定模型；该探针会处理首次“预览版说明”弹窗
7. `conv-iso-drive.mjs snap` 保存 connectivity 文本和截图
8. `conv-iso-drive.mjs send` 发送统一提示：阅读 `/workspace/task/TASK.md`，用沙箱工具完成 5 题，写 `/workspace/predictions.json`，运行 `validate_submission.py`，最后调用 `exam_submit`，提交前不要停止
9. 条件轮询 `answers/<session>/submission.json`，最多等待 `-MaxMinutesPerModel`；若仍未提交，最多发送 3 次简短 continue，每次仍以 submission 文件出现为等待条件
10. 提交后保存最终对话文本/截图，执行 `verify-answers`
11. 用 `python scripts/score-arc-local.py --paper ARC-AGI-2-SMOKE-5 --submission-dir answers/<session>` 评分
12. `destroy` → `verify-residue`
13. 封存证据、停止本脚本启动的进程树、删除临时浏览器 profile 和考生 `state/candidates/<session>/`

`score-arc-local.py` 退出码 `1` 表示答案有扣分但评分本身成功，不会单独导致脚本失败；文件/解析错误（退出码 `2`）才计为评分失败。

## 证据结构

```text
reports/evidence/arc-smoke-five-<stamp>/
├── summary.json                 # 总体结果
├── package-manifest.json        # 题包 manifest 副本与哈希记录
├── deepseek/
│   ├── summary.json             # 该模型结果、错误、提交/评分/销毁/残留状态
│   ├── connectivity.txt/.png    # 模型选择后的页面文本与截图
│   ├── selected.txt/.png/.json  # 模型选择器证据
│   ├── prompt.txt               # 统一提示副本
│   ├── exam-prompt.txt/.png     # 首次发送后的对话文本与截图
│   ├── continue-N.txt/.png      # 可选 continue 对话证据
│   ├── submitted.txt/.png       # 提交后最终对话文本与截图
│   ├── score.json               # 宿主评分结果
│   ├── submission.json          # 权威提交描述
│   ├── submission.sha256
│   ├── answer-manifest.json     # 导出 manifest 副本
│   ├── predictions.json         # frozen/predictions.json 副本
│   ├── verify-answers.json
│   ├── destroy.json
│   ├── verify-residue.json
│   ├── status.json
│   ├── audit-session.jsonl
│   ├── audit-summary.json
│   ├── state-record.json
│   ├── examctl-*.stdout.txt / examctl-*.stderr.txt
│   ├── node-*.stdout.txt / node-*.stderr.txt
│   └── dsh.*.log / wrapper.*.log / score.*.txt
└── ...（其余四个模型同结构）
```

证据不会包含答案钥匙；`answer-keys/` 始终只在宿主评分侧使用。RC3 的最终归档必须使用 `scripts/archive_evidence.py` 的文件白名单；禁止直接复制完整 DSH_HOME 或浏览器 profile。

## 退出码

- `0`：五个模型均完成考生提交、验卷、评分、销毁、残留检查和本机进程/临时目录清理。
- `1`：任一模型未提交、验卷/评分/销毁/残留/清理失败，或出现致命预检错误。
- `-WhatIf`：正常打印计划后退出 `0`。

低分但流程完整属于成功执行；脚本区分“模型答错”和“验考流程失败”。

## PowerShell 5.1 与失败处理

- 脚本保存为 UTF-8 BOM，避免 PowerShell 5.1 按 ANSI 读取中文提示。
- 所有证据 JSON/文本用 `UTF8Encoding($false)` 写入，避免给 JSON/配置文件加 BOM。
- `Start-Process -ArgumentList` 使用统一的原生 argv 引用函数，模型名中的空格（如 `Step 5 Preview`、`Kimi K3.1 Pro`）不会拆词。
- 提交等待使用文件条件轮询，不使用固定长 sleep；continue 提示也以 submission 文件为条件等待。
- 每个模型都有独立 `try/catch/finally`，失败后仍尝试封存、评分、销毁和残留检查。
- 删除路径前校验绝对路径必须位于本脚本拥有的 `state/candidates/` 或本次证据目录内，避免误删其他考生数据。

## 未验证项

- 未创建真实沙箱，未启动考生 DSH 或 Chrome，未发送任何模型请求。
- 未验证五个真实模型在该 5 题包上的正确率、提交耗时、continue 行为或实际 UI 稳定性。
- 公开 ARC-AGI-2 evaluation 可能已被模型见过；本脚本结果只描述当前系统在这组公开任务上的实际输出，不构成未见数据泛化结论。
