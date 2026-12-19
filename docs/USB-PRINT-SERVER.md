# 用树莓派把 USB 打印机共享给 Windows

适用场景：打印机只有 USB，而 Windows 打印服务器（跑 WinPrint 的机器）不在打印机旁边。用一个便宜的树莓派当 **RAW 打印服务器**，Windows 端加一个"标准 TCP/IP 端口"即可，驱动仍然装在 Windows 上，WinPrint 的一切功能不受影响。

```text
打印机 ──USB── 树莓派（192.0.2.10:9100）── 局域网 ── Windows（192.0.2.17）── WinPrint ──> 手机 / Mac
```

- 树莓派只转发**原始字节**（RAW/9100），不做渲染、不懂 PCL/ESC-POS；
- Windows 上照常装厂商驱动，端口选 `Standard TCP/IP Port` 指向树莓派；
- 树莓派要**固定 IP**（路由器 DHCP 保留或静态地址）。

## 方案 A：p910nd（推荐，最省事）

p910nd 是一个极小的守护进程：监听 TCP 9100，把收到的字节原样写进 `/dev/usb/lp0`。

### 1. 确认打印机被识别

```bash
lsusb
ls -l /dev/usb/lp*
dmesg | tail -20          # 插拔一次，看有没有 usblp / printer class
```

没有 `/dev/usb/lp0` 时：`sudo modprobe usblp`，并把 `usblp` 加到 `/etc/modules`。

### 2. 安装并配置 p910nd

```bash
sudo apt update && sudo apt install -y p910nd
sudoedit /etc/default/p910nd     # 启用：P910ND_START=1（Debian 系）
```

新版 p910nd 用 `systemd` 的实例服务，一个端口一个实例（`/etc/p910nd/` 或 unit 参数）。典型配置等价于：

```text
# /etc/p910nd/p9100.conf  （或 /etc/default/p910nd 中 P910ND_ARGS）
interface = 0.0.0.0
port      = 9100
device    = /dev/usb/lp0
bidirectional = 0
```

启动/自启：

```bash
sudo systemctl enable --now p910nd@9100       # 视发行版可能叫 p910nd
ss -ltnp | grep 9100
```

### 3. 验证

```bash
# 在树莓派上（发一段纯文本给打印机，有 ESC/POS 的会打字，其它打印机会吐纸或半张）
printf 'test page\r\n' | nc -q1 127.0.0.1 9100
# 在 Windows 上
powershell -c "Test-NetConnection 192.0.2.10 -Port 9100"
```

### 4. Windows 添加端口（win32 / mock 都适用）

1. 先按厂商说明**安装驱动**到"本地打印机"（选一个 LPT/USB 端口即可，稍后换掉）。
2. 「设置 → 蓝牙和设备 → 打印机和扫描仪 → 添加设备 → 手动添加」→「通过手动设置添加本地打印机或网络打印机」→ **创建新端口** → `Standard TCP/IP Port`。
3. 主机名或 IP：`192.0.2.10`，端口名自动生成即可，下一步设备类型选 **自定义 → 原始（Raw）**，端口号 **9100**。
4. 选驱动 → 完成，打印 Windows 测试页。

命令行等价做法（管理员 PowerShell）：

```powershell
Add-PrinterPort -Name "IP_192.0.2.10" -PrinterHostAddress "192.0.2.10" -PortNumber 9100
# 再用 Add-Printer / printui.dll 指定同一个端口和已装驱动
```

> Windows 的「标准 TCP/IP 端口」默认走 RAW 9100；如果用 LPR，队列名一般填 `lp0`（p910nd 也接受 LPR 请求，但 RAW 更简单）。

### 5. 留意

- p910nd 是**串行**的：一个作业没完成时第二个连接会排队/失败。WinPrint 单进程提交，通常没问题；多台客户端同时打印时作业会依次进入。
- 只支持 USB 打印意义上的"单向"输出最稳；需要读状态（墨量、卡纸）时把 `bidirectional = 1`，但部分驱动会因此出错。
- 树莓派重启后 `lp0` 编号可能变（多了 USB 设备时）——最好只接这一台打印机，或用 udev 规则固定 `symlink`。

## 方案 B：CUPS raw 队列（备选）

需要 `lp` 命令、过滤链或 IPP 共享时用 CUPS。

```bash
sudo apt install -y cups cups-client
sudo usermod -aG lpadmin $USER
lpinfo -v | grep usb                     # 找到 usb://Vendor/Model
sudo lpadmin -p usbprinter -E -v 'usb://Vendor/Model?serial=...' -m raw
sudo cupsctl --share-printers
sudo lpadmin -p usbprinter -o printer-is-shared=true
sudo cupsctl --remote-any                 # 允许其它网段（或看 /etc/cups/cupsd.conf 的 Allow）
# 自启
sudo systemctl enable --now cups
```

- `-m raw` 表示 CUPS **不处理**文档，只转发——和 p910nd 一样，由 Windows 驱动负责生成数据。
- Windows 端：用上面的标准 TCP/IP 端口 9100（CUPS 默认也监听 9100 的 RAW），或者用 "Internet 打印" 填 `http://192.0.2.10:631/printers/usbprinter`（走 IPP，Windows 需要客户端组件）。
- CUPS 的好处是有排队、`lpstat`、web 管理（`http://192.0.2.10:631`）；坏处是集成度更高、排错路径更长。

## 常见问题

| 现象 | 处理 |
|---|---|
| Windows 端口测试失败 | 树莓派上没有 `ss -ltn \| grep 9100`；防火墙（`ufw`/`nftables`）没放行 9100 |
| 打印出乱码/多张空白 | 驱动和打印语言不匹配：确认 Windows 端用的是**厂商驱动**、端口是 RAW，而不是通用 PostScript |
| 打一半停住 | p910nd 串行、或驱动需要双向状态；试 `bidirectional=1`，或换方案 B 的 CUPS raw |
| `lp0` 找不到 | `modprobe usblp`；确认打印机没有工作在"存储/网络"模式 |
| 打印慢 | 树莓派 USB 与网络共享总线时常见；大照片作业建议树莓派用有线网口 |
| WinPrint 看不到这台打印机 | WinPrint 看到的是 **Windows 队列**；先在 Windows 上打印测试页，再在 WinPrint 里 `GET /api/v1/printers` 确认出现 |