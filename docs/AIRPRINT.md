# AirPrint / IPP Everywhere 网关

WinPrint 除了网页，还能把 Windows 里的打印机**广播成 IPP 打印机**，iPhone / iPad / Mac / Android 的系统打印菜单里就能直接看到它。系统打印走的是同一套 Windows 驱动和排版代码，所以纸张、双面、彩色、份数等能力与网页一致。

## 1. 原理

```text
iPhone / Mac / Android
        │  DNS-SD 发现 (_ipp._tcp)            ┌── windows 模式：已安装的 Windows 队列 ── 驱动 ── 打印机
        └── IPP (RFC 8010/8011) ──► WinPrint ─┤
              http://<主机>:8631/ipp/print/<slug>  └── upstream 模式：原生 IPP 设备（可选）
```

- 每台打印机对应一条**稳定队列** `ipp://<主机>:8631/ipp/print/<slug>`：`slug` 由队列名和短哈希组成，UUID 由主机身份和队列名派生，改名/重启后保持。
- Web 端口（8000）和 IPP 端口（8631）由**同一个** uvicorn 进程驱动，共享打印后台和作业记录。Web 口令只保护网页；IPP 端口是独立的、无认证的局域网端口。
- DNS-SD 主服务 `_ipp._tcp.local.`，另注册两个子类型 `_universal._sub._ipp._tcp.local.` 和 `_print._sub._ipp._tcp.local.`，指向同一个规范实例。TXT 包含 `txtvers`、`qtotal`、`rp`、`ty`、`adminurl`、`note`、`product`、`pdl`、`URF`、`Color`、`Duplex`、`kind`、`PaperMax`、`priority`、`UUID`。只广播 HTTP IPP（不写 `_ipps` / TLS / mopria-certified）。
- 支持的操作：Get-Printer-Attributes、Validate-Job、Print-Job、Create-Job / Send-Document / Close-Job、Get-Jobs、Get-Job-Attributes、Cancel-Job、Cancel-My-Jobs、Identify-Printer（无物理动作）。每个 IPP 作业一份文档（`multiple-document-jobs-supported=false`），接收 `none` / `gzip` / `deflate`。
- 文档格式：PDF、JPEG 直接用；Apple Raster（URF）和 PWG Raster 逐页解码后按物理坐标放置、裁到可打印区。系统打印的作业在 Web 作业列表里带 `[airprint/ipp]` 前缀。

## 2. 开启

```powershell
[Environment]::SetEnvironmentVariable('WINPRINT_IPP_ENABLED', '1', 'User')
[Environment]::SetEnvironmentVariable('WINPRINT_IPP_ADDRESS', '192.0.2.17', 'User')            # 本机网卡 IP
[Environment]::SetEnvironmentVariable('WINPRINT_MDNS_INTERFACES', '["192.0.2.17"]', 'User')
[Environment]::SetEnvironmentVariable('WINPRINT_ADVERTISE_HOST', '192.0.2.17', 'User')
# 然后重启服务/重跑 install.ps1 以放行 TCP 8631 和 UDP 5353
```

- 只广播**实体**打印机；`WINPRINT_IPP_PRINTERS` 用 JSON 数组精确指定（如 `["文档打印机","照片打印机"]`）。
- 多网卡主机：`WINPRINT_MDNS_INTERFACES` 写要广播的网卡地址；空数组 `[]` 完全关闭广播（仍可手工 URI）。
- `WINPRINT_PREFERRED_PRINTER` 命中的队列 `priority=0` 排在最前，其余 `10`。系统打印界面最终排序由客户端决定。

### 客户端怎么加

- **iPhone / iPad**：同一网段自动出现（应用「共享 → 打印」里带 ` (winprint-web)` 后缀的名字）。没有自动发现时，用支持"IPP 打印机"的 App 或打印服务的"按地址添加"，填 `ipp://<主机>:8631/ipp/print/<rp>`。
- **Mac**：「打印机与扫描仪 → +」在 "默认/IP" 里选中发现的队列；或用 IPP 手动填写地址和资源路径（`<rp>`）。
- **Android**：启用系统"默认打印服务"（如 Mopria / Android 打印框架），从应用的"系统打印"菜单选队列。
- `<rp>` 可在 DNS-SD 记录的 `rp` 字段读到，典型形如 `ipp/print/<slug>`。

## 3. relay 模式（`WINPRINT_IPP_RELAY_MODE`）

| 模式 | 系统打印走向 | 适合 |
|---|---|---|
| `windows`（默认） | 经本机已安装的 **Windows 队列**（本机驱动排版） | 驱动能力齐全、想和网页输出一致 |
| `upstream` | 直接转发给 `WINPRINT_IPP_UPSTREAMS` 里配置且可用的**原生 IPP 设备**；设备不可用时继续公布本地队列 | 打印机本身支持 IPP/PWG Raster，想少一道栅格化 |

`upstream` 模式要点：

- 网关从上游查询能力，保留纸张、URF、分辨率、双面，改写地址/身份/操作集合指向自己。
- 上游支持时，PDF / JPEG / URF / PWG Raster 的文档字节和作业模板**原样透传**；上游不收 PDF 时用本地排版生成 PWG Raster。
- 上游初始化失败：立即用同名 Windows 队列的能力继续广播，后台每 10 秒重试，恢复后沿用原 URI 和 `priority` 重新公告。
- 已接受的作业保持原提交路径，避免故障时重复出纸。
- 这一项只影响**系统打印**。网页里单独出现的 `<队列名> (IPP)` 别名由 `WINPRINT_IPP_UPSTREAMS` 决定，默认隐藏（`WINPRINT_SHOW_IPP_ALIASES=1` 显示）。

上游地址示例：

```text
WINPRINT_IPP_UPSTREAMS = {"文档打印机":"ipp://printer.example:631/ipp/print"}
```

- `ipp://` 遇到 HTTP 426 自动重试 TLS；显式 `ipps://` 从第一连接就用 TLS。默认接受自签证书，`WINPRINT_IPP_UPSTREAM_VERIFY=1` 强制验证。
- **键是队列名**：Windows 里给队列改了名，这里也要改，否则别名/上游都对不上。

## 4. mDNS 与跨 VLAN

DNS-SD 基于组播（UDP 5353，`224.0.0.251` / `ff02::fb`）。客户端和网关在**同一个可互相组播的广播域**里时，一切自动；三层网段之间默认不转发。

**跨 VLAN 的通用思路**（不针对具体型号）：

1. **设备侧**：网关机器的 `WINPRINT_ADVERTISE_HOST` / `WINPRINT_IPP_ADDRESS` 用客户端能路由到的地址；`WINPRINT_MDNS_INTERFACES` 选对网卡。服务端只在指定接口上发包，不改路由。
2. **交换机 / 路由器侧**（任选一种）：
   - **mDNS 网关 / 中继**：在两侧都开 mDNS reflector（组播中继），把 `_ipp._tcp`、`_universal._sub._ipp._tcp`、`_print._sub._ipp._tcp`、`_http._tcp` 等组播在 VLAN 之间转发。多数企业 AP 叫 "Bonjour Gateway"、"mDNS 网关"、"组播中继"。注意转发 **PTR/SRV/TXT/A** 全部记录，否则能看到名字但解析不到地址。
   - **只放通必要组播**：UDP 5353 的目的组播地址 `224.0.0.251`，可以在 ACL 里按"组播+5353"限定，而不是整体打开组播。
   - **服务端发现用单播**：有些 mDNS 网关支持把客户端查询单播给服务端（或反向），能减少组播泛洪。
3. **客户端侧**：iPhone/Mac 只有收到 PTR 才会列出队列；如果中继只转发 A 记录会"看得见但选不了"。Android 打印服务对新设备列表刷新较慢，切换后重启一次。
4. **兜底：手工 URI**。不依赖任何发现：`ipp://<网关地址>:8631/ipp/print/<slug>`，`<slug>` 可从服务日志、`GET /api/v1/printers` 旁边的 IPP 记录，或 DNS-SD 的 `rp` 得到。

**常见坑**

- 主机上 UDP 5353 已被别的进程占用（Dante/Dante Virtual Soundcard 的 mDNSResponder、Upnp、部分安全软件）。WinPrint 优先用 Bonjour `dnssd.dll`，找不到就用 python-zeroconf（`SO_REUSEADDR` 共享套接字）。被**独占**绑定时广播会失败，但手工 URI 仍可用——看 `winprint.log`。
- 安装脚本不装 Bonjour；需要 Bonjour 时可自行安装并重启服务，或用 `WINPRINT_BONJOUR_DLL` 指向已有的 `dnssd.dll`。
- 防火墙：UDP 5353 入站要放行（安装脚本在启用 IPP 时自动加），否则客户端的查询到不了。
- IPP 端口无 TLS、无口令：跨 VLAN 暴露时用 ACL 限定来源网段。

## 5. 验证

1. `winprint.log` 里找 `IPP` 相关行，确认开始监听 `8631` 并注册了 N 条服务。
2. 另一台机器：`dns-sd -B _ipp._tcp`（Mac）或 `avahi-browse -rt _ipp._tcp`（Linux）看是否出现。
3. 手工取属性（任一台机器）：

   ```bash
   curl -s --data-binary @get-printer-attributes.bin -H 'Content-Type: application/ipp' \
        http://<网关地址>:8631/ipp/print/<slug> | xxd | head
   ```

   或者直接用 `GET /api/v1/printers` 确认队列存在，再从手机打印一次，在 Web 的作业列表里看到 `[airprint/ipp]` 开头的作业。`error` 或 IPP `job-state-message` 里会写失败原因。

协议参考：[RFC 8010](https://www.rfc-editor.org/rfc/rfc8010)、[RFC 8011](https://www.rfc-editor.org/rfc/rfc8011)、[IPP Everywhere 1.1](https://ftp.pwg.org/pub/pwg/candidates/cs-ippeve11-20200515-5100.14.pdf)、[PWG Raster](https://ftp.pwg.org/pub/pwg/candidates/cs-ippraster10-20120420-5102.4.pdf)、[Bonjour Printing](https://developer.apple.com/bonjour/printing-specification/bonjourprinting-1.2.1.pdf)。