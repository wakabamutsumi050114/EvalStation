# 来源与修改说明

- 公开仓库：<https://github.com/arcprize/ARC-AGI-2>
- 原始 ZIP：<https://github.com/arcprize/ARC-AGI-2/archive/refs/heads/main.zip>
- 许可证：Apache License 2.0（见 `LICENSE`）
- 源 archive SHA256：`270f2ef8adafa0d0df099a9335d6ff27f25838de75af3ce778e4c872228b9958`
- 公开数据规模：1000 training + 120 public evaluation；本题包只使用 120 个 public evaluation。

## 已修改

已修改：移除 test 输出。每个 `tasks/<id>.json` 仅保留 `train` 的 `input`/`output` 与 `test` 的 `input`。
train 数据、test 输入及任务 id 保持源数据原值；新增说明文档、标准库辅助工具、格式校验器与 manifest。
宿主答案钥匙单独保存在项目 `answer-keys/ARC-AGI-2-PUBLIC/`，绝不进入考生题包。

ARC-AGI-2 数据版权与许可证信息以源仓库 `LICENSE` 为准。公开 evaluation 任务可能已存在于模型训练数据中，
不得把本题包成绩表述为“未见任务”或“无污染评估”。
