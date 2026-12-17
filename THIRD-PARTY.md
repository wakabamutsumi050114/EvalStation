# 发行材料与归属

独立 API 适配器使用标准库。接口参考 [OpenAI Chat](https://developers.openai.com/api/reference/resources/chat)、[Anthropic Messages](https://platform.claude.com/docs/en/api/messages/create)、[Gemini generateContent](https://ai.google.dev/api/generate-content) 和 [Windows DPAPI](https://learn.microsoft.com/windows/win32/api/dpapi/nf-dpapi-cryptprotectdata)。服务条款及模型使用权限由各提供方决定。

Copyright (c) 2026 EvalStation Contributors。可授权的项目原创代码、文档和原创试卷（含夜班调度、零点放映室及原创示例）采用 [MIT License](LICENSE)。保留下列第三方材料及其各自的许可声明。

- 两套 ARC 题包源自 [ARC-AGI-2](https://github.com/arcprize/ARC-AGI-2)。两份目录各自保留 Apache-2.0 LICENSE、SOURCE.md、README.md 和 manifest.json。来源、筛选与格式修改说明见题包内 SOURCE.md。宿主评分答案不在包内。
- DeepSeek Harness、OpenSandbox、浏览器、Python、Node.js、Docker、WSL、Linux 发行版、容器镜像和模型服务由使用者另行取得，适用各自条款。此包不附这些软件的安装程序、模型权重或账号。
- 使用者自行添加的试卷、图像、代码和评分资料须独立核实分发权。勿提交真实凭据、答卷、会话记录和运行目录。

两套 ARC 包保留上游许可和来源说明。5 题版取自公开评估集的子集，120 题版覆盖整个公开评估集。二者均移除测试输出，添加本地辅助工具。上游数据不改授 MIT。

## Windows x64 便携包

上文“自行取得 Python”仅适用于源码版。便携版随附 [CPython 3.14.11 Windows embeddable package (64-bit)](https://www.python.org/downloads/release/python-31411/)，逐文件原样解压到 app/runtime/python。原始压缩包 SHA-256 为 `52b9775fe08eb7344068fb2ea161482cd78fdccbbe921603271cd60aaaec5964`。Python Software Foundation 及第三方版权、使用与再分发条款见该目录的 LICENSE.txt，保留全部随附声明。项目 MIT 许可不适用于这些运行库。运行时不含项目所需的 WSL Linux 依赖。
