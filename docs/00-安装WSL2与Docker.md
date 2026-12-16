# 第 0 步：安装 WSL2 + Docker（必须由你以管理员身份执行）

> 为什么必须你手动做：本会话进程是 **Low 完整性、无管理员令牌**（`Administrators` 为 deny-only），
> 无法启用 Windows 功能、无法写入 `C:\Program Files`。安装 WSL2 还要 **重启**。
>
> 为什么用「WSL2 内的 Docker Engine」而不是 Docker Desktop：
> OpenSandbox 是 Linux 原生服务（上游只声明需要 Linux/macOS/WSL2 + Docker Engine 20.10+；
> `dns+nft` 出站控制实际依赖 nftables 与 network namespace。**cgroup v2 是否必需：UNCONFIRMED**
> —— 上游文档没有这个声明，属于合理推断，安装后用 `/sys/fs/cgroup/cgroup.controllers` 实测确认）。
> 也避免 Windows↔Linux 路径映射带来的挂载面扩大。Harness 在 Windows 侧通过 HTTP 调用。

---

## 1. 启用 WSL2（管理员 PowerShell）

```powershell
# 右键开始菜单 → 终端(管理员)，或 Win+X → 终端(管理员)
wsl --install --no-distribution
```

然后 **重启电脑**。

重启后（管理员 PowerShell）：

```powershell
wsl --update
wsl --set-default-version 2
wsl --install -d Ubuntu-24.04      # 首次会要求设置 Linux 用户名和密码
wsl -l -v                          # 应显示 Ubuntu-24.04  VERSION 2  Running/Stopped
```

## 2. 在 Ubuntu 里装 Docker Engine（普通 PowerShell 即可）

```powershell
wsl -d Ubuntu-24.04
```

进入 Ubuntu 后：

```bash
# 2.1 开 systemd（WSL 里 Docker 需要）
sudo tee /etc/wsl.conf >/dev/null <<'EOF'
[boot]
systemd=true
EOF
# 退出 WSL，然后在 Windows PowerShell 执行 wsl --shutdown，再进回来
```

回到 Ubuntu 后：

```bash
# 2.2 装 docker
sudo apt-get update
sudo apt-get install -y docker.io
sudo systemctl enable --now docker
systemctl is-active docker          # 期望: active

# 2.3 当前用户免 sudo 用 docker
sudo usermod -aG docker $USER
newgrp docker                        # 或退出重进 WSL

# 2.4 验证
docker version
docker run --rm hello-world
docker info | grep -Ei 'Cgroup|Storage|Runtime|nft'
```

记下 `docker version` 的 Server 版本号（后面要写进版本记录）。

## 3. 关键：确认镜像能拉下来

本机 **Docker Hub 的 `registry-1.docker.io` 在网络层不可达**，但 **GHCR 可达**。
所以后面所有镜像都走 `ghcr.io`。先验证：

```bash
# 伞形发布 1.2.1 的镜像约定是 opensandbox/<component>:release-1.2.1。
# 不要用 ghcr.io/opensandbox/server:1.2.1 —— 路径与 tag 形态都不对。
# 三个官方 registry，逐个探测（docker.io 在本机不可达，优先 ghcr / ACR）：
docker manifest inspect opensandbox/execd:release-1.2.1
docker manifest inspect ghcr.io/opensandbox-group/opensandbox/execd:release-1.2.1
docker manifest inspect sandbox-registry.cn-zhangjiakou.cr.aliyuncs.com/opensandbox/execd:release-1.2.1
```

如果 GHCR 也需要认证/被限流，把报错原文发我。备用方案：给 Docker 配 HTTP 代理后重试。

## 4. 把验证结果交回给我

在 **Windows PowerShell** 里跑这个（我已放在工作区）：

```powershell
powershell -NoProfile -File ".\scripts\install-verify.ps1"
```

它只做**只读检查**，把结果写进 `opensandbox-exam\reports\env-after-install.md`，
并把关键几行打印出来。把打印结果贴给我即可。

## 5. 之后我会做什么（不需要你操作）

1. 在 WSL 内启动 OpenSandbox server（Docker 后端，本地回环端口，API Key 只在 Harness 侧）。
2. 关闭一切宿主挂载、默认拒绝出站、限制 CPU/内存/磁盘/PID/执行时长。
3. 在 Windows 侧用 SDK 驱动：建沙箱 → 导题包 → 执行 → 导出答卷 → 销毁 → 残留校验。
4. 跑宿主侧验收脚本，出实测报告。
5. 评估 gVisor（runsc）能否与该版本的出站策略共存；不兼容就如实记录，**不偷偷关掉安全限制**。

---

## 失败处置

| 现象 | 处置 |
|---|---|
| `wsl --install` 报 0x80370102 | BIOS 里未开 VT-x/SVM；开机进 BIOS 打开虚拟化 |
| `wsl --install` 报"需要重启"后仍无 distro | 再跑 `wsl --update` 后 `wsl --install -d Ubuntu-24.04` |
| `systemctl` 报 systemd 未运行 | `/etc/wsl.conf` 的 `systemd=true` 没生效；`wsl --shutdown` 后重进 |
| `docker run hello-world` 报 cgroup 错误 | WSL 内核过旧；`wsl --update` 后重试 |
| `docker pull ghcr.io/...` 超时 | 需要代理；把报错发我，我改用离线导入方案 |