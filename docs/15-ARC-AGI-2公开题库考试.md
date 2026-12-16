# 在宿主上准备 ARC-AGI-2

两套考生试卷已经随包提供。首次运行仅需在本地准备评分答案。若暂时不想下载数据，请先使用内置的《零点放映室》或浏览器小测。

## 一次导入 5 题卷和 120 题卷

1. 在考试空闲时，从 [ARC Prize 官方仓库](https://github.com/arcprize/ARC-AGI-2) 下载公开数据的 [ZIP](https://github.com/arcprize/ARC-AGI-2/archive/refs/heads/main.zip)，保存在考场之外。
2. 双击 Prepare-ARC.cmd，粘贴 ZIP 路径并回车。也可提供已解压、包含 LICENSE 与 data 的仓库根目录。
3. 工具预先核对两套题面及答案摘要，再按需在本地 answer-keys 下生成两份 answer-key.json。它不会联网、改动内置试卷或覆盖已有资料。意外中断后可以重新运行。仅当两套资料均通过检查，才显示全部就绪。
4. 进入考场重新预检。只将脱敏题包交给考生。请勿把上游数据、宿主工程、评分器或本地答案目录交给考生或加入发布包。

## AI 或脚本使用

~~~powershell
python -B scripts/prepare_arc.py --source "C:\Data\ARC-AGI-2-main.zip" --json
python -B scripts/prepare_arc.py --check --json
~~~

第二条只读检查。退出码 0 表示两套资料均匹配，1 表示缺资料或校验失败。单独考试会按所选试卷检查。

## 版本与校验

配套源 ZIP 的 SHA-256 为 `270f2ef8adafa0d0df099a9335d6ff27f25838de75af3ce778e4c872228b9958`。上游主分支可能改变。若压缩文件摘要不符，可在可信环境解压官方仓库后提供目录。目录模式检查 1000 个训练任务、120 个公开评估任务、题面和两份评分答案的摘要，无法证明原 ZIP 来源。数据不匹配时停止，勿修改预置摘要。

内置试卷的摘要覆盖 manifest.json 与其他原始字节。开发者另建题包时，请向 scripts/build-arc-agi2-package.py 显式传入独立的 --package-dir、--key-dir、--report 和 --source。不要用开发命令生成本版的考务资料。

## 如何理解成绩

公开评估任务可能已出现在训练资料中。5 题版含 6 个测试输入，120 题版含 167 个测试输入。单题所有输出网格都正确才算整题通过。小样本用于验证流程，不能推断模型在未见任务上的能力。两套试卷保留 Apache-2.0 许可和各自的 SOURCE.md。
