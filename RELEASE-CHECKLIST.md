# EvalStation v0.2.0-beta.1 发布清单

本版从源码目录运行下列测试后，下载 Python 官方 Windows x64 嵌入式 3.14.11 ZIP，执行 `python -B scripts/build_portable.py 路径/python-3.14.11-embed-amd64.zip`。下载地址与固定 SHA-256 见 scripts/build_portable.py。构建器只接受该摘要，先执行源码白名单构建，再加入逐文件未修改的运行库。dist 中发布 windows-x64.zip、source.zip、Start-Here.html 和 SHA256SUMS.txt。Git 仓库只提交 source.zip 解压后的干净内容。

便携验收优先使用没有 Python、WSL 和 Docker 的 Windows x64。另测仅有 Python 3.8 的系统。确认 `启动考试.cmd --agent lite` 返回 portable、passed=true，选 2 通过，选 3 打开 /lite。用 app/Check-API.cmd 测模拟接口。选 4 验证取消安装不改变系统。真实安装和真实调用各自需要授权。

## 生成 ZIP

1. 从干净的项目副本运行 `python -B scripts/check_release.py`。记录通过和跳过的项目。可加 --json 获取结果。需要 Python 3.11+ 和支持项目测试的 Node.js。
2. 执行 `python -B scripts/build_release.py --public`。默认文件位于 dist/EvalStation-v0.2.0-beta.1.zip。该命令只在本地打包。构建器检查根许可证、ARC 来源与许可、路径、常见秘密模式、归档内容和复扫结果。它无法替代人工核对授权与安全审计。
3. 解压成品至全新目录，重复第 1 步。核对 LICENSE、THIRD-PARTY.md、两份 ARC 许可和来源，核对 ZIP 的 SHA-256。不得上传运行目录、原工程历史、扫描报告、密钥、答卷或临时配置。
4. 从 ZIP 根目录另取 Start-Here.html 作为同名独立附件。发布时同时上传 ZIP、校验文件与 HTML，发布完成后核对 README 两个下载链接。
5. 公开页面明确标注 Beta 和本版验证范围。若要建立仓库，从已审查的解压副本导入源码。不要把已运行过的工作区直接推送到仓库。

## 实机验收

- 在干净 Windows 上从含中文和空格的路径打开 Start-Here.html、Try-Offline.cmd 和 Setup-EvalStation.cmd。选 3，确认仅检查单次小测条件。
- 运行 Check-API.cmd。使用专用低额度凭据做一次小测，核对目标、结果和供应商用量。未测服务商标为未验证。按需移除本机密钥并在供应商处撤销。
- 按 [验收说明](验收说明.md) 在真实 WSL 和 Docker 上分别验证需要公布的考试模式。必须完成预检、主动交卷、封存、哈希复核、宿主评分、销毁与残留检查后，才能称对应模式完成本版实机验收。
