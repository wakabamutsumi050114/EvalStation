> 旧版 CLI 存档。首次使用请先读 [当前入口](../README.md) 和 [Agent 操作说明](../AGENTS.md)。

# Agent 独立操作指南

优先使用 [安装向导](19-Setup.md) 和根目录 AGENTS.md。以下为旧版产品 CLI，适用于开发验收。

本指南假设 Agent **没有历史聊天上下文**。只凭仓库内容完成安装、诊断、免费演示、报告生成和清理；不要依赖个人盘符、聊天记录或未记录的默认值。

## 1. 开始前

1. 确认当前目录是项目根，且存在 `AGENTS.md`、`README.zh-CN.md`、`scripts/examctl.ps1`。
2. 读取 `AGENTS.md` 和本文件。
3. 不要初始化 Git、不要发布、不要修改全局 PATH 或主 DSH 凭据。
4. 不要输出真实密钥、token、考生对话或答案钥匙。

## 2. 选择路径

```text
用户要求“演示/验证流程/生成报告”
  -> examctl demo
  -> examctl grade --demo-report ...
  -> examctl report ...

用户要求“检查环境”
  -> examctl doctor --json
  -> 必要时 examctl doctor --deep --json

用户要求“准备一场真实考试”
  -> examctl plan --mode real ...
  -> examctl run --config ... --dry-run --json
  -> 只有用户明确授权后才加 --execute

用户要求“恢复/停止”
  -> examctl status --run-id ...
  -> examctl recover --run-id ...
  -> examctl stop --run-id ... --execute --reason ...
```

## 3. 免费演示标准动作

```powershell
powershell -NoProfile -File scripts\examctl.ps1 demo --output "reports/rc4/agent-demo" --json
```

解析 JSON 时至少检查：

- `ok == true`
- `mode == "simulation"`
- `real_sandbox == false`
- `security_validation == false`
- `model_calls == 0`
- `api_key_used == false`
- 所有 `candidates[].verify.ok == true`
- `cleanup.runtime_removed == true`

重复调用同一输出路径时，返回 `already_completed=true`，不会覆盖。需要新的独立结果时换一个输出目录。

生成报告：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 grade --demo-report reports/rc4/agent-demo/report.json --json
powershell -NoProfile -File scripts\examctl.ps1 report --source reports/rc4/agent-demo/report.json --output reports/rc4/agent-demo/acceptance.json --json
```

## 4. 真实考试计划

```powershell
powershell -NoProfile -File scripts\examctl.ps1 plan `
  --mode real --name rc4-exam --candidates 2 --duration-minutes 60 `
  --package packages/demo-task-2026 `
  --credential-ref QUEN_API_KEY --proctor-credential-ref PROCTOR_API_KEY `
  --model "DeepSeek-V4.1-Flash" --output exam-plan.json --json
```

计划校验包括：

- session id 格式、唯一性和一次性；
- 题包存在；
- 凭据只允许 ref 名称，拒绝 secret literal；
- 资源估算和提醒阈值；
- 真实批次 provider ref/模型一致性。

Dry-run：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 run --config exam-plan.json --dry-run --json
```

Agent 不得自行把 dry-run 改成 `--execute`，除非用户在当前任务中明确授权真实考试。`--start-ai-proctor` 可能触发付费模型调用，更不得默认使用。

## 5. 状态、提醒与恢复

```powershell
powershell -NoProfile -File scripts\examctl.ps1 status --run-id <id> --json
powershell -NoProfile -File scripts\examctl.ps1 watch --run-id <id> --once --json
powershell -NoProfile -File scripts\examctl.ps1 recover --run-id <id> --json
```

- `watch` 记录截止提醒和干预；截止时自动 teardown。
- `recover` 只对账证据并给出动作，不会自动重建沙箱或重复模型调用。
- `--clear-stale-lock` 只在确认锁 owner 进程已死亡时使用。
- 旧 `status --session <id>` 仍走原沙箱状态，不改变 JSON 字段。

## 6. 评分

模拟：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 grade --demo-report <report.json> --json
```

真实：

当前版本使用控制台进行 ARC 评分。准备方式见 [ARC 导入指南](15-ARC-AGI-2公开题库考试.md)。下述旧版 grade 命令仅适用于另备兼容评分器的场景。

```powershell
powershell -NoProfile -File scripts\examctl.ps1 grade --session <id> --scorer scripts/<reviewed-scorer>.py --json
```

评分前会重算 `frozen/` 文件哈希。缺卷、未封存、篡改或评分器路径越界都会拒绝。低分是有效评分结果，不等于命令失败。

## 7. 停止与清理

```powershell
powershell -NoProfile -File scripts\examctl.ps1 stop --run-id <id> --execute --reason "agent cleanup" --json
powershell -NoProfile -File scripts\examctl.ps1 stop --services --execute --json
```

安全规则：

- teardown 任一验卷/销毁/残留/归档失败时，对应答卷保留，命令非零退出；
- 只删除命令自己创建的 `exam-browser-*` profile；
- 不删除历史敏感材料、旧答卷或 `answer-keys/`；
- 不把模拟结果写成真实安全验收。

## 8. 回归测试

```powershell
python -m unittest discover -s tests/unit -v
python -m unittest discover -s tests/security -v
python -m unittest discover -s tests -p 'test_arc_agi2_package.py' -v
python scripts/build_release.py --output dist/opensandbox-exam-rc4.1.zip
```

修改 PowerShell 含中文脚本后，确认 UTF-8 BOM；JSON/TOML/package.json 保持无 BOM。修改 CLI 后同时验证旧 `selftest` 和 `status --session`。

## 9. 交接给下一个 Agent

在最终回复中给出：

- 项目根路径；
- 执行的命令与退出码；
- 新生成报告的路径；
- 真实/模拟边界；
- 未验证项和剩余风险；
- 是否需要所有者批准的历史清理。

不要只写“已完成”。不要粘贴任何真实密钥或完整带 token URL。
