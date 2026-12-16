# RC4 故障排查与恢复

所有产品命令默认输出一个 JSON 对象。错误形状：

```json
{
  "ok": false,
  "error": {
    "code": "INVALID_CONFIG",
    "message": "...",
    "detail": {},
    "remedy": ["可执行修复建议"],
    "exit_code": 7
  }
}
```

## 退出码

| 码 | 含义 | 首要动作 |
|---:|---|---|
| 0 | 成功 | 检查结果字段 |
| 1 | 旧 `selftest` 检查失败 | 看 `result.checks` |
| 2 | 旧策略违规 | 不要绕过策略 |
| 3 | 旧沙箱不可达 | `doctor --deep` |
| 4 | 操作/评分/收尾失败 | 看 journal、batch job 和 stderr tail |
| 5 | 会话/运行/产物不存在 | `status` 后确认 id |
| 6 | 旧预算超限 | 检查策略和审计 |
| 7 | 参数或配置无效 | 按 `remedy` 修正 |
| 8 | 安全检查/篡改失败 | 停止并保留证据 |
| 9 | 已交卷 | 无需重复提交 |
| 10 | 封存产物被篡改 | 停止评分，保留证据 |
| 11 | 锁占用/重复运行 | `status`，确认后清 stale lock |
| 13 | 需要显式确认 | 补 `--execute`/`--apply` 和原因 |
| 15 | 控制面/依赖不可用 | `doctor --deep` |
| 130 | 中断 | 先 `status`/`recover` 再重试 |

## 常见症状

### `demo` 提示输出目录已存在

这是幂等保护。重复调用已完成目录会返回旧结果；不完整目录不会覆盖。

```powershell
powershell -NoProfile -File scripts\examctl.ps1 demo --output "reports/rc4/demo-new" --json
```

### PowerShell 提示脚本被执行策略阻止

先运行 `Get-ExecutionPolicy -List` 查看来源。优先在当前终端使用 `Set-ExecutionPolicy -Scope Process -ExecutionPolicy RemoteSigned`，不要修改用户或机器全局策略，也不要把 `Bypass` 当作默认要求。

### `doctor` 报 Python/Node/WSL/Docker 缺失

- 免费模拟只需要 Python 3.11+（产品层使用标准库 `tomllib`）。
- 真实沙箱需要 WSL2 + Docker。
- 真实考生页面需要 DSH runtime 和 Node。
- 不要修改全局 PATH；使用项目 `.venv` 或当前会话环境变量。

### `doctor` 报策略或 server 配置失败

不要通过改 `default_action`、`allowed_host_paths`、`no_new_privileges` 或关闭探针来“修复”。恢复 RC3/RC4 配置后再运行。

### `run --config ...` 只返回 dry-run

真实模式故意要求显式 `--execute`。先检查 dry-run 的 command、资源评估和 session id，再由操作者授权。

### `ALREADY_RUNNING` / 锁占用

```powershell
powershell -NoProfile -File scripts\examctl.ps1 status --run-id <id> --json
powershell -NoProfile -File scripts\examctl.ps1 recover --run-id <id> --json
```

确认锁 owner 进程已死亡后：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 recover --run-id <id> --clear-stale-lock --apply --json
```

### `teardown` 失败但进程已停止

这是 fail-closed 行为。失败场次的考生 home 和答卷会被保留。查看 `state/batch/job.json` 的 `failures`，修复对应步骤后重新运行 `recover`/`stop`；不要手工删除答卷。

### 归档报 `authoritative_secret_shape`

权威答案含 secret 形态，归档拒绝改写答案。保留原产物，联系所有者决定脱敏/吊销/重新导出；不要直接编辑 `frozen/`。

### 评分报 `SUBMISSION_TAMPERED`

停止评分。比对 `submission.json`、`submission.sha256` 和 `frozen/`，保留证据。不要用 draft 替代。

### 模型选择需要人工

自动选择只操作模型选择器，不发送提示词。若页面结构变化或模型名不匹配，`prepare-candidate-browser.ps1` 会输出 `MODEL_SELECTION_WARNING` 并打开正常浏览器；请在考生页面手动选择，不要把凭据发到聊天里。

### 考生一直优化但不交卷

使用 `watch`。提醒会写入 journal；截止时按 `deadline_policy=seal_partial` 自动封存当前草稿。若需人工提前收卷，使用 `stop --execute --reason`。

### PowerShell 5.1 中文脚本解析失败

含中文的 `.ps1` 必须是 UTF-8 **with BOM**。JSON/TOML/package.json 必须无 BOM。不要用 GBK 往返编辑。

### 旧命令 `status --session` 行为异常

RC4 保留旧命令。使用：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 status --session <id> --json
```

不要用无 `--session` 的 RC4 运行状态替代单场沙箱状态。

## 收集诊断信息

只收集路径、退出码、规则和命中数量，不收集密钥值：

```powershell
powershell -NoProfile -File scripts\examctl.ps1 doctor --deep --json
powershell -NoProfile -File scripts\examctl.ps1 status --run-id <id> --json
powershell -NoProfile -File scripts\examctl.ps1 recover --run-id <id> --json
```

必要时附 `state/batch/job.json`、运行 journal 和脱敏后的日志。不要贴完整带 token URL、`.credentials.yaml`、浏览器 profile 或答案钥匙。
