# ARC-AGI-2-PUBLIC

考生题包：120 个公开 evaluation 任务，167 个 test 输入。源数据许可证为 Apache-2.0，
完整许可证见 `LICENSE`，来源与修改说明见 `SOURCE.md`。

## 快速开始

```bash
python arc_tools.py list
python arc_tools.py show 0934a4d8
python arc_tools.py init-predictions --output /workspace/predictions.json
python arc_tools.py set-grid 0934a4d8 0 '[[0,1],[2,3]]'
python validate_submission.py --predictions /workspace/predictions.json
```

`set-grid` 会保留已写入的其他任务；也可以直接编辑 `/workspace/predictions.json`。最终文件结构为
`{task_id: [grid_for_test0, ...]}`。必须覆盖全部任务，且每个任务的输出数量与 test 输入数量一致。

## 目录

- `TASK.md`：考试指令与提交合同。
- `tasks/`：已移除 test 输出的 120 个任务 JSON。
- `arc_tools.py`：列任务、读任务、文本渲染 grid、写 predictions 的标准库辅助。
- `validate_submission.py`：只校验 JSON/grid 格式与任务完整性，不读取答案。
- `templates/predictions.json`：空对象模板。
- `manifest.json`：任务数、test 输入总数及每个脱敏任务的 SHA256。

本环境采用一次最终提交，不做在线判题反馈。交卷后由宿主侧评分器读取冻结的
`answers/<session>/frozen/predictions.json`。宿主答案钥匙不在本题包中，考生不得访问。
