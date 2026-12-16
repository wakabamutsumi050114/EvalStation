# EvalStation RC6.2 · 历史验收与使用边界（当前版本见 18-RC65.md）

Windows 入口为根目录的 Start-EvalStation.cmd。默认访问 http://127.0.0.1:18129/station ，演练在 /practice 。操作流程请看 README.zh-CN.md。正式考试和演练使用独立记录。

## 本版离线验收

| 检查 | 已验证内容 |
|---|---|
| Python 单元、接口、安全和 ARC 测试 | 52 + 14 + 15 项 |
| Windows PowerShell | 正常状态带 WSL 警告、非零退出、损坏的 JSON、场次不符、已销毁、空输出及失败状态 |
| Node 离线界面与监考插件 | 中英文切换、模拟演练、异常状态、简报、同批对比、场次授权范围 |
| 自检 | 两套试卷摘要、启动模拟考生、临时凭据隔离、提交冻结、评分和改卷识别 |

临时样本包含 5 道合成题、6 个测试输入，预期通过 4 道题和 5 个输入。该结果只验证评分口径。正式卷没有运行。自检不加载模型账户、真实 WSL 和浏览器。实际 DSH 选模、浏览器布局、沙箱创建销毁、在线模型连通性和真实扣费仍未通过本版实机验收。验证命令从根目录执行，均以退出码 0 表示成功。

~~~powershell
python -B scripts/evalstation.py --self-check --json
python -B -m unittest discover -s tests/unit
python -B -m unittest discover -s tests/security
python -B -m unittest discover -s tests -p test_arc_agi2_package.py
powershell.exe -NoProfile -File tests/test-candidate-status.ps1
node tests/station-ui.cjs
node tests/examiner-gateway.mjs
~~~

## 考官与记录

- 自检可在考试准备页导出仅含测试项、状态、耗时与排查提示的 JSON。
- /api/examiner/history 只列出批次元数据。/api/examiner/<batch> 只接受 16 位小写十六进制编号，返回指定批次的摘要。没有批次时不回退到最新结果。
- 出分和回看时检查场次、模型、封存摘要、答卷文件与评分摘要。任何不一致都要先排查，不能直接判零分。校验无法防范拥有本机写权限的人同时重写全部原始文件和摘要。
- 简报仅提供可复核的事实和规则评语。外部 DSH 由操作者决定是否调用。不要向模型发送原始日志、答案或访问凭据。
