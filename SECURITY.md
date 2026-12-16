# 安全策略与漏洞报告

## 独立 API 模式

参见 [验收说明](验收说明.md)。本地网页使用 Host、Origin、自定义请求头和启动控制码检查。控制码不授予操作系统权限，不能保护旧版所有接口。只在可信的本人工作站运行。请勿分享控制码、终端和含敏感内容的浏览器截图。

通过本机终端输入密钥，以 Windows 当前用户 DPAPI 和模型绑定信息加密保护。密钥录入进程、网关进程、供应商能接触真实密钥。模型扮演的考生和沙箱不持有网关凭据。每个调用使用独立进程和私有标准输入输出，不监听额外端口。每次只允许单个模型请求。浏览器不接收原始供应商响应或密钥。拒绝 HTTP 远程地址、重定向和非公网目标，显式本地无密钥模式限两个回环端口。密钥保护不对抗同用户恶意软件、已攻陷的控制台或服务商。支持范围不含公网、多租户或不受信任宿主。

正式答卷、操作审计、试题、命令参数与模型名称可能含敏感信息。仅分发构建器生成的干净包。请使用独立测试账号并在服务商侧控制费用。额度保护以请求次数、预留用量和时限为准，无法保证账单金额。原 DSH 流程仍使用下方凭据机制。

## DSH 模式

本项目把 DSH Host、OpenSandbox 控制平面和考生沙箱视为不同信任域。任何安全修复都不得把宿主凭据复制到考生沙箱，也不得为了通过验收而降低现有隔离、交卷冻结、评分或残留检查。

## 凭据边界

- 主 DSH_HOME 的 `.credentials.yaml` 是操作员侧秘密来源，不由安装器复制或硬链接。
- 每个考生使用独立 `state/candidates/<session>/dsh-home`，只通过 `scripts/provision_credentials.py` 写入一个 provider ref。
- 监考使用独立 `state/proctor/dsh-home` 和专用 `PROCTOR_API_KEY` ref，不与考生共用凭据文件。
- 考生/监考 DSH 进程通过 `scripts/_process_env.ps1` 的最小环境白名单启动；provider 环境变量、`WSLENV`、`NODE_OPTIONS` 等不会被继承。
- DSH Host 的工作目录设在角色隔离 home，并拒绝该 home 中出现 `.env`，避免 invocation cwd / home `.env` 的环境凭据回退。
- 考试与监考网关的子进程使用各自的 `safe-env.js` 白名单；不转发 `DSH_HOME` 或 provider key。
- API Key 不写入命令行参数、题包、答卷、证据归档或发布包。

## DSH 原生隔离的边界

当前 DSH 版本把凭据默认保存在 `$DSH_HOME/.credentials.yaml`，profile 名称本身不提供凭据隔离。独立 DSH_HOME 只提供文件命名空间隔离；同一 Windows 用户下的 Host 插件或进程仍可能读取该文件。DSH 的凭据 Remote 只提供 ref 的描述、设置和删除，不提供完整值读取，但考生浏览器是 owner Peer，不能把这一点当作强授权边界。

因此，RC3 在考试/监考 profile 中显式关闭 settings/credentials Remote、宿主文件与终端 Remote、MCP、会话日志上传和遥测。若部署环境把考生视为不可信同用户进程，必须进一步把 DSH Host 与凭据移到独立 OS 用户、容器/VM 或外部网关；不能把独立 DSH_HOME 宣称为完全的保密边界。

## 归档与发布

- `scripts/archive_evidence.py` 只复制明确列出的答卷、状态、审计和日志文件；禁止归档完整 DSH_HOME、浏览器配置、缓存、`.env` 或 `.credentials.yaml`。权威 `frozen/**`、`submission.json` 和 `submission.sha256` 按字节保真复制并复扫；若权威答案含 secret 形态则失败关闭，不脱敏改写。只有日志、监考报告和会话元数据脱敏。
- `scripts/build_release.py` 按源码和内置题包白名单生成发布 ZIP，递归排除运行数据，不收录文件链接或 Windows 重解析点。打包内容与扫描内容来自同一份内存快照，并重新校对实际 ZIP 路径及哈希。`state/`、`state-test/`、`answers/`、`answer-keys/`、`reports/evidence/`、浏览器 profile、依赖和二进制包不进入发布包。
- `scripts/security_scan.py` 与 `scripts/security_runtime_scan.py` 只输出路径、规则和命中数量，不输出匹配值。
- 历史敏感文件只登记，不自动删除。清理历史证据或重写 Git 历史必须先取得所有者批准。

## RC4 产品编排边界

- 统一入口 `examctl` 的旧沙箱命令仍只走 `src/examctl/` 适配器；该包递归扫描宿主执行原语，未引入回退。
- 新产品命令位于 `src/examctl_product/`，属于可信操作者控制面，只调用固定项目脚本，不接受任意 shell 字符串。
- 真实 `run` 默认 dry-run，必须显式 `--execute`；`--start-ai-proctor` 才允许批次脚本发送可能触发付费模型的提示词。
- 模拟 `demo` 不创建真实沙箱、不启动 DSH、不访问网络、不使用 API Key，且报告明确标记 `security_validation=false`。
- 批量 teardown 在验卷、销毁、残留或归档失败时保留对应答卷并非零退出；不得把失败清理当成成功。

## 报告漏洞

请勿在公开 Issue 中粘贴真实 API Key、token、考生对话或答卷。报告时提供：

1. 受影响的组件和版本；
2. 复现条件与信任边界；
3. 风险类型和可能影响；
4. 已采取的临时缓解措施。

维护者应先吊销/轮换受影响凭据，再修复代码、清理历史并补回归测试。删除当前工作树中的密钥不等于泄露已被消除。
