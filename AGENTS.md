# EvalStation · v0.2.0-beta.1

优先检查当前目录是否有 runtime/python/python.exe。若有，使用它替代下文所有系统 python 命令，不要向用户索要 Python 升级。统一入口为 启动考试.cmd，轻量选 3，沙箱选 4，密钥选 5，ARC 选 6。Agent 安装与复检务必先读 [安装计划](docs/portable-agent.md)。若处于便携版 app 文件夹，先回到上一级使用统一入口。源码版在当前目录执行相同诊断，runtime 为 system。以下 Setup-EvalStation.cmd 指旧向导，选项编号和统一入口不同。

从本文件所在目录运行命令。首先确认用户想手动测评、单次 API 小测，还是正式沙箱考试。仅需首次试用时直接运行免费示例，无需安装环境或启动服务。

## 无历史上下文的第一步

用户只说“想考一下 AI”时，优先直接打开本地 Start-Here.html。说明复制题面给新对话、粘回 JSON 或导入答卷、填模型名后评分。不能代打开时给出完整路径。不要先列安装清单。缺少 Python、WSL、Docker 不会阻止这条路径。网页示例是合成成绩。

无浏览器操作能力但有 Python 3.8+ 时，可用 `python -B scripts/evalstation.py --paper 260415` 生成纯题面。仅将题面交给独立考生。通过子进程标准输入向 `python -B scripts/evalstation.py --grade-stdin 260415` 传入 UTF-8 回答，不把回答拼进 shell 命令。返回 FORMAT 时更正答卷或卷号，不能记成零分。不得把本地判分说成自动调用了模型。

1. 有 Python 3.8+ 时运行 `python -B scripts/evalstation.py --try-offline --json`。应得到 passed=true、sample_score=100、partial_sample_score=75、model_calls=0。这是合成示例。
2. 缺 Python 时可直接打开 Start-Here.html，点「用示例试评分」。手动实测只发页面生成的题面，禁止把包含评分逻辑的整个文件交给考生。
3. 仅在明确需要自动发题且已有 Python 3.11+ 时，Windows 的 API 小测先用 `python -B scripts/first_run.py --quick --json`。不要求 DSH、WSL 或 Docker。可用 `python -B tests/test_api69.py` 验证模拟接口和凭据边界。
4. 正式考场用 `python -B scripts/first_run.py --json`。独立 API 看 api_sandbox，原 DSH 看 passed。安装须经操作者授权，在 Setup-EvalStation.cmd 选 4 后按需选 2，核对发行版并确认 INSTALL。详细步骤见 [安装向导](docs/19-Setup.md)。
5. 默认推荐内置《零点放映室》。ARC 用 `python -B scripts/prepare_arc.py --check --json` 检查，缺资料时由宿主运行 Prepare-ARC.cmd。不要重建内置试卷。

## 权限与状态

- 开发验收使用离线测试、合成凭据和内部模拟接口。真实调用需要用户明确授权模型、试卷、时限与预算，并通过对应预检。密钥只由操作者在本机终端录入。不得请求转发密钥、控制码、会话内容或宿主答案。
- 不更改全局 PATH、用户 DSH 配置或历史数据。只清理本次创建的临时文件。考生工具始终在沙箱执行，保持出站拒绝、无宿主挂载、单凭据隔离、封存哈希和残留检查。
- 考官在本机 18129 读取 /api/examiner 或 /api/examiner/加批次编号。核对 batch、updated 和结束状态，指定批次不可用最新批替代。只汇报异常阶段、脱敏证据和建议。缺成绩不能算零分，模拟结果不能当作实考。
- 发生异常时先保留证据，检查已有场次是否仍运行、是否完成销毁和残留核对。不要盲目重复发题。参见 [操作说明](README.zh-CN.md) 和 [安全策略](SECURITY.md)。

## 开发与发布

改动前阅读相关源码。PowerShell 5.1 含非 ASCII 字符的脚本保留 UTF-8 BOM，JSON 与 TOML 不加 BOM。保留题包和 scripts/midnight.py 原始字节。回归运行 `python -B scripts/check_release.py`，再按 [发布清单](RELEASE-CHECKLIST.md) 构建。旧 CLI 操作另见 [历史指南](docs/agent-guide.md)。不要上传工作目录或运行证据。
