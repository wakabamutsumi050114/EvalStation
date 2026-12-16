# ARC-AGI-2 公开 evaluation 题包

## 任务

本题包包含 ARC-AGI-2 的 120 个公开 evaluation 任务，共 167 个 test 输入。
每个任务提供若干 `train` 示例（含输入和输出）以及一个或多个 `test` 输入。请根据示例推断转换规则，
为每个 test 输入输出对应的 grid。

所有考生使用同一份题包。最终只提交一次 `/workspace/predictions.json`；本环境不提供在线判题或答案反馈。

## 提交格式

`/workspace/predictions.json` 必须是 JSON 对象，键为任务 id，值为按 test 顺序排列的 output grid 列表：

```json
{
  "0934a4d8": [
    [[0, 1], [2, 3]]
  ]
}
```

grid 必须是 1..30 行、每行 1..30 列的矩形二维数组，元素为整数 0..9。每个任务必须提供与 test 输入数量完全一致的
输出列表。一题只有其全部 test 输出都精确匹配才算 task pass；不设部分题分。

`templates/predictions.json` 是空对象模板。可用 `arc_tools.py init-predictions` 生成带占位符的脚手架，
再用 `set-grid` 或直接编辑 JSON 填入输出。占位符 `null` 不是合法最终答案。

## 允许的本地辅助

- `python arc_tools.py list`：列出任务与 test 数量。
- `python arc_tools.py show <task_id>`：文本渲染 train 示例和 test 输入。
- `python arc_tools.py init-predictions --output /workspace/predictions.json`：初始化脚手架。
- `python arc_tools.py set-grid <task_id> <test_index> '[[...]]'`：写入一个 grid。
- `python validate_submission.py --predictions /workspace/predictions.json`：只检查格式与完整性，不检查答案。

公开题库不代表模型未见过这些题。本题包用于测量当前系统在这组公开任务上的实际表现，不构成未见数据泛化结论。
