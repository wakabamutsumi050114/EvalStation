# 第一次使用 EvalStation

**便携版请先看这里。** 完整解压后双击根目录的「启动考试.cmd」，直接选 3 做轻量 API 测评。选 4 检测并按需安装沙箱，选 5 管理密钥，选 6 准备 ARC。无需单独安装 Windows Python。仅在需要执行下列旧入口或源码命令时进入 app 文件夹，使用 runtime/python/python.exe 代替系统 python。下文提到的 Setup-EvalStation.cmd 是旧向导，其编号与根目录菜单不同。

未找到 Python 3.11+ 时，向导按 1 打开免安装网页，按 D 尝试离线评分（Python 3.8+）。无需安装任何软件就能手动测评。

检测到 Python 3.11+ 后，向导会先询问用途。选 1 使用浏览器，2 试评分，3 启动 API 小测，4 检查正式沙箱，5 准备 ARC 资料。使用 Start-API.cmd，小测无需安装 WSL、Docker 或 DSH，详见 [统一验收说明](../验收说明.md)。下文自动模式指原 DSH 考场。

## 只想测一个聊天模型

下载并保存 Start-Here.html，用浏览器打开。选择卷号后点「载入」，复制题面到新对话，填入模型名称、粘贴 JSON 回答，点「评分并加入对比」。下一个模型沿用同卷。点「导出成绩 JSON」保存当前对比表。关闭页面前请先导出。浏览器限制剪贴板时可以手动复制或保存 TXT。

「夜班调度」包含四类任务和 16 个计分位置。每个位置 6.25 分。公开题只适合快速对比，不能证明模型身份、用时、行为或工具条件。评分页含判分逻辑，请只发题面。页面不调用模型，聊天服务可能计费。

## 想让考场自动发题、监考、收卷

1. Windows 用户将完整 ZIP 解压到本机可写目录，例如 C:\EvalStation。每个版本单独建目录。保留完整目录结构，勿覆盖旧版。
2. 双击 Setup-EvalStation.cmd，选 4 才会进入正式沙箱检查，可能唤起 WSL。按「待处理」逐个处理，安装完 Windows 组件后重新打开向导。未安装 Python 时可以直接打开小测或 Python 官网。
3. 进入正式沙箱子菜单后会显示安装选项。仅在依赖缺失且本机没有考试或沙箱服务运行时选择 2。确认目标发行版和镜像名后输入 INSTALL。脚本会在当前目录创建 .venv，安装两个 1.2.1 包并拉取配置指定的三个镜像。可能消耗网络流量和磁盘空间。不会自动提权、安装系统组件或改变 Docker 存储。失败可以再次检测和重试。程序不会自动删除旧数据。
4. 双击 Check-EvalStation.cmd 做免费自检。它用合成数据和模拟考生，要求 Windows Python、Node 和可执行本地 PowerShell 脚本。没有 DSH、WSL、Chrome、Docker 或模型凭据也可进行这一步。
5. 双击 Start-EvalStation.cmd 或向导选 3。保持窗口打开，浏览器未弹出可访问 [本机考场](http://127.0.0.1:18129/station)。不准备使用额度时点「免费模拟演练」。
6. 首次实考建议选《零点放映室》、已配置的一个模型，先「连接或启动沙箱」，再「检查考试环境」。预检读取本机对应的 DSH 凭据引用，不会请求推理或验证余额。只有确认配置、费用并输入“开考”后才发题。时限不等于消费上限。短场可设 5 分钟做连通性检查，不能拿短场代收成绩评价模型。
7. 等待封存、评分和清理完成。到「成绩报告」查看本批次。未开考、通道异常、超时或代收情况单独记录。实考验收须看到主动提交、哈希复核、评分报告、销毁确认和无残留。

## 向导报告缺项时

| 项目 | 下一步 |
|---|---|
| Windows Python | 从 [Python 官网](https://www.python.org/downloads/windows/) 安装 3.11 以上版本。启动器会尝试 PATH、py 启动器、常规用户及系统安装目录。 |
| Node | 支持全局 WebSocket 和 Zstandard 解压的 [Node.js](https://nodejs.org/en/download)。也会检查 DSH 自带版本。若 PATH 中有旧版本，先在当前终端指定可用版本。 |
| 浏览器 | 安装 [Chrome](https://www.google.com/chrome/)。支持用户安装目录和系统安装目录。可通过 EVALSTATION_CHROME 指定 chrome.exe 的绝对路径。 |
| DSH | 使用 DeepSeek Harness 桌面版。启动程序后重新检测，支持开始菜单快捷方式。自定义安装可在启动当前终端中设置 DSH_NODE_EXECUTABLE 为桌面 exe 绝对路径，必要时指定 DSH_INSTALL_DIR 指向含 lib/bin.js 的目录。版本不同可能不兼容。 |
| PowerShell | 用 Get-ExecutionPolicy -List 检查策略和下载来源。遵守组织策略，受限时仍可用 HTML 小测。 |
| WSL | 参考 [微软 WSL 安装指引](https://learn.microsoft.com/zh-cn/windows/wsl/install)。建议 Ubuntu 24.04 和 WSL 2。用 wsl -l -v 确认版本。首次启动完成 Linux 用户初始化。EXAM_WSL_DISTRO 可以指定目标发行版。 |
| Docker | 参考 [Docker WSL 集成指引](https://docs.docker.com/desktop/features/wsl/)。启动引擎并为当前发行版启用集成。在 Ubuntu 中验证 docker version 有 Server 段。也可使用发行版内独立引擎，无需同时配两套。 |
| Linux Python | 需要 python3 3.11+、venv 和 ensurepip。在 Ubuntu 24.04 中可自行执行 sudo apt update 和 sudo apt install python3-venv。向导不代输管理员密码。 |
| 18123 / 18129 | 核对旧控制台和旧考场。请先在旧窗口完成收卷和清理，不强杀未知进程。新目录不会读取旧目录的沙箱密钥或评分答案。 |
| 模型凭据 | 在 DSH 内配置所选渠道，勿将密钥粘贴到聊天框、页面、试卷和仓库。控制台 DeepSeek 仍是兼容渠道 1017。官方账号 1214、釉样工坊仍走单独流程。 |

### 交给 Agent

把下面一句发给能访问解压目录的 Agent。

> 请阅读根目录 AGENTS.md，用当前目录的 EvalStation 做本地环境检查和离线自检，列出阻塞第一场考试的项及最短修复步骤。不要改全局设置、安装依赖或启动真实模型，不读取密钥值，不输出原始日志。

机器输出用 scripts\python-launch.cmd scripts\first_run.py --json 和 scripts\python-launch.cmd scripts\evalstation.py --self-check --json。第一个仅检查依赖，第二个验证模拟流程。退出码 0 表示对应检查通过。真实开考仍需控制台预检。

## 升级与边界

保留原版本目录。新版重新检测、安装本目录依赖，历史成绩在原版本查看。两套 ARC 用 Prepare-ARC.cmd 导入官方资料。不要把宿主工程发给考生。沙箱和宿主共享用户、磁盘配额不强制等风险见 SECURITY.md 和 docs/18-RC65.md。请勿直接暴露服务到公网。
