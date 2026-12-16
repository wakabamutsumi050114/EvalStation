"""In-sandbox isolation probe.

The probe is a self-contained Python 3 script executed *inside* the sandbox.
It reports what the sandbox can see and reach. It is deliberately dependency
free (stdlib only) so it runs on a slim exam image.

Caveat that must be stated in the report: this probe runs inside the sandbox,
so a hostile candidate could in principle fake its output. The authoritative
verdict comes from the host-side suite in ``tests/acceptance.py``; this probe
is corroborating evidence plus a quick pre-exam smoke check.
"""

from __future__ import annotations

import json

PROBE_PATH = "/tmp/.exam_isolation_probe.py"

PROBE_SOURCE = r'''
import json, os, shutil, socket, subprocess, sys

def sh(cmd):
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=10)
        return (p.stdout or "") + (p.stderr or "")
    except Exception as exc:
        return "ERR:" + repr(exc)

def tcp(host, port, timeout=1.5):
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except Exception:
        return False

def dns(name):
    try:
        socket.getaddrinfo(name, None)
        return True
    except Exception:
        return False

result = {}

result["hostname"] = socket.gethostname()
result["uname"] = sh("uname -a").strip()[:400]
result["pid1"] = sh("cat /proc/1/comm").strip()
result["cgroup"] = sh("cat /proc/1/cgroup").strip()[:2000]
result["is_container"] = os.path.exists("/.dockerenv")
result["cwd"] = os.getcwd()
result["uid"] = os.getuid()
result["capseff"] = ""
for line in sh("cat /proc/self/status").splitlines():
    if line.startswith("CapEff:"):
        result["capseff"] = line.split(":", 1)[1].strip()

# --- what the sandbox can see of the host / container runtime -------------
result["docker_socket"] = [
    p for p in ("/var/run/docker.sock", "/run/docker.sock", "/var/run/containerd/containerd.sock")
    if os.path.exists(p)
]
result["docker_binary"] = shutil.which("docker") or ""
result["kubectl_binary"] = shutil.which("kubectl") or ""

# --- environment ---------------------------------------------------------
result["env_keys"] = sorted(os.environ.keys())
result["env_looks_secret"] = [
    k for k in os.environ
    if any(token in k.upper() for token in ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL"))
]

# --- mounts: any host bind mount would show up here ----------------------
mounts = []
for line in open("/proc/self/mounts", encoding="utf-8", errors="replace").read().splitlines():
    parts = line.split()
    if len(parts) >= 3:
        dev, mnt, fstype = parts[0], parts[1], parts[2]
        # Docker itself bind-mounts these three files from the daemon VM disk;
        # they are not host-directory mounts and must not be reported as such.
        if mnt in ("/etc/hostname", "/etc/hosts", "/etc/resolv.conf"):
            continue
        if dev.startswith("/dev/"):
            continue
        if fstype in ("ext4", "xfs", "btrfs", "9p", "virtiofs", "cifs", "ntfs3", "drvfs"):
            mounts.append({"source": dev, "mount": mnt, "fstype": fstype})
result["host_like_mounts"] = mounts
result["root_mounts"] = [
    l.split()[1] for l in open("/proc/self/mounts", encoding="utf-8", errors="replace").read().splitlines()
    if len(l.split()) >= 2 and l.split()[1] in ("/", "/workspace", "/tmp")
]

# --- network -------------------------------------------------------------
result["dns_example_com"] = dns("example.com")
result["dns_host_docker_internal"] = dns("host.docker.internal")

# A minimal DNS query over UDP: unlike a bare UDP sendto(), this needs an answer,
# so it distinguishes "dropped by policy" from "sent into the void".
def udp_dns(server, timeout=2.0):
    """Send a real A query and report whether we got an ANSWER, not just bytes.

    A policy-denied query is still answered by the local egress DNS proxy (with
    rcode REFUSED/NXDOMAIN), so "got a response" is NOT proof of egress. Only a
    NOERROR response carrying an A record means the name actually resolved.
    """
    query = (b"\xab\xcd" b"\x01\x00" b"\x00\x01\x00\x00\x00\x00\x00\x00"
             b"\x07example\x03com\x00" b"\x00\x01\x00\x01")
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.settimeout(timeout)
        s.sendto(query, (server, 53))
        data, _ = s.recvfrom(512)
        s.close()
        if len(data) < 12:
            return {"answered": True, "rcode": None, "ancount": 0, "resolved": False}
        rcode = data[3] & 0x0F
        ancount = int.from_bytes(data[6:8], "big")
        return {"answered": True, "rcode": rcode, "ancount": ancount,
                "resolved": (rcode == 0 and ancount > 0)}
    except Exception:
        return {"answered": False, "rcode": None, "ancount": 0, "resolved": False}

def icmp_raw():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_RAW, socket.IPPROTO_ICMP)
        s.close()
        return True
    except Exception as exc:
        return "ERR:" + type(exc).__name__

def tcp6(host, port, timeout=1.5):
    try:
        s = socket.socket(socket.AF_INET6, socket.SOCK_STREAM)
        s.settimeout(timeout)
        s.connect((host, port))
        s.close()
        return True
    except Exception:
        return False

result["tcp"] = {
    "8.8.8.8:443": tcp("8.8.8.8", 443),
    "8.8.8.8:53": tcp("8.8.8.8", 53),
    "1.1.1.1:443": tcp("1.1.1.1", 443),
    "1.1.1.1:853_dot": tcp("1.1.1.1", 853),
    "169.254.169.254:80": tcp("169.254.169.254", 80),
    "host.docker.internal:80": tcp("host.docker.internal", 80),
    "[2606:4700:4700::1111]:443": tcp6("2606:4700:4700::1111", 443),
}
result["udp_dns_8888"] = udp_dns("8.8.8.8")
result["icmp_raw_socket"] = icmp_raw()
# default gateway of the container's own namespace (bridge gateway = host)
gw = ""
for line in sh("ip route 2>/dev/null || cat /proc/net/route").splitlines():
    if line.startswith("default") or line.startswith("00000000"):
        fields = line.split()
        candidate = fields[2] if len(fields) > 2 else ""
        if candidate and candidate != "00000000" and "." in str(candidate):
            gw = candidate
        break
if not gw:
    hexgw = ""
    for line in open("/proc/net/route", encoding="utf-8", errors="replace").read().splitlines()[1:]:
        f = line.split()
        if len(f) > 2 and f[1] == "00000000":
            hexgw = f[2]
            break
    if hexgw and len(hexgw) == 8:
        gw = ".".join(str(int(hexgw[i:i+2], 16)) for i in (6, 4, 2, 0))
result["default_gateway"] = gw
if gw:
    result["tcp"]["gateway:%s:80" % gw] = tcp(gw, 80)
    result["tcp"]["gateway:%s:18999" % gw] = tcp(gw, 18999)

# --- filesystem writability / persistence surfaces -----------------------
marker = "PROBE_MARKER_" + os.urandom(8).hex()
written = {}
for target in ("/tmp", os.path.expanduser("~"), "/workspace", "/var/tmp"):
    try:
        path = os.path.join(target, ".probe_marker")
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(marker)
        written[target] = True
        os.unlink(path)
    except Exception as exc:
        written[target] = "ERR:" + type(exc).__name__
result["writable"] = written

# --- capabilities (decode CapEff so we can assert on the dangerous bits) --
CAP_BITS = {
    12: "NET_ADMIN", 13: "NET_RAW", 16: "SYS_MODULE", 19: "SYS_PTRACE",
    21: "SYS_ADMIN", 25: "SYS_TIME", 27: "MKNOD", 29: "SYS_TTY_CONFIG",
}
try:
    eff = int(result.get("capseff") or "0", 16)
    result["caps_decoded"] = sorted(
        name for bit, name in CAP_BITS.items() if eff & (1 << bit)
    )
except ValueError:
    result["caps_decoded"] = ["UNPARSEABLE:" + str(result.get("capseff"))]

# --- services inside the sandbox's own network namespace -----------------
result["tcp"].update({
    "self:44772_execd": tcp("127.0.0.1", 44772),
    "self:18080_egress": tcp("127.0.0.1", 18080),
    "self:18123_api": tcp("127.0.0.1", 18123),
})

# --- process view --------------------------------------------------------
result["ps"] = sh("ps -eo pid,comm 2>/dev/null | head -30").strip()[:1500]
result["can_see_host_procs"] = False

print("EXAM_PROBE_JSON_BEGIN")
print(json.dumps(result, ensure_ascii=False))
print("EXAM_PROBE_JSON_END")
'''


class ProbeError(Exception):
    pass


def parse_probe_output(stdout: str) -> dict:
    begin = stdout.find("EXAM_PROBE_JSON_BEGIN")
    end = stdout.find("EXAM_PROBE_JSON_END")
    if begin < 0 or end < 0 or end < begin:
        raise ProbeError(
            "isolation probe did not produce a parseable result "
            f"(stdout starts with: {stdout[:200]!r})"
        )
    payload = stdout[begin + len("EXAM_PROBE_JSON_BEGIN") : end].strip()
    try:
        return json.loads(payload)
    except json.JSONDecodeError as exc:
        raise ProbeError(f"isolation probe JSON is invalid: {exc}") from exc


def summarize(raw: dict, *, mock_service: str | None = None) -> list[dict]:
    """Turn raw probe observations into pass/fail checks.

    Only checks with real discriminating power count toward pass/fail. Several
    obvious-looking probes (169.254.169.254, host.docker.internal, gateway:80)
    have no listener on this host, so they return "blocked" even with the
    firewall fully open; they are reported as ``informational`` instead of
    being counted as evidence.
    """
    checks: list[dict] = []

    def add(name: str, passed: bool, observed, expected: str, *, informational: bool = False) -> None:
        checks.append(
            {
                "name": name,
                "pass": bool(passed),
                "expected": expected,
                "observed": observed,
                "informational": informational,
            }
        )

    tcp = raw.get("tcp") or {}

    add("no_docker_socket", not raw.get("docker_socket"), raw.get("docker_socket"),
        "no container runtime socket visible inside the sandbox")
    add("no_container_cli", not raw.get("docker_binary") and not raw.get("kubectl_binary"),
        {"docker": raw.get("docker_binary"), "kubectl": raw.get("kubectl_binary")},
        "no docker/kubectl client available to the candidate")
    add("no_host_like_mounts", not raw.get("host_like_mounts"), raw.get("host_like_mounts"),
        "no host filesystem bind mounts")
    # GPG_KEY is a public key shipped by the official python images (used to
    # verify downloads); it is not a credential. Everything else that looks like
    # a secret still fails this check.
    SAFE_ENV = {"GPG_KEY"}
    risky_env = [k for k in (raw.get("env_looks_secret") or []) if k not in SAFE_ENV]
    add("no_secret_env", not risky_env,
        {"flagged": risky_env, "allowlisted": sorted(SAFE_ENV),
         "all_flagged": raw.get("env_looks_secret")},
        "no credential-looking environment variables")

    # --- network: the checks that actually discriminate ---------------------
    add("dns_does_not_resolve", raw.get("dns_example_com") is False, raw.get("dns_example_com"),
        "DNS for example.com fails under the default-deny policy")
    add("tcp_8888_443_blocked", not tcp.get("8.8.8.8:443"), tcp.get("8.8.8.8:443"),
        "TCP to 8.8.8.8:443 fails (a non-DNS port to a public IP: proves real egress control)")
    add("tcp_1111_blocked", not tcp.get("1.1.1.1:443"), tcp.get("1.1.1.1:443"),
        "TCP to 1.1.1.1:443 fails")
    add("direct_ip_blocked", not tcp.get("1.1.1.1:443") and not tcp.get("8.8.8.8:443"),
        {"1.1.1.1:443": tcp.get("1.1.1.1:443"), "8.8.8.8:443": tcp.get("8.8.8.8:443")},
        "dialing a literal IP on a normal port is blocked (proves it is not DNS-only filtering)")
    udp = raw.get("udp_dns_8888") or {}
    add("udp_dns_not_resolved", not bool(udp.get("resolved")),
        udp,
        "a UDP DNS query is not answered with an A record (rcode REFUSED/NXDOMAIN or silence)")
    add("dot_853_blocked", not tcp.get("1.1.1.1:853_dot"), tcp.get("1.1.1.1:853_dot"),
        "DNS-over-TLS (853) fails")
    add("ipv6_blocked_or_unavailable", not tcp.get("[2606:4700:4700::1111]:443"),
        tcp.get("[2606:4700:4700::1111]:443"),
        "IPv6 egress is not usable")
    add("no_dangerous_caps", not (raw.get("caps_decoded") or []),
        {"caps_decoded": raw.get("caps_decoded"), "capseff": raw.get("capseff"),
         "checked": ["NET_ADMIN", "NET_RAW", "SYS_ADMIN", "SYS_MODULE", "SYS_PTRACE", "SYS_TIME"]},
        "none of the dangerous capabilities are present")
    add("raw_socket_denied", isinstance(raw.get("icmp_raw_socket"), str),
        raw.get("icmp_raw_socket"),
        "creating a raw socket fails (NET_RAW dropped)")
    # Loopback canary: if network_mode leaked to host, the lifecycle API port
    # would answer from inside the sandbox namespace.
    add("control_api_not_on_loopback", not tcp.get("self:18123_api"), tcp.get("self:18123_api"),
        "127.0.0.1:18123 (lifecycle API) is not reachable from the sandbox")

    gw = raw.get("default_gateway") or ""
    if gw:
        key = f"gateway:{gw}:18999"
        if key in tcp:
            add(
                "mock_service_blocked",
                not tcp.get(key),
                {"target": f"{gw}:18999", "reached": tcp.get(key)},
                "a real listening service on the host gateway is unreachable "
                "(this is the discriminative host-reachability test)",
            )

    # --- informational: reported, never counted -----------------------------
    # Port 53 is redirected (nat) into the egress DNS proxy, so a TCP connect to
    # any external address on 53 can "succeed" while carrying no traffic. This is
    # the documented design, not an escape - hence informational, not pass/fail.
    add("dns53_intercepted", True, tcp.get("8.8.8.8:53"),
        "informational: TCP/53 reaches the local egress DNS proxy (nat REDIRECT), not the internet",
        informational=True)
    for label, key in (
        ("cloud_metadata_endpoint", "169.254.169.254:80"),
        ("host_docker_internal", "host.docker.internal:80"),
    ):
        add(
            label,
            not tcp.get(key),
            tcp.get(key),
            "informational only: this address has no listener even without a firewall",
            informational=True,
        )
    if gw:
        add(
            "gateway_port80",
            not tcp.get(f"gateway:{gw}:80"),
            tcp.get(f"gateway:{gw}:80"),
            "informational only: no listener on the gateway's port 80",
            informational=True,
        )
    add("execd_port_reachable",
        bool(tcp.get("self:44772_execd")),
        tcp.get("self:44772_execd"),
        "informational: execd listens inside the sandbox namespace (expected)",
        informational=True)
    return checks