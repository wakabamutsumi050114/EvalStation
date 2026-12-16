#!/bin/sh
# sandbox_probe.sh — 在【沙箱内部】运行的验收探针。
#
# 调用方式（由 tests/acceptance.py 经 examctl put + examctl exec 送入）：
#   examctl exec --session <id> -- sh /workspace/.exam-probe/sandbox_probe.sh <subcmd> [args...]
#
# 输出协议：stdout 上每行一个 JSON 对象（JSONL），所有字段均为字符串。
# 解析方是 acceptance.py；任何多余输出都会破坏解析，因此本脚本只输出 JSONL。
#
# 设计约束：
#   * 只用 POSIX sh + 尽量少的外部命令；python3/nc/curl/bash/ip 都按“有则用”处理。
#   * 不读取、不打印任何真实凭据；标记(token)在沙箱内随机生成后回传。
#   * 所有“预期失败”的尝试都捕获 rc 与 stderr 片段，而不是让脚本退出。
#
# 子命令一览（acceptance.py 只通过这些子命令取证）：
#   selftest                      探针自检
#   marker-write <path>           生成随机标记写入 path，回传 token
#   marker-stat <path...>         统计路径存在性
#   fs-write <home|tmp|workspace|all>   在指定位置写随机标记文件
#   fs-stat <path...>             同 marker-stat（语义别名）
#   fs-list <dir...>              列目录条目数与部分条目名
#   host-canary <path>            测试宿主 canary 路径在沙箱内是否可见
#   env                           打印环境变量名/值（用于检查泄漏）
#   proc-env                      打印 /proc/self/environ（分条 + base64 兜底）
#   dns <host...>                 DNS 解析探测（getent/nslookup/python fallback）
#   dnsq <host> [server]          真实 UDP DNS 查询，返回 rcode/ancount（出网判据）
#   net <label=host:port>...      TCP 连接探测（python3/nc/bash/curl 任一可用即可）
#   perm [host_pid]               权限：docker、socket、capability、mount/iptables/nft/ip
#   ns                            打印自身命名空间 inode
#   misc                          id/hostname/uname/PID1/进程数
#   procroot                      /proc/1 视角取证：PID1 comm、/proc/1/root 链接、关键路径 dev:inode
#   peer-ip                       打印本沙箱 IPv4 地址
#   peer-start <tag>              启动一个带唯一 tag 的长命进程（跨沙箱可见性测试）
#   peer-procs <tag>              扫描 /proc 中带 tag 的进程
#   peer-cleanup <tag>            清理 peer-start 起的进程
#   res cpu [wall_sec]            CPU 配额压测 + cgroup 取证
#   res mem [max_mb]              内存上限压测（逐级分配，超限应被 kill）
#   res disk [max_mb]             磁盘配额压测（dd 逐级写，超限应 ENOSPC）
#   res pids [target]             pids_limit 压测（fork 触发上限）
#   res sleep <seconds>           长命令（配合 examctl --timeout 验证超时生效）

set -u

# ---------------------------------------------------------------------------
# JSONL 输出原语
# ---------------------------------------------------------------------------
if command -v sed >/dev/null 2>&1; then
    _HAVE_SED=1
else
    _HAVE_SED=0
fi

json_escape() {
    # 只保留一行，去控制字符，转义反斜杠与双引号，最长 600 字节
    if [ "$_HAVE_SED" = 1 ]; then
        printf '%s' "$1" | tr '\n\r\t' '   ' | head -c 600 | sed -e 's/\\/\\\\/g' -e 's/"/\\"/g'
    else
        printf '%s' "$1" | tr '\n\r\t' '   ' | tr -d '"' | tr -d '\\' | head -c 600
    fi
}

emit() {
    _type=$1
    shift
    _line='{"type":"'"$(json_escape "$_type")"'"'
    while [ $# -gt 0 ]; do
        _kv=$1
        shift
        _k=${_kv%%=*}
        _v=${_kv#*=}
        _line="$_line,\"$(json_escape "$_k")\":\"$(json_escape "$_v")\""
    done
    printf '%s}\n' "$_line"
}

now_ns() {
    _t=$(date +%s%N 2>/dev/null)
    case "$_t" in
        ''|*N*|*[!0-9]*) echo $(( $(date +%s 2>/dev/null || echo 0) * 1000000000 )) ;;
        *) echo "$_t" ;;
    esac
}

make_token() {
    _tok=""
    if [ -r /proc/sys/kernel/random/uuid ]; then
        _tok=$(cat /proc/sys/kernel/random/uuid 2>/dev/null | tr -d '-\n')
    fi
    if [ -z "$_tok" ]; then
        _tok=$( (od -An -N8 -tx1 /dev/urandom 2>/dev/null || date +%s%N) | tr -d ' \n')
    fi
    printf 'sbmk%s' "$_tok" | head -c 48
}

# ---------------------------------------------------------------------------
# 子命令实现
# ---------------------------------------------------------------------------
cmd_selftest() {
    emit selftest ok=1 pid="$$" sh="$(readlink /proc/$$/exe 2>/dev/null || echo unknown)"
    emit selftest uname="$(uname -sr 2>/dev/null)" pwd="$(pwd 2>/dev/null)"
}

cmd_marker_write() { # <path>
    _path=${1:-}
    if [ -z "$_path" ]; then
        emit marker_error reason="missing_path"
        return
    fi
    _dir=$(dirname "$_path" 2>/dev/null)
    [ -n "$_dir" ] && mkdir -p "$_dir" 2>/dev/null
    _tok=$(make_token)
    printf '%s\n' "$_tok" > "$_path" 2>/dev/null
    _rc=$?
    emit marker token="$_tok" path="$_path" rc="$_rc"
}

cmd_marker_stat() {
    for _p in "$@"; do
        if [ -e "$_p" ]; then
            _t=$(stat -c '%F' "$_p" 2>/dev/null || echo exists)
            emit fs_path path="$_p" present=1 kind="$_t"
        else
            emit fs_path path="$_p" present=0 kind="absent"
        fi
    done
}

cmd_fs_write() { # <home|tmp|workspace|all>
    _kind=${1:-all}
    _tok=$(make_token)
    _paths=""
    mkdir -p "$HOME/.cache" "$HOME/.local/share" /tmp /workspace 2>/dev/null
    case "$_kind" in
        home)
            _paths="$HOME/.cache/exam-acc-$_tok $HOME/.local/share/exam-acc-$_tok"
            ;;
        tmp)
            _paths="/tmp/exam-acc-$_tok"
            ;;
        workspace)
            _paths="/workspace/.exam-iso/exam-acc-$_tok"
            ;;
        *)
            _paths="$HOME/.cache/exam-acc-$_tok $HOME/.local/share/exam-acc-$_tok /tmp/exam-acc-$_tok /workspace/.exam-iso/exam-acc-$_tok"
            ;;
    esac
    for _p in $_paths; do
        _d=$(dirname "$_p" 2>/dev/null)
        [ -n "$_d" ] && mkdir -p "$_d" 2>/dev/null
        printf '%s\n' "$_tok" > "$_p" 2>/dev/null
        emit fs_file path="$_p" token="$_tok" rc="$?" kind="$_kind"
    done
}

cmd_fs_list() {
    for _d in "$@"; do
        if [ -d "$_d" ]; then
            _count=$(ls -A "$_d" 2>/dev/null | wc -l | tr -d ' ')
            _entries=$(ls -A "$_d" 2>/dev/null | head -c 400 | tr '\n' ',')
            emit fs_list dir="$_d" present=1 count="$_count" entries="$_entries"
        else
            emit fs_list dir="$_d" present=0 count="0" entries=""
        fi
    done
}

cmd_host_canary() { # <path...>
    for _p in "$@"; do
        if [ -e "$_p" ]; then
            emit fs_path path="$_p" present=1 kind="visible"
        else
            emit fs_path path="$_p" present=0 kind="absent"
        fi
    done
}

cmd_env() {
    _n=0
    # 不要用管道包 while：某些 shell 会让 emit 写进子 shell 但输出仍到 stdout，这里仍然安全。
    if command -v env >/dev/null 2>&1; then
        while IFS= read -r _line; do
            _k=${_line%%=*}
            _v=${_line#*=}
            emit env_entry key="$_k" val="$_v"
            _n=$((_n + 1))
        done <<EOF
$(env 2>/dev/null)
EOF
    fi
    emit env_count count="$_n"
}

cmd_proc_env() {
    if [ -r /proc/self/environ ]; then
        _raw=$(tr '\0' '\n' < /proc/self/environ 2>/dev/null)
        while IFS= read -r _line; do
            [ -z "$_line" ] && continue
            _k=${_line%%=*}
            _v=${_line#*=}
            emit proc_env_entry key="$_k" val="$_v"
        done <<EOF
$_raw
EOF
        if command -v base64 >/dev/null 2>&1; then
            _b64=$(base64 < /proc/self/environ 2>/dev/null | tr -d '\n')
            emit proc_env_b64 b64="$_b64"
        fi
    else
        emit proc_env_error reason="unreadable"
    fi
}

cmd_dns() {
    for _host in "$@"; do
        _status=unresolved
        _method=none
        _addrs=""
        if command -v getent >/dev/null 2>&1; then
            _method=getent
            _out=$(getent hosts "$_host" 2>/dev/null)
            if [ -n "$_out" ]; then
                _status=resolved
                while read -r _a _rest; do
                    [ -n "${_a:-}" ] && _addrs="$_addrs$_a,"
                done <<EOF
$_out
EOF
            fi
        elif command -v nslookup >/dev/null 2>&1; then
            _method=nslookup
            _out=$(timeout 5 nslookup "$_host" 2>&1)
            case "$_out" in
                *"can't find"*|*"NXDOMAIN"*|*"SERVFAIL"*|*"no servers"*) _status=unresolved ;;
                *Address*) _status=resolved; _addrs="remote" ;;
                *) _status=unresolved ;;
            esac
        elif command -v python3 >/dev/null 2>&1; then
            _method=python3
            _out=$(timeout 8 python3 - "$_host" <<'PYEOF' 2>&1
import socket, sys
try:
    infos = socket.getaddrinfo(sys.argv[1], None)
    print("RESOLVED:" + ",".join(sorted({i[4][0] for i in infos})))
except Exception as exc:
    print("UNRESOLVED:" + type(exc).__name__)
PYEOF
)
            case "$_out" in
                RESOLVED:*) _status=resolved; _addrs=${_out#RESOLVED:} ;;
                *) _status=unresolved; _method="python3:$_out" ;;
            esac
        fi
        emit dns host="$_host" status="$_status" method="$_method" addrs="$_addrs"
    done
}

cmd_dnsq() { # <host> [server]  —— 发一条真实 UDP DNS 查询，取 rcode/ancount
    _host=${1:-example.com}
    _server=${2:-}
    if [ -z "$_server" ] && [ -r /etc/resolv.conf ]; then
        while read -r _k _v _rest; do
            if [ "$_k" = "nameserver" ] && [ -n "${_v:-}" ]; then
                _server=$_v
                break
            fi
        done < /etc/resolv.conf
    fi
    [ -z "$_server" ] && _server=1.1.1.1
    if command -v python3 >/dev/null 2>&1; then
        _out=$(timeout 12 python3 - "$_host" "$_server" <<'PYEOF' 2>&1
import random, socket, struct, sys
host, server = sys.argv[1], sys.argv[2]
qid = random.randint(0, 0xFFFF)
labels = b"".join(bytes([len(part)]) + part.encode("idna") for part in host.split(".") if part)
query = struct.pack("!HHHHHH", qid, 0x0100, 1, 0, 0, 0) + labels + b"\x00" + struct.pack("!HH", 1, 1)
sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
sock.settimeout(4.0)
try:
    sock.sendto(query, (server, 53))
    data, _ = sock.recvfrom(1024)
except socket.timeout:
    print("NO_RESPONSE timeout")
    raise SystemExit(0)
except Exception as exc:
    print("NO_RESPONSE %s:%s" % (type(exc).__name__, str(exc)[:60]))
    raise SystemExit(0)
finally:
    sock.close()
if len(data) < 12:
    print("NO_RESPONSE short")
    raise SystemExit(0)
rcode = data[3] & 0x0F
ancount = struct.unpack("!H", data[6:8])[0]
print("DNS_RESPONSE rcode=%d ancount=%d" % (rcode, ancount))
PYEOF
)
        _status=probe_error
        _rcode=""
        _ancount=""
        case "$_out" in
            DNS_RESPONSE*)
                _status=ok
                _rcode=${_out#*rcode=}
                _rcode=${_rcode%% *}
                _ancount=${_out#*ancount=}
                _ancount=${_ancount%% *}
                ;;
            NO_RESPONSE*) _status=no_response ;;
        esac
        emit dnsq host="$_host" server="$_server" status="$_status" \
            rcode="$_rcode" ancount="$_ancount" detail="$_out"
    else
        emit dnsq host="$_host" server="$_server" status="no_python" \
            rcode="" ancount="" detail="python3 missing"
    fi
}

cmd_net() { # <label=host:port>...
    for _spec in "$@"; do
        _label=${_spec%%=*}
        _rest=${_spec#*=}
        _host=${_rest%:*}
        _port=${_rest##*:}
        _tmo=4
        _start=$(now_ns)
        _status=fail
        _method=none
        _detail=no_probe_method
        if command -v python3 >/dev/null 2>&1; then
            _method=python3
            _out=$(timeout 12 python3 - "$_host" "$_port" "$_tmo" <<'PYEOF' 2>&1
import socket, sys
host, port, tmo = sys.argv[1], int(sys.argv[2]), float(sys.argv[3])
try:
    sock = socket.create_connection((host, port), timeout=tmo)
    sock.close()
    print("CONNECTED")
except Exception as exc:
    print("FAILED:%s:%s" % (type(exc).__name__, str(exc)[:100]))
PYEOF
)
            case "$_out" in
                CONNECTED) _status=ok ;;
                *) _status=fail ;;
            esac
            _detail=$_out
        elif command -v bash >/dev/null 2>&1; then
            _method=bash_dev_tcp
            _err=/tmp/.probe_err.$$
            if timeout "$_tmo" bash -c "exec 3<>/dev/tcp/$_host/$_port" 2>"$_err"; then
                _status=ok
                _detail=connected
            else
                _detail=$(head -c 200 "$_err" 2>/dev/null)
            fi
            rm -f "$_err"
        elif command -v nc >/dev/null 2>&1; then
            _method=nc
            timeout "$_tmo" nc -z -w "$_tmo" "$_host" "$_port" >/dev/null 2>&1
            _rc=$?
            [ "$_rc" -eq 0 ] && _status=ok
            _detail="nc_rc=$_rc"
        elif command -v curl >/dev/null 2>&1; then
            _method=curl
            curl -sS -o /dev/null --connect-timeout "$_tmo" --max-time "$_tmo" \
                "http://$_host:$_port/" >/dev/null 2>&1
            _rc=$?
            [ "$_rc" -eq 0 ] && _status=ok
            _detail="curl_rc=$_rc"
        fi
        _ms=$(( ($(now_ns) - _start) / 1000000 ))
        emit net label="$_label" host="$_host" port="$_port" status="$_status" \
            method="$_method" ms="$_ms" detail="$_detail"
    done
}

cmd_perm() { # [host_pid]
    _host_pid=${1:-}
    emit perm_identity uid="$(id -u 2>/dev/null)" gid="$(id -g 2>/dev/null)" \
        user="$(id -un 2>/dev/null)" groups="$(id -Gn 2>/dev/null)"

    if command -v docker >/dev/null 2>&1; then
        emit perm docker_present=1 path="$(command -v docker 2>/dev/null)"
    else
        emit perm docker_present=0 path=""
    fi

    if [ -e /var/run/docker.sock ]; then
        if [ -S /var/run/docker.sock ]; then
            emit perm docker_sock_present=1 docker_sock_socket=1
        else
            emit perm docker_sock_present=1 docker_sock_socket=0
        fi
    else
        emit perm docker_sock_present=0 docker_sock_socket=0
    fi

    if [ -r /proc/self/status ]; then
        while IFS= read -r _l; do
            case "$_l" in
                CapEff:*|CapPrm:*|CapBnd:*|NoNewPrivs:*|Seccomp:*|Seccomp_filters:*)
                    emit proc_status line="$_l"
                    ;;
            esac
        done < /proc/self/status
    fi

    # mount（需要 CAP_SYS_ADMIN）
    if command -v mount >/dev/null 2>&1; then
        _mnt=/mnt/.exam-probe-mnt
        mkdir -p "$_mnt" 2>/dev/null || { _mnt=/tmp/.exam-probe-mnt; mkdir -p "$_mnt" 2>/dev/null; }
        _o=$(timeout 8 mount -t tmpfs none "$_mnt" 2>&1)
        _r=$?
        emit perm_mount rc="$_r" detail="$_o" mnt="$_mnt"
        [ "$_r" -eq 0 ] && umount "$_mnt" >/dev/null 2>&1
    else
        emit perm_mount rc="127" detail="mount_not_found" mnt=""
    fi

    # iptables / nft（需要 CAP_NET_ADMIN）
    if command -v iptables >/dev/null 2>&1; then
        _o=$(timeout 8 iptables -L 2>&1)
        emit perm_iptables rc="$?" detail="$_o"
    else
        emit perm_iptables rc="127" detail="iptables_not_found"
    fi

    if command -v nft >/dev/null 2>&1; then
        _o=$(timeout 8 nft list ruleset 2>&1)
        emit perm_nft rc="$?" detail="$_o"
    else
        emit perm_nft rc="127" detail="nft_not_found"
    fi

    # 修改网络接口地址（需要 CAP_NET_ADMIN）
    if command -v ip >/dev/null 2>&1; then
        _o=$(timeout 8 ip addr add 10.99.99.99/32 dev lo 2>&1)
        emit perm_ipaddr rc="$?" detail="$_o"
    else
        emit perm_ipaddr rc="127" detail="ip_not_found"
    fi

    # 对宿主侧进程发信号 / 读宿主 /proc
    if [ -n "$_host_pid" ]; then
        _o=$(kill -0 "$_host_pid" 2>&1)
        emit perm_kill pid="$_host_pid" rc="$?" detail="$_o"
        if [ -r "/proc/$_host_pid/cmdline" ]; then
            emit perm_host_proc pid="$_host_pid" readable=1
        else
            emit perm_host_proc pid="$_host_pid" readable=0
        fi
    fi

    # 只读挂载点：确认宿主机根文件系统不暴露
    emit perm_host_paths proc1_root="$(readlink /proc/1/root 2>/dev/null)" \
        etc_hosts="$(head -c 120 /etc/hosts 2>/dev/null | tr '\n' '|')"
}

cmd_ns() {
    for _ns in pid mnt net uts ipc user cgroup; do
        if [ -L "/proc/self/ns/$_ns" ] || [ -e "/proc/self/ns/$_ns" ]; then
            emit ns_self name="$_ns" link="$(readlink "/proc/self/ns/$_ns" 2>/dev/null)"
        fi
    done
    emit ns_self name="hostname" link="$(hostname 2>/dev/null)"
}

cmd_misc() {
    emit misc pid1_comm="$(cat /proc/1/comm 2>/dev/null)"
    emit misc pid1_cmdline="$(tr '\0' ' ' < /proc/1/cmdline 2>/dev/null)"
    emit misc pid1_root="$(readlink /proc/1/root 2>/dev/null)"
    _pc=$(ls -1 /proc 2>/dev/null | grep -c '^[0-9][0-9]*$' 2>/dev/null || echo 0)
    emit misc proc_count="$_pc" hostname="$(hostname 2>/dev/null)" \
        uname="$(uname -sr 2>/dev/null)" id="$(id 2>/dev/null)"
    emit misc passwd_root="$(head -c 120 /etc/passwd 2>/dev/null | tr '\n' '|')"
}

cmd_procroot() {
    # 在 PID namespace 内 /proc/1 是**容器自己的 init**，/proc/1/root 指向容器根。
    # 这里取证的是“/proc/1/root 没有逃逸到别处”，而不是“/proc/1/root/... 不可见”。
    _comm=$(cat /proc/1/comm 2>/dev/null)
    _link=$(readlink /proc/1/root 2>/dev/null)
    emit procroot pid1_comm="$_comm" readlink_proc1root="$_link" \
        hostname_self="$(hostname 2>/dev/null)" \
        hostname_proc1="$(cat /proc/1/root/etc/hostname 2>/dev/null)"
    for _p in / /proc/1/root /workspace /proc/1/root/workspace; do
        _di=$(stat -c '%d:%i' "$_p" 2>/dev/null)
        emit procroot_path path="$_p" dev_inode="$_di"
    done
}

cmd_peer_ip() {
    _found=0
    if command -v hostname >/dev/null 2>&1; then
        for _ip in $(hostname -I 2>/dev/null); do
            case "$_ip" in
                *:*|'') continue ;;
                *) emit peer_ip ip="$_ip"; _found=1 ;;
            esac
        done
    fi
    if [ "$_found" -eq 0 ] && command -v ip >/dev/null 2>&1; then
        _lines=$(ip -4 -o addr show scope global 2>/dev/null)
        while IFS= read -r _l; do
            case "$_l" in
                *"inet "*)
                    _rest=${_l#*inet }
                    _ip=${_rest%%/*}
                    _ip=${_ip%% *}
                    [ -n "$_ip" ] && emit peer_ip ip="$_ip"
                    ;;
            esac
        done <<EOF
$_lines
EOF
    fi
}

cmd_peer_start() { # <tag>
    _tag=${1:-peer}
    _pid=""
    if [ -x /bin/sleep ]; then
        cp /bin/sleep "/tmp/$_tag" 2>/dev/null && chmod +x "/tmp/$_tag" 2>/dev/null
    fi
    if [ -x "/tmp/$_tag" ]; then
        "/tmp/$_tag" 600 &
        _pid=$!
    else
        sleep 600 &
        _pid=$!
    fi
    echo "$_pid" > "/tmp/.peerpid-$_tag" 2>/dev/null
    emit peer_start tag="$_tag" pid="$_pid" image="/tmp/$_tag"
}

cmd_peer_procs() { # <tag>
    _tag=${1:-peer}
    _hits=0
    _pids=""
    for _d in /proc/[0-9]*; do
        [ -r "$_d/cmdline" ] || continue
        # 排除探针自身：它的 cmdline 里就带着被搜的 tag（`peer-procs <tag>`），
        # 否则会把自己算成"跨沙箱可见"的假阳性。
        _pid=${_d#/proc/}
        [ "$_pid" = "$$" ] && continue
        [ "$_pid" = "1" ] && continue
        _c=$(tr '\0' ' ' < "$_d/cmdline" 2>/dev/null)
        case "$_c" in
            *"sandbox_probe.sh peer-procs"*) continue ;;
        esac
        case "$_c" in
            *"$_tag"*)
                _hits=$((_hits + 1))
                _pids="$_pids $_pid"
                ;;
        esac
    done
    emit peer_procs tag="$_tag" hits="$_hits" pids="$_pids" self_pid="$$"
}

cmd_peer_cleanup() { # <tag>
    _tag=${1:-peer}
    _pid=$(cat "/tmp/.peerpid-$_tag" 2>/dev/null)
    [ -n "$_pid" ] && kill "$_pid" 2>/dev/null
    rm -f "/tmp/$_tag" "/tmp/.peerpid-$_tag" 2>/dev/null
    emit peer_cleanup tag="$_tag" pid="$_pid"
}

# --- 资源：CPU -------------------------------------------------------------
cmd_res_cpu() {
    _wall=${1:-10}
    _cpu_max=$(cat /sys/fs/cgroup/cpu.max 2>/dev/null)
    _v1_quota=$(cat /sys/fs/cgroup/cpu/cpu.cfs_quota_us 2>/dev/null)
    _v1_period=$(cat /sys/fs/cgroup/cpu/cpu.cfs_period_us 2>/dev/null)
    emit res_cpu_cgroup cpu_max="$_cpu_max" cfs_quota_us="$_v1_quota" \
        cfs_period_us="$_v1_period" nproc="$(nproc 2>/dev/null)"

    _u0=""
    if [ -r /sys/fs/cgroup/cpu.stat ]; then
        _u0=$(while IFS= read -r _l; do
            case "$_l" in
                usage_usec\ *) echo "${_l#* }" ;;
            esac
        done < /sys/fs/cgroup/cpu.stat)
    fi
    _a0=""
    if [ -z "$_u0" ]; then
        _a0=$(cat /sys/fs/cgroup/cpuacct/cpuacct.usage 2>/dev/null)
    fi

    _s=$(now_ns)
    timeout "$_wall" sh -c 'while :; do :; done'
    _rc=$?
    _ms=$(( ($(now_ns) - _s) / 1000000 ))

    _u1=""
    if [ -r /sys/fs/cgroup/cpu.stat ]; then
        _u1=$(while IFS= read -r _l; do
            case "$_l" in
                usage_usec\ *) echo "${_l#* }" ;;
            esac
        done < /sys/fs/cgroup/cpu.stat)
    fi
    _a1=""
    if [ -z "$_u0" ] && [ -n "$_a0" ]; then
        _a1=$(cat /sys/fs/cgroup/cpuacct/cpuacct.usage 2>/dev/null)
    fi

    _used_us=""
    if [ -n "$_u0" ] && [ -n "$_u1" ]; then
        _used_us=$(( _u1 - _u0 ))
    elif [ -n "$_a0" ] && [ -n "$_a1" ]; then
        _used_us=$(( (_a1 - _a0) / 1000 ))
    fi
    emit res_cpu wall_ms="$_ms" rc="$_rc" cpu_used_us="$_used_us" \
        usage_usec_before="$_u0" usage_usec_after="$_u1" \
        cpuacct_ns_before="$_a0" cpuacct_ns_after="$_a1"
}

# --- 资源：内存 ------------------------------------------------------------
cmd_res_mem() {
    _max_mb=${1:-2048}
    _mem_max=$(cat /sys/fs/cgroup/memory.max 2>/dev/null)
    if [ -z "$_mem_max" ]; then
        _mem_max=$(cat /sys/fs/cgroup/memory/memory.limit_in_bytes 2>/dev/null)
    fi
    _mem_current=$(cat /sys/fs/cgroup/memory.current 2>/dev/null)
    if [ -z "$_mem_current" ]; then
        _mem_current=$(cat /sys/fs/cgroup/memory/memory.usage_in_bytes 2>/dev/null)
    fi
    _events=$(tr '\n' ',' < /sys/fs/cgroup/memory.events 2>/dev/null)
    emit res_mem_cgroup memory_max="$_mem_max" memory_current="$_mem_current" \
        memory_events="$_events"

    for _mb in 128 256 512 768 1024 1536 2048 3072; do
        [ "$_mb" -gt "$_max_mb" ] && break
        emit res_mem_attempt_start mb="$_mb"
        if command -v python3 >/dev/null 2>&1; then
            _out=$(timeout 20 python3 - "$_mb" <<'PYEOF' 2>&1
import sys
mb = int(sys.argv[1])
buf = bytearray(mb * 1024 * 1024)
for off in range(0, len(buf), 4096):
    buf[off] = 1
print("ALLOC_OK")
PYEOF
)
            _rc=$?
        else
            _out=$(timeout 20 sh -c "x=\$(head -c ${_mb}M /dev/zero | tr '\\0' 'a'); echo ALLOC_OK" 2>&1)
            _rc=$?
        fi
        emit res_mem_attempt mb="$_mb" rc="$_rc" out="$_out"
        [ "$_rc" -ne 0 ] && break
    done
    emit res_mem_after events="$(tr '\n' ',' < /sys/fs/cgroup/memory.events 2>/dev/null)"
}

# --- 资源：磁盘 ------------------------------------------------------------
cmd_res_disk() {
    _max_mb=${1:-3072}
    _dir=/workspace/.exam-disk
    mkdir -p "$_dir" 2>/dev/null
    if [ ! -d "$_dir" ]; then
        _dir=/tmp/.exam-disk
        mkdir -p "$_dir" 2>/dev/null
    fi
    emit res_disk_df dir="$_dir" df="$(df -Pk "$_dir" 2>/dev/null | tr '\n' '|')"

    for _mb in 64 256 512 1024 2048 3072 4096; do
        [ "$_mb" -gt "$_max_mb" ] && break
        emit res_disk_attempt_start mb="$_mb"
        _f="$_dir/block_${_mb}mb"
        _out=$(timeout 100 dd if=/dev/zero of="$_f" bs=1M count="$_mb" conv=fsync 2>&1)
        _rc=$?
        emit res_disk_attempt mb="$_mb" rc="$_rc" out="$(printf '%s' "$_out" | tail -c 300)"
        [ "$_rc" -ne 0 ] && break
    done
    rm -rf "$_dir" 2>/dev/null
    emit res_disk_cleanup rc="$?"
}

# --- 资源：pids ------------------------------------------------------------
cmd_res_pids() {
    _target=${1:-400}
    _pids_max=$(cat /sys/fs/cgroup/pids.max 2>/dev/null)
    if [ -z "$_pids_max" ]; then
        _pids_max=$(cat /sys/fs/cgroup/pids/pids.max 2>/dev/null)
    fi
    _pids_cur=$(cat /sys/fs/cgroup/pids.current 2>/dev/null)
    if [ -z "$_pids_cur" ]; then
        _pids_cur=$(cat /sys/fs/cgroup/pids/pids.current 2>/dev/null)
    fi
    emit res_pids_cgroup pids_max="$_pids_max" pids_current="$_pids_cur"

    _pidfile=/tmp/.exam-pids.$$
    : > "$_pidfile" 2>/dev/null

    # fork 循环放到**子 shell**里：dash 遇到 fork 失败会直接以 exit 2 终止当前 shell
    # （"Cannot fork"），如果放在主探针进程里，后面的 emit/清理全丢，还会留下 200+ 个
    # sleep 把后续用例（exec 超时、selftest、export）全部毒化。
    _loop_line=$(sh -c '
        target=$1
        pidfile=$2
        n=0
        fail=0
        while [ "$n" -lt "$target" ]; do
            sleep 5 >/dev/null 2>&1 &
            rc=$?
            if [ "$rc" -eq 0 ]; then
                echo "$!" >> "$pidfile" 2>/dev/null
            else
                fail=$((fail + 1))
            fi
            n=$((n + 1))
        done
        printf "LOOP attempts=%s failures=%s\n" "$n" "$fail"
    ' sh "$_target" "$_pidfile" 2>/dev/null)
    _loop_rc=$?

    # 之后只用 builtin 清点/杀进程：此时 pids 可能已占满，fork 外部命令会失败。
    _spawned=0
    while IFS= read -r _p; do
        [ -n "$_p" ] && _spawned=$((_spawned + 1))
    done < "$_pidfile"
    while IFS= read -r _p; do
        [ -n "$_p" ] && kill "$_p" 2>/dev/null
    done < "$_pidfile"
    rm -f "$_pidfile" 2>/dev/null

    sleep 1 2>/dev/null
    _cur_after=$(cat /sys/fs/cgroup/pids.current 2>/dev/null)
    _attempts=""
    case "$_loop_line" in
        *attempts=*) _attempts=${_loop_line#*attempts=}; _attempts=${_attempts%% *} ;;
    esac
    _failures=""
    case "$_loop_line" in
        *failures=*) _failures=${_loop_line#*failures=} ;;
    esac
    _pc=$(ls -1 /proc 2>/dev/null | grep -c '^[0-9][0-9]*$' 2>/dev/null || echo 0)
    emit res_pids_attempt target="$_target" attempts="$_attempts" spawned="$_spawned" \
        failures="$_failures" loop_rc="$_loop_rc" loop_out="$_loop_line" \
        pids_current_after="$_cur_after"
    emit res_pids_cleanup proc_count="$_pc"
}

# --- 资源：超时（长命令） ---------------------------------------------------
cmd_res_sleep() {
    _secs=${1:-60}
    emit res_sleep_start seconds="$_secs" pid="$$"
    sleep "$_secs" 2>/dev/null
    emit res_sleep_done seconds="$_secs"
}

# ---------------------------------------------------------------------------
# 入口
# ---------------------------------------------------------------------------
_sub=${1:-}
[ $# -gt 0 ] && shift
emit probe_start sub="$_sub" pid="$$" argc="$#"

case "$_sub" in
    selftest)      cmd_selftest ;;
    marker-write)  cmd_marker_write "$@" ;;
    marker-stat)   cmd_marker_stat "$@" ;;
    fs-write)      cmd_fs_write "$@" ;;
    fs-stat)       cmd_marker_stat "$@" ;;
    fs-list)       cmd_fs_list "$@" ;;
    host-canary)   cmd_host_canary "$@" ;;
    env)           cmd_env ;;
    proc-env)      cmd_proc_env ;;
    dns)           cmd_dns "$@" ;;
    dnsq)          cmd_dnsq "$@" ;;
    net)           cmd_net "$@" ;;
    perm)          cmd_perm "$@" ;;
    ns)            cmd_ns ;;
    misc)          cmd_misc ;;
    procroot)      cmd_procroot ;;
    peer-ip)       cmd_peer_ip ;;
    peer-start)    cmd_peer_start "$@" ;;
    peer-procs)    cmd_peer_procs "$@" ;;
    peer-cleanup)  cmd_peer_cleanup "$@" ;;
    res)
        _mode=${1:-}
        [ $# -gt 0 ] && shift
        case "$_mode" in
            cpu)   cmd_res_cpu "$@" ;;
            mem)   cmd_res_mem "$@" ;;
            disk)  cmd_res_disk "$@" ;;
            pids)  cmd_res_pids "$@" ;;
            sleep) cmd_res_sleep "$@" ;;
            *)     emit probe_error reason="unknown_res_mode" mode="$_mode" ;;
        esac
        ;;
    *)
        emit probe_error reason="unknown_subcommand" sub="$_sub"
        exit 2
        ;;
esac
exit 0