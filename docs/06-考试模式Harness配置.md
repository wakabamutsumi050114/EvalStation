# 考试模式 Harness 配置（受限制的沙箱工具面）

目标（项目要求 2、6、13）：考试会话里，模型**只能**通过受限制的沙箱接口操作文件与命令；
不得直接操作沙箱管理接口、不得指定其他沙箱 ID、不得修改安全策略。

依据：内部历史审计记录（发行版未附）（55 个工具实测枚举，31 个高危）、
**「reports/考试模式工具面实测.md」（本地记录，未随包分发）（2026-12-11 真启动实测）**。

## 1. 方案：exam profile + 沙箱网关插件

| 组成 | 文件 | 作用 |
|---|---|---|
| 新 profile | `exam-profile/package.json` | 加载 `@deepseek-ai/dsh-base` + `@deepseek-ai/dsh-web-app`（考生实际使用的 Web app 面）+ `dsh-exam-gateway` 依赖 |
| 补丁层 | `exam-profile/cordis.patch.yml` | 按 id 禁用全部宿主工具插件；**并禁用 web-app 的 preset 注册表**（否则 preset 会在自己的 scope 里重新声明 pwsh/fs/web/subagent）；`approval.policy=never`；`sandbox-policy.mode=read-only` + 专用空目录；`permission.defaultPreset=exam` |
| 网关插件 | `exam-gateway/index.js` | 注册 5 个工具，全部转发给 `examctl`，**沙箱 ID 绑定在 profile 配置里**，模型无法传参覆盖 |
| 安装脚本 | `scripts/install-exam-profile.ps1` | 生成 `~/.dsh/profiles/exam/`（**附加**，不改动现有 desktop profile）；写文件一律 BOM-free |

### 网关暴露的工具（唯一工具面）

| 工具 | 映射到 | 说明 |
|---|---|---|
| `exam_exec` | `examctl exec --session <bound> -- sh -c <cmd>` | 唯一执行入口，沙箱内执行 |
| `exam_read` | `examctl cat --src <sandbox path>` | 只读沙箱文件；宿主路径不可达 |
| `exam_write` | `examctl write --dest <sandbox path>`（内容走 stdin） | 写沙箱文件 |
| `exam_status` | `examctl status` | 剩余时长/限额/已用命令数/资源用量 |
| `exam_submit` | `examctl submit` | 封存唯一权威产物（`frozen/` + `submission.json`）；重复提交返回 `ALREADY_SUBMITTED`，不覆盖 |

### 三条安全性质（在网关代码里强制，不靠配置）

1. **会话绑定**：`sessionId` 来自 profile 配置；网关不读模型参数里的任何 session 字段，
   缺配置就整体不注册工具（`exam-gateway/index.js` 的 `apply()` 直接 return）。
2. **子命令白名单**：`runExamctl()` 只接受代码里写死的 argv 形状，没有「拼一段命令交给宿主 shell」的路径。
3. **失败即失败**：examctl 非 0 或 JSON 里 `ok!=true` → 工具返回 `ok:false` + `error.code`，
   不存在"沙箱失败就在宿主重试"的分支。

## 2. 应用与验收

```powershell
# 1) 先创建该考生沙箱（考官侧）
powershell -File ...\scripts\run-examctl.ps1 create --session exam-20261211-a-01

# 2) 生成/重绑 exam profile（写 ~/.dsh/profiles/exam/，附加式，不动 desktop）
powershell -NoProfile -File ...\scripts\install-exam-profile.ps1 -SessionId exam-20261211-a-01 -Force

# 3) 用 exam profile 启动 Web 会话（旧会话保留旧工具组合，必须新开）
#    注意：不是 `dsh web`（那会启动 web profile），而是 --profile 指定 exam：
wsl -d Ubuntu -- true   # 或直接在 Windows 上：
#   <DSH 安装目录>\DeepSeek Harness.exe  配合 DSH_PROFILE=exam 已不适用；
#   推荐用 CLI 启动器：
#   dsh --profile exam --port 56299
```

> 本机 DSH 是 Desktop 打包（`app.asar`），没有全局 `dsh` 命令。实测启动方式是：
> 用安装目录的 `DeepSeek Harness.exe` + `ELECTRON_RUN_AS_NODE=1` 执行
> `...\app.asar\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js --profile exam --port 56299`。
> `tests/harness/dsh-lib.ps1` 已封装这个调用。

**验收判据（不看配置，看新会话的实际工具清单）**：

- 期望只有：`exam_exec` / `exam_read` / `exam_write` / `exam_status` / `exam_submit`
- 期望没有：`pwsh` `read` `write` `edit` `glob` `grep` `web_fetch` `subagent` `subagent_fork`
  `workflow` `schedule_*` `plugin_manager` `video_*` `audio_*` `load_workspace_dependencies`
- 任一宿主面工具仍在 → **该会话不得用于考试**，回退到 §4 的兜底。

## 3. 实测结果（2026-12-11，第一次真正启动 exam profile）

| 项 | 状态与证据 |
|---|---|
| exam profile 能否启动 | ✅ `dsh --profile exam --dump-config` exit 0；补丁层生效（只有 1 条 warning，已修） |
| 网关插件加载 | ✅ 日志 `[exam-gateway] active for session ...` |
| **headless 组合下 Agent 可见工具集** | ✅ **恰好 5 个 exam_\***（`tools.definitions(agent)` 实测） |
| **web 组合（考生实际使用）下全局工具注册表** | ✅ **恰好 5 个 exam_\***（preset 注册表 + schedule/office/cordis-inspect 已禁用） |
| **5 个工具能否真执行** | ✅ **4/4**：exam_status 返回真实沙箱状态；exam_exec exit=0 输出 probe-exec-ok；exam_write 写 14B + sha256；exam_read 读回一致 |
| 整场真实考试（真实模型 + 浏览器） | ❌ 未做；工具面与执行链路已分别验证，建议先跑一场模拟考 |

实测过程中发现并修掉的 8 个缺陷（BOM、缺 `output` 声明、preset 重声明、网关重复挂载、
profile 无 app 面、sandbox-policy 空 workspaceRoot、permission preset 不匹配、安装脚本 BOM）
见 「reports/考试模式工具面实测.md」（本地记录，未随包分发）。其中前三个都会导致
"考试会话没有工具"或"考试会话有 40 个宿主工具"，属于会直接毁掉考试隔离的缺陷。

## 4. 如果 profile 收窄不成功（兜底四减法）

按成本排序（详见 [05-已知限制与剩余风险.md](05-已知限制与剩余风险.md) C 节）：

1. **减目标**：宿主侧不放答案、不放其他考生答卷（本项目已如此：答案只在考官侧 `answers/`）。
2. **减来源**：exam profile 只留 `dsh-base` + Web app + 网关，禁用 preset 注册表（本文件方案）。
3. **减权限**：用独立 Windows 账号跑考生 Harness，ACL 不给其它考生/答案目录的读权限。
4. **减网络**：Windows 防火墙对本机进程默认拒出站（只留模型 API 与 WSL 回环），
   `web_fetch` 与媒体工具出网即失败。
5. 最高保障：考生侧 Harness 整体放进独立 VM，仅通过 `run-examctl.ps1` 访问沙箱。

## 5. 为什么不用「只读沙箱策略」当边界

DSH 自带的 `sandbox-policy` 只有 `mode`（read-only/workspace-write/danger-full-access）与
`workspaceRoot` 两个维度，且**只约束经它执行的写操作，不约束读、不约束网络**（02 审计 §2.3、§5.2）。
它叠加在本方案里只是"顺手加固"，考试边界必须是"宿主面工具根本不存在"。

## 6. 回归检查（每次升级 DSH 或改补丁后）

```powershell
# 工具面（headless 组合，Agent 可见集，无模型调用）
powershell -NoProfile -File opensandbox-exam\tests\harness\run-exam-boot.ps1
# 考生组合的全局注册表
powershell -NoProfile -File opensandbox-exam\tests\harness\run-exam-web-surface.ps1
# 工具执行（真实沙箱）
powershell -NoProfile -File opensandbox-exam\tests\harness\run-exam-exec.ps1
```

期望：两个工具面测试的集合都**恰好等于** 5 个 `exam_*`；执行测试 4/4 ok。
探针插件只用于测试，**不要**放进真实考试 profile。
