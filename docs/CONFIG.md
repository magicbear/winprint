# 配置（环境变量）

所有配置都来自**环境变量**，在服务启动时读取一次。用计划任务时，把它们设成**打印账户的持久用户环境变量**，然后重新登录（或重启任务）才生效：

```powershell
[Environment]::SetEnvironmentVariable('WINPRINT_PORT', '8000', 'User')
```

```bash
export WINPRINT_IPP_ENABLED=1        # Linux / macOS 开发
```

改端口后要**重跑 `scripts/install.ps1`**，防火墙规则才会更新。

## 1. 服务与鉴权

| 变量 | 默认 | 类型 | 说明 |
|---|---|---|---|
| `WINPRINT_HOST` | `0.0.0.0` | 字符串 | Web 监听地址。只本机访问可设 `127.0.0.1`。 |
| `WINPRINT_PORT` | `8000` | 1–65535 | Web HTTP 端口。 |
| `WINPRINT_PASSWORD` | 空 | 字符串 | 非空时网页与内部 `/api/*` 需要共享口令（登录 cookie）。**不保护** `/api/v1/*`。服务重启后需重新登录。 |
| `WINPRINT_API_TOKEN` | 空 | 字符串 | 非空时 `/api/v1/*` 要求 `Authorization: Bearer <token>`。**不保护**网页与 `/api/*`。 |
| `WINPRINT_UPLOAD_DIR` | 项目下 `data` | 路径 | 上传文件、预览、模板、批次记录、日志、mock 输出的目录，建议绝对路径。 |
| `WINPRINT_MAX_UPLOAD_MB` | `100` | ≥1 | 单个上传文件上限（MiB），也约束 IPP 文档大小。 |
| `WINPRINT_BACKEND` | Windows `win32`，其它 `mock` | `win32`\|`mock` | 后端。`win32` 只能在 Windows 上用；`mock` 不需要打印机。 |
| `WINPRINT_PREFERRED_PRINTER` | `L15160` | 字符串 | 不区分大小写的**子串**：先匹配队列名，再匹配驱动名/型号。命中的打印机会在 Web 列表置首并标为默认，DNS-SD 优先注册、TXT `priority` 更低。设成空串关闭。 |
| `WINPRINT_SHOW_VIRTUAL_PRINTERS` | `0` | 布尔 | `1` 时列表也显示 OneNote / XPS / Print to PDF / Fax 等虚拟队列；默认隐藏，被隐藏队列的 Web API 返回 `404`。 |
| `WINPRINT_SHOW_IPP_ALIASES` | `0` | 布尔 | `1` 时列表显示 `WINPRINT_IPP_UPSTREAMS` 生成的 `<队列名> (IPP)` 原生别名；默认隐藏（按名直调仍可用）。 |

布尔值接受 `1/0`、`true/false`、`yes/no`、`on/off`（不区分大小写），其它值启动时报错。

**两套鉴权互相独立**：只配 `WINPRINT_API_TOKEN` 时，未登录的局域网客户端仍能通过网页和 `/api/*` 打印；只配 `WINPRINT_PASSWORD` 时 `/api/v1/*` 仍开放。都要保护时两个都配。

## 2. AirPrint / IPP 网关

| 变量 | 默认 | 类型 | 说明 |
|---|---|---|---|
| `WINPRINT_IPP_ENABLED` | `0` | 布尔 | `1` 时启用 IPP 监听与 DNS-SD 广播。 |
| `WINPRINT_IPP_PORT` | `8631` | 1–65535，≠ Web 端口 | 独立 IPP TCP 端口。 |
| `WINPRINT_IPP_ADDRESS` | `0.0.0.0` | IPv4 | IPP 监听地址；设成具体本机地址则只监听该接口（必须是非多播的本机地址）。 |
| `WINPRINT_MDNS_INTERFACES` | 自动 | JSON 数组 | 允许广播的**本机 IPv4 地址**，如 `["192.0.2.17"]`；`[]` 关闭广播。未设置时取 `WINPRINT_IPP_ADDRESS`（非 0.0.0.0 时），否则探测默认路由的出接口。设了具体地址时，必须包含 IPP 监听地址。 |
| `WINPRINT_ADVERTISE_HOST` | 自动 | IPv4 / 主机名 | IPP 响应里的 `printer-uri-supported`、DNS-SD 的 adminurl 使用的主机名。留空按 `ipp_address`（非通配时）或 mDNS 接口地址。 |
| `WINPRINT_IPP_SUFFIX` | ` (winprint-web)` | 字符串 | DNS-SD 实例名后缀（区分同一网段里多台 WinPrint 与非网关队列）。 |
| `WINPRINT_IPP_PRINTERS` | 空 = 全部实体队列 | JSON 数组 | 精确的队列名，只广播这些；未配置时跳过常见虚拟队列。 |
| `WINPRINT_IPP_UPSTREAMS` | `{}` | JSON 对象 | 队列名 → 原生 IPP URI（`ipp://` / `ipps://`）。Web 列表会增加 `<队列名> (IPP)` 别名（默认隐藏，见 `WINPRINT_SHOW_IPP_ALIASES`）。**键必须和实际队列名一致**，队列改名要同步。 |
| `WINPRINT_IPP_RELAY_MODE` | `windows` | `windows` \| `upstream` | AirPrint 系统打印走哪儿：`windows` = 走本机 Windows 队列；`upstream` = 直接转发给可用上游（失败时回落到本地队列）。和 Web 的 ` (IPP)` 别名无关。 |
| `WINPRINT_IPP_UPSTREAM_VERIFY` | `0` | 布尔 | `1` 时用系统信任库验证上游 TLS 证书和主机名；默认接受局域网自签证书。 |
| `WINPRINT_BONJOUR_DLL` | 自动查找 | 路径 | 显式指定 `dnssd.dll` 的完整路径（仅 Windows）。未指定时在 System32、Bonjour 安装目录、Dante 的 Shared Files 里找。 |

`WINPRINT_IPP_UPSTREAMS` 示例：

```json
{"文档打印机": "ipp://printer.example:631/ipp/print",
 "照片打印机": "ipps://printer.example/ipp/print"}
```

## 3. Web 与远程驱动对话框

| 变量 | 默认 | 类型 | 说明 |
|---|---|---|---|
| `WINPRINT_DRIVER_UI_ORIGIN` | 空 | 精确源 | HTTPS 反代（例如 `https://print.example.net`）下，浏览器看到的 Origin。会放进远程驱动对话框的页面放行名单；WebSocket 始终校验 Origin。 |
| `WINPRINT_FIREWALL_REMOTE_ADDRESS` | `LocalSubnet` | 逗号分隔 CIDR | 安装脚本写防火墙规则时的远端地址，例如 `192.0.2.0/24,198.51.100.0/24`。 |

## 4. 示例组合

**最小部署（只看网页）**

```text
（全部默认：0.0.0.0:8000，mock 之外的平台自动选后端）
```

**启用 AirPrint，固定网卡**

```powershell
[Environment]::SetEnvironmentVariable('WINPRINT_IPP_ENABLED', '1', 'User')
[Environment]::SetEnvironmentVariable('WINPRINT_IPP_ADDRESS', '192.0.2.17', 'User')          # 换成本机 IP
[Environment]::SetEnvironmentVariable('WINPRINT_MDNS_INTERFACES', '["192.0.2.17"]', 'User')
[Environment]::SetEnvironmentVariable('WINPRINT_ADVERTISE_HOST', '192.0.2.17', 'User')
[Environment]::SetEnvironmentVariable('WINPRINT_FIREWALL_REMOTE_ADDRESS', 'LocalSubnet', 'User')
```

**DEV 上用 mock 跑 UI**

```bash
WINPRINT_BACKEND=mock WINPRINT_PORT=8080 python3 -m server.app
```

## 5. 数据目录里有什么

| 路径 | 内容 | 回收 |
|---|---|---|
| `files/`、`previews/` | 上传文件与预览 PNG | 24 小时后自动清理（启动时 + 每分钟） |
| `labels/*.json` | 用户标签模板（32 位十六进制文件名） | 手动保存/删除 |
| `label-batches/` | 标签批量打印的幂等记录 | 有键 7 天、无键 24 小时；≥5000 条时缩到约 4500 条 |
| `label-batches/uncertain/` | 提交结果不确定的批次 | 人工核对后清理 |
| `presets/` | 驱动对话框预设（DEVMODE 二进制 + JSON） | 手动删除 |
| `out/<job_id>/` | mock 后端"打印"出来的 PNG | 手动清理 |
| `winprint.log` | 服务日志（UTF-8） | 手动清理/轮转 |

除 `data/` 外，服务运行时不需要写其它位置。