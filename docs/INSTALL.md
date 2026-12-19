# 安装（Windows）

WinPrint 只需要一台常驻的 Windows 机器。服务以**当前打印账户**身份运行（计划任务「登录时启动」），所以：

- 网络打印机按用户建立连接，必须用"能看见这些打印机"的账户运行；
- **不要**注册成 LocalSystem 服务，否则 `\\服务器\打印机` 之类的用户连接看不到；
- 只有一个实例在跑（单进程 uvicorn），不要开多 worker、不要同时开两个任务。

## 1. 准备

1. 用日常打印账户登录 Windows（Windows 10 22H2 / 11 均可），把要用的打印机驱动装好，每台都能打印测试页。
2. 确认 Python **3.11+**（安装脚本会自己找；找不到就下载）。也可以跳过，脚本自动处理。
3. 把项目放到账户可读写的固定目录，例如：

   ```text
   C:\Users\<你>\winprint-web
   ```

4. 打开**提升权限**（以管理员运行）的 PowerShell，切到项目目录：

   ```powershell
   cd C:\Users\<你>\winprint-web
   ```

> 注册计划任务和防火墙规则需要管理员令牌。可以在该账户的 SSH 会话里跑，但任务要在该账户**登录桌面后**才会启动（Interactive 令牌）。

## 2. 安装 / 升级（同一个脚本）

```powershell
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .\scripts\install.ps1
```

脚本做这些事：

| 步骤 | 说明 |
|---|---|
| 找 Python | 先查 `HKCU/HKLM\Software\Python\PythonCore`，再查 PATH 里的 `python.exe`（跳过 `WindowsApps` 别名）；要求 3.11+ 且带 `venv`、`ensurepip` |
| 没找到就装 | 从 python.org 下载对应架构的 **Python 3.14.11** 完整安装包，校验 SHA-256，按当前用户静默装到 `%LOCALAPPDATA%\Programs\Python\Python314`（不依赖 winget / 商店占位符 / PATH 刷新） |
| 建环境 | `python -m venv .venv`，`pip install -r requirements.txt` |
| 注册任务 | 名为 `winprint-web-<用户 SID>` 的计划任务：`AtLogOn` 触发，`pythonw.exe -m server.app`，`WorkingDirectory` = 项目根目录；`Interactive` + `Limited`（不需要密码、普通权限）；`MultipleInstances=IgnoreNew`、失败后 1 分钟重试 3 次 |
| 防火墙 | 名 `<任务名>-inbound`：TCP `WINPRINT_PORT`（默认 8000）；启用 IPP 时再加 `<任务名>-ipp-inbound`（TCP 8631）与 `<任务名>-mdns-inbound`（UDP 5353）。`Profile Any`（含 Public），远端默认 `LocalSubnet`，可用 `WINPRINT_FIREWALL_REMOTE_ADDRESS` 改（逗号分隔的 CIDR） |

**升级**：直接重跑同一个脚本。它会先停掉正在跑的同名任务（最多等 15 秒），再重建 `.venv` 依赖（已有的 `.venv` 复用）、重新注册任务和防火墙规则，最后恢复任务运行。

参数：`-SkipFirewall` 只跳过防火墙步骤（例如已有统一防火墙策略）。

**端口改了要重跑脚本**，否则防火墙规则还是旧端口。

## 3. 手动运行

```powershell
.\.venv\Scripts\python.exe -m server.app
# 调试时想看窗口/控制台输出用 python.exe；正式常驻用 pythonw.exe
```

Linux / macOS 开发用 mock 后端：

```bash
WINPRINT_BACKEND=mock .venv/bin/python -m server.app
```

## 4. 开机自启与任务管理

- 任务在**该账户登录桌面时**启动；锁屏、RDP 断开不影响。
- 只有 SSH、没有桌面会话时，任务不会跑——先让该账户登录一次桌面，或手动 `Start-ScheduledTask`（同样要求有交互桌面）。
- 常用命令（同一账户、管理员 PowerShell）：

  ```powershell
  $task = "winprint-web-$((New-Object Security.Principal.WindowsIdentity($env:USERNAME)).User.Value)"
  Get-ScheduledTask -TaskName $task | Select-Object TaskName, State
  Start-ScheduledTask   -TaskName $task
  Stop-ScheduledTask    -TaskName $task
  Get-ScheduledTaskInfo -TaskName $task
  ```

- 用 `schtasks.exe` 手工管理时，记得 `/RU <账户> /IT`，并保留 `WorkingDirectory`（在任务 XML 的 `WorkingDirectory` 里写项目目录，或让启动脚本先 `cd` 过去）。工作目录不对时，`data/` 会落到别处。
- 想换账户：用新账户登录桌面后，用新账户重跑 `install.ps1`，再删掉旧账户的任务。

## 5. 防火墙

| 规则 | 协议/端口 | 何时创建 |
|---|---|---|
| `<任务名>-inbound` | TCP Web 端口（8000） | 总是 |
| `<任务名>-ipp-inbound` | TCP IPP 端口（8631） | `WINPRINT_IPP_ENABLED=1` |
| `<任务名>-mdns-inbound` | UDP 5353 | `WINPRINT_IPP_ENABLED=1` |

- 远端默认 `LocalSubnet`；跨网段访问（例如另一个 VLAN）要把 `WINPRINT_FIREWALL_REMOTE_ADDRESS` 设成那些网段（`192.0.2.0/24,198.51.100.0/24` 这样逗号分隔）。
- 本机能开、别人打不开：依次查 规则端口、`Profile`（Public）、远端地址、以及 Windows 上是否有别的防火墙软件（如第三方安全套件）。
- IPP 端口在可信局域网内**没有 TLS、没有口令**；能访问该端口的设备都能提交/查询作业。网页仍然可以加 `WINPRINT_PASSWORD`。

## 6. 日志

- 位置：数据目录（默认项目下 `data/`，可用 `WINPRINT_UPLOAD_DIR` 改）里的 **`winprint.log`**，UTF-8。
- `pythonw.exe` 没有窗口，所有人看日志都从这里看。
- PowerShell 5.1 读 UTF-8：

  ```powershell
  Get-Content -Path .\data\winprint.log -Tail 200 -Wait -Encoding UTF8
  ```

- 日志里按 Web 作业号（`j_...`）和 IPP 请求可以关联到具体提交；IPP 的错误有时以 HTTP 200 + IPP 状态码返回，需要看日志。

## 7. 卸载

```powershell
powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File .\scripts\uninstall.ps1
```

- 停止并删除计划任务，移除本项目的防火墙规则（`-SkipFirewall` 只删任务）。
- **保留** Python、`.venv` 和 `data/`（上传、模板、批次记录、日志）。
- 要干净卸载：删掉项目目录即可（`.venv` 就在里面）。

## 8. 常见问题

| 现象 | 处理 |
|---|---|
| 本机能开，手机打不开 | 防火墙端口/角色/远端；`WINPRINT_HOST` 是不是 `0.0.0.0`；手机和主机是否在同一可互通网段 |
| 打印机列表是空的 | 任务跑的账户看不见打印机：换成装驱动/连打印机的那个账户重跑安装；确认不是 LocalSystem |
| 某些打印机"消失" | 默认过滤虚拟队列（OneNote / XPS / Print to PDF / Fax），`WINPRINT_SHOW_VIRTUAL_PRINTERS=1` 可显示 |
| 改了环境变量没生效 | 环境变量在**任务启动时**读取；`Stop-ScheduledTask` → `Start-ScheduledTask`，或注销重登 |
| 端口被占用 | 换 `WINPRINT_PORT` / `WINPRINT_IPP_PORT`，重跑安装脚本更新防火墙 |
| 提示 Python 安装失败 | 检查能否访问 python.org；或用管理员预装 Python 3.11+ 后再跑脚本 |