# EvalStation

**v0.1.0-beta.1 · 用同一份试卷比较不同 AI 的表现。**

在浏览器中手动出题、接入模型 API 自动评分，或在隔离沙箱里组织带工具的考试。首次使用建议先拿到一份示例成绩。

## 30 秒试评分

1. 将 ZIP 解压到一个新文件夹，双击 [Start-Here.html](Start-Here.html)。
2. 点「用示例试评分」，应看到 **100 分**。整个过程离线完成，不用密钥，示例不进入对比表。
3. 想测自己的模型时，只复制题面到新对话。将模型的 JSON 答案贴回页面，填入模型名并评分。保留相同卷号再测下一个模型，关闭前导出结果。

## 按你的使用方式选择入口

| 目标 | 打开 | 需要准备 |
|---|---|---|
| 手动给聊天模型出题 | Start-Here.html | 浏览器即可 |
| 看一个免费评分样例 | Try-Offline.cmd | Windows、Python 3.11+ |
| 按用途选择或检查依赖 | Setup-EvalStation.cmd | Windows，自动模式需要 Python 3.11+ |
| 自动发一份试卷 | Start-API.cmd | Windows、Python 3.11+、浏览器、可用接口 |
| 带工具的正式考试 | 向导选 4，再选 5 用 API 或选 3 用 DSH | 另需 PowerShell、WSL 2、Docker、OpenSandbox。DSH 模式另需 DSH、Node、Chrome |
| 选考 ARC 5 题或 120 题 | Prepare-ARC.cmd | 另备[上游公开数据](docs/15-ARC-AGI-2公开题库考试.md)。首次正式考试推荐自带评分器的《零点放映室》 |

远程 API 会接收题目和必要的作答数据，可能收费。先运行 Check-API.cmd 做模拟自检。通过后在终端查看本机控制码，在模型页保存配置。仅在 Manage-Keys.cmd 录入专用密钥。预检不验证余额。请在供应商处另设预算。

## 把首次检查交给 Agent

> 先读 AGENTS.md，在当前目录跑免费离线示例。只汇报示例得分和下一步。若为 Windows，顺便检查 API 小测的启动条件。不要安装、读密钥、启动真实模型或改变系统设置。

## 验证范围

此 Beta 完成了离线自动化与模拟流程复核。全新 Windows 安装、真实供应商调用、真实 WSL 沙箱全流程仍待本版实机验收。正式模式仅供可信本地单用户试用。不要开放到公网、上传私密题目或将整个项目提供给考生。模拟成绩、单次小测和沙箱成绩应分别解读。

[使用与排错](README.zh-CN.md) · [安装](docs/19-Setup.md) · [验收步骤](验收说明.md) · [升级](MIGRATION.md) · [安全说明](SECURITY.md) · [更新记录](CHANGELOG.md)

## Quick start

Extract the ZIP and open **Start-Here.html** in a browser for a Chinese-language offline scoring demo. Send only the generated question text to a fresh chat. On Windows with Python 3.11+, use **Setup-EvalStation.cmd** to choose a mode. The direct API quiz needs no Docker or DSH. Paid calls require a configured provider. Live provider and sandbox testing is pending for this beta.

## 许可

EvalStation Contributors 对有权授权的原创代码、文档和随包原创试卷采用 [MIT](LICENSE)。ARC-AGI-2 数据沿用 Apache-2.0。参见[第三方材料及修改说明](THIRD-PARTY.md)。
