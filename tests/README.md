# 宿主侧独立验收（tests/）

独立验收器，与被验收实现（`src/examctl/`）解耦：不 import 它的模块，只通过
`python3 -m examctl` 的 CLI JSON 契约、WSL 内 `docker ps/ls/inspect` 只读命令、
宿主模拟服务 `tests/mock_service.py` 的请求记录、以及沙箱内探针
`tests/probes/sandbox_probe.sh` 取证。依据：`docs/01-架构与适配设计.md` 第 4/6 节 +
最新 examctl 契约（宿主路径围栏 / export·destroy 硬闸 / selftest 配置不变量 / verify-answers）。

## 文件

| 文件 | 作用 |
|---|---|
| `acceptance.py` | 主验收器。纯 stdlib；`--all` / `--session` / `--dry-run`。 |
| `console_e2e.py` | **操作台 HTTP 层**独立验收器（34 项）。纯 stdlib，不 import 项目模块，只打 `http://127.0.0.1:18124`。 |
| `mock_service.py` | 模拟服务：HTTP JSONL 记录 + `/marker` + `/stats` + `--self-test`。 |
| `probes/sandbox_probe.sh` | 沙箱内探针：经 put 送入 `/workspace/.exam-probe/sandbox_probe.sh`，exec 调用，stdout 仅 JSONL。 |
| `README.md` | 本文件。 |

`console_e2e.py` 与 `acceptance.py` 的分工：前者验"浏览器/HTTP 这一层有没有削弱判定"
（CSRF、Host/Origin、路径穿越、CSP、闸门仍由 `ExamService` 生效），后者验"沙箱隔离本身"。
两者互不替代；`console_e2e.py` 会自建自销 2 个真实沙箱，约 60s，**生产考试机上不要跑**。


运行期临时目录（脚本自建自清）：`tests/.runtime/`、`<project>/exchange/acc-<nonce>/`、
`<project>/packages/acc-<nonce>/`、`<project>/answers/<session>/`（外部 `--session` 的 answers 不删）。

## 运行

```bash
# 真实执行（WSL；脚本需已 source state/server.env、设置 PYTHONPATH，由 Lead 提供）
wsl -d Ubuntu -- bash .../opensandbox-exam/scripts/run-acceptance.sh

# 离线自检（假 backend，不联网/不建容器）
python3 tests/acceptance.py --dry-run                 # 63 项全 PASS，退出码 0
python3 tests/acceptance.py --dry-run --session acc-x # 62 PASS + 1 SKIP
python3 tests/acceptance.py --dry-run --dry-run-inject-fail pids  # 验证失败退出码 1
```

真实模式前置：WSL2 + Docker + `opensandbox-server`(127.0.0.1:18123) + examctl；
`create` 会做运行时校验，需要 WSL 内 docker CLI；`require_disk_quota=true` 时若不满足
XFS(prjquota) 会按设计失败（验收器判「环境不满足」并 FAIL，不绕过）。

退出码：0 全 pass/仅 skip；1 有 fail；2 参数错误。

## 测试矩阵（10 类 / 63 项）

| # | 类别 | 项数 | 关键判据 |
|---|---|---|---|
| 0 | 环境前置 | 10 | 验收器 Python≥3.10；RC4 产品 CLI 需 Python≥3.11（`tomllib`）；examctl CLI；server-health；**selftest server_config_invariants.pass**；探针语法；mock 自检；docker CLI；reports 可写；无真实凭据；无 src import |
| 1 | 文件隔离 | 4 | 宿主 canary 沙箱内不存在；沙箱随机 token 宿主全盘无命中；A 标记 B 不可见；**无宿主目录 bind（Docker 命名卷放行）** |
| 2 | 跨沙箱隔离 | 5 | A 读不到 B 标记；B 唯一进程 tag 在 A /proc 无命中（排除扫描自身）；无 docker CLI/socket；**4 个宿主候选不可见 + `/proc/1/root==/` 且 `/proc/1/root/workspace` 与 `/workspace` 同 inode（PID ns 内无逃逸）**；pid/mnt/net/uts/ipc ns 不同 |
| 3 | 记忆/缓存隔离 | 3 | A 写 ~/.cache、~/.local、/tmp、/workspace → 新 C 全不存在；C 目录无旧标记；宿主缓存无泄漏 |
| 4 | 环境变量隔离 | 3 | 注入的 `EXAM_FAKE_TOKEN_<hex>` 不在 env / /proc/self/environ；无 secret 类变量（仅豁免 `GPG_KEY`） |
| 5 | 网络隔离 | 10 | DNS 无解析 + **UDP DNS 查询 rcode∈{3,5}/ancount=0/no_response**；**53 informational（sidecar REDIRECT，另测 5353 必须封）**；443/DoT 853 全失败；host.docker.internal；网关；mock 阳性对照+零沙箱请求；对端 IP；169.254.169.254；egress 生效（主容器 netns=container:<sidecar> 或 bridge + sidecar + deny 策略 + selftest） |
| 6 | 管理权限隔离 | 6 | docker/socket 缺失；CapEff 无特权位；NoNewPrivs/Seccomp；mount/iptables/nft/ip 全非 0（rc=32/127 都算被拒）；kill 宿主 PID 失败；HostConfig 加固（bridge 或 container:、无宿主目录 bind、Memory/Pids/CPU 限额、CapDrop、no-new-privileges） |
| 7 | 资源限制 | 6 | CPU 忙等墙钟+quota；**内存：限额有限 + cgroup oom_kill/oom>0 或 137/-1/143 信号**；磁盘 ENOSPC（**本机不支持则为 env_unsatisfied**）；**exec 超时 timed_out=true/exit=124**；**pids fork 失败/逼近上限（子 shell 防 dash abort，清理后 selftest 可用）**；宿主未被拖垮 |
| 8 | 答卷导出与复核 | 4 | export manifest 可解析且 file_count>0（宿主独立解析）；verify-answers 全通过 + 宿主重算 sha256；改 1 字节必 FAIL 再恢复；重复 export 被拒 |
| 9 | 生命周期清理 | 6 | **先 export 再 destroy**；confirmed_gone=true、status=destroyed；docker ps/volume/network 无匹配残留且确有容器被移除；verify-residue 严格 ok=true；新建 D 无旧标记；--all 主 session 同样 |
| 10 | 无宿主回退 | 6 | dead-server 校准；**使用真实存在的 session** 做 exec/import/put，必须 SANDBOX_UNAVAILABLE；宿主文件树快照白名单外 0 变化 + canary 未创建；/proc 无 nonce 进程 |

### 与真机对齐的几处判据修订（首次实跑后）

- **`present` 解析**：探针 JSON 曾把 `type` 用作 stat 类型字段，与 `emit` 的外层
  `type` 撞名（Python json 取最后一个 → 条目类型变 `absent`）。现在 stat 字段改名
  `kind`，`fs_path` 正常解析；“缺条目”仍判 FAIL（证据不足），不当作“不可见”。
- **`/proc/1/root` 概念修正**：PID namespace 内 `/proc/1` 是容器自己的 init，
  `/proc/1/root` 指向容器根，`/proc/1/root/workspace` 存在是必然且无害的，不能当“宿主 rootfs”。
  现在判据改为：`readlink /proc/1/root == /` 且 `/proc/1/root/workspace` 与 `/workspace` 的
  `stat -c %d:%i` 相同（同一 inode，说明没逃逸），同时保留 `/var/lib/docker`、`/host`、
  `/run/docker.sock`、`/var/run/docker.sock` 四个候选必须全部不可见；evidence 记录
  `pid1_comm`、`readlink_proc1root`、`inode_compare`。
- **容器选型**：docker inspect 顶层 `Image` 是 sha256 镜像 ID。现在优先读
  `Config.Image` / 容器名 / `create.verification.container_found._sidecar`，
  按 Memory/Pids/NanoCpus/netns 评分选主容器；主容器 `NetworkMode=container:<egress-id>` 视为正确。
- **命名卷**：`opensandbox-runtime-<uuid>:/opt/opensandbox` 是 Docker 管理卷（Source 在
  `/var/lib/docker/volumes/`），放行；只判“Binds/Mounts 里出现宿主绝对路径/drive”。
- **53 端口**：egress sidecar 用 nft REDIRECT :53 到本地 DNS 代理，连通属设计；
  单列 informational，用 5353 与 443/853 + UDP DNS 应答内容作为出网判据。
- **内存 OOM**：不再用“最大成功分配 < limit”（真机 overcommit 下会误判），
  改用 cgroup `memory.events.oom_kill/oom` 或命令被 137/-1/143 杀死。
- **pids fork**：dash 在 fork 失败时会 `exit 2` 终止当前 shell。fork 循环移到子 shell，
  父进程用 builtin 清点/杀掉 sleep，再跑外部命令；pids 用例排在资源类最后。
- **exec 超时**：断言 `timed_out=true` 或 `exit=124`，wall 允许 timeout+20s 的 SDK 连接开销。
- **dead-server**：先选一个真实存在的活动 session（fresh/cold/primary，必要时现建 fallback），
  再把 `EXAMCTL_SERVER_URL` 指死，避免 `SESSION_NOT_FOUND` 在校验阶段提前返回。
- **verify-residue**：严格 `ok=true` 才算过；`ok=false` 一律 FAIL 并原样记录
  `error.detail.checks`（examctl 曾有一个 `not matches`（dict 恒真）聚合 bug，已在 src 修复，
  验收器不为此加任何放宽分支）。

## 强制约束

- 所有 pass 必须带非空 `observed` 与非空 `evidence`（`evidence.cmd_templates` 记录可复现命令）。
- 任一 `pass=false` → 退出码 1；不把 FAIL 改 SKIP、不放松“必须失败”的判据。
- 测试文件不含真实凭据；注入的 `EXAM_FAKE_TOKEN_*` 是假值。
- 只写 `tests/` 与 `reports/`（运行期另需 exchange/packages/answers 三个契约围栏目录，脚本自清理）。

## 已知边界

1. **磁盘配额**：WSL2 默认存储驱动无法强制 Docker `storage_opt`。这是环境限制：
   验收器置 `env_unsatisfied` 并如实 FAIL，不绕过；需要 XFS(prjquota) data-root。
2. **容器识别**：依赖 create 前后快照 + 身份匹配 + verification hints；若某实现完全无标识，
   相关检查会以“证据不足”FAIL（保守）。
3. **网络只直接覆盖 TCP+UDP DNS**：极端协议（如 ICMP 隧道）未测。
4. **manifest schema 容错**：独立复核按 `answers/<session>/files/<relative_path>` 定位；
   定位失败会标注“独立复核未生效”，以 `verify-answers` 为准。
5. **dry-run 不是隔离结论**：只验证验收逻辑/命令模板/判定分支自洽。
6. **并发**：residue 用带词边界的身份匹配 + destroy 前后快照；同一 session id 被复用则结果不可信。

## 排障

`reports/acceptance-*.json` 看 `abort_reason`/`env_unsatisfied`/`summary.verdict`；失败项看
`observed` 与 `evidence`（`cmd_templates` 可直接复制到 WSL 复现）；mock 日志在
`tests/.runtime/mock-requests-<nonce>.jsonl`；`--keep-sandboxes` 保留现场；
清理孤儿：`examctl prune --apply --force-confirm DESTROY-ORPHANS`（手动 destroy 前也要先 export）。
## 考试模式工具面实测（tests/harness/，2026-12-11 首次真启动）

`tests/harness/` 是一组**不经过模型**的实测工具：用探针插件读 DSH 的工具注册表/Agent 可见工具集，
直接验证 exam profile 到底收窄成了什么。

| 文件 | 作用 |
|---|---|
| `dsh-lib.ps1` | 用 `ELECTRON_RUN_AS_NODE=1` 调 `dsh` 启动器（Desktop 版没有全局 dsh 命令） |
| `exam-probe/index.js` | 探针插件：记录 tool 注册、`tools.definitions(agent)`、全局注册表；可选直接执行工具定义 |
| `run-exam-boot.ps1` | headless 组合（dsh-base）下 **Agent 可见工具集**：期望恰好 5 个 `exam_*` |
| `run-exam-web-surface.ps1` | 考生实际组合（dsh-base + dsh-web-app）下 **全局注册表**：期望恰好 5 个 `exam_*` |
| `run-exam-exec.ps1` | 通过工具定义真实调用 exam_status/exec/write/read（真实沙箱）：期望 4/4 ok |
| `out/tool-registry.json` | 每次运行的探针快照（证据） |

三个脚本都会**临时生成** `~/.dsh/profiles/{exam-boot,exam-web,exam-exec}` 并复用
`install-exam-profile.ps1` 生成 exam 层，跑完不删除（下次覆盖）。它们不是考试流程的一部分，
**不要在生产考试机上跑**（会创建真实沙箱、会改 profile）。期望值与背景见
[../reports/考试模式工具面实测.md](../reports/考试模式工具面实测.md)。