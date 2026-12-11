"""deploy/lan_addr.py —— 局域网地址探测 + 控制台 ASCII 二维码（纯标准库为主）。

被 deploy/start-lan.bat 调用，也可以单独用：

    python deploy/lan_addr.py            # 打印本机最可能的局域网 IPv4（stdout 只有这一行）
    python deploy/lan_addr.py --list     # 调试：列出所有候选网卡与评分
    python deploy/lan_addr.py qr <文本>  # 在控制台画 ASCII 二维码

二维码优先用已安装的 qrcode（本机已有），其次 segno；两个都没有就退出码 3，
由 start-lan.bat 打印「跳过二维码」的提示 —— 不为这个功能安装新依赖。
"""

from __future__ import annotations

import ipaddress
import locale
import os
import re
import socket
import subprocess
import sys

# 虚拟网卡/非局域网网卡的特征（不区分大小写，中英混排）
VIRTUAL_HINTS = (
    "vethernet", "hyper-v", "wsl", "vmware", "virtualbox", "vbox",
    "docker", "tap", "tailscale", "zerotier", "vpn", "loopback",
    "bluetooth", "虚拟", "蓝牙", "环回",
)
# 真实局域网网卡的加分特征
GOOD_HINTS = ("wlan", "wi-fi", "wifi", "ethernet", "以太网", "无线", "本地连接")

IPV4_RE = re.compile(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b")
# "Wireless LAN adapter WLAN:" / "以太网适配器 以太网:" / "以太网适配器 vEthernet (WSL):"
ADAPTER_RE = re.compile(r"(?:adapter|适配器)\s+(.+?):\s*$", re.IGNORECASE)


def _console_encoding() -> str:
    """控制台实际使用的编码。

    deploy/*.bat 里 chcp 936，Python 的 stdout.encoding 本来就是 gbk；
    但某些环境（PowerShell 重定向、旧版 Python）会给出 utf-8，直接按它输出
    就会在 GBK 控制台上变成乱码。这里以 GetConsoleOutputCP 为准。
    """
    try:
        import ctypes

        cp = ctypes.windll.kernel32.GetConsoleOutputCP()
        if cp:
            return f"cp{cp}"
    except Exception:  # noqa: BLE001 - 非 Windows / 无控制台就退回默认
        pass
    return locale.getpreferredencoding(False) or "utf-8"


def _log(message: str) -> None:
    """提示信息一律走 stderr，保证 stdout 干净（bat 用 for /f 抓 IP）。"""
    print(message, file=sys.stderr)


def _ipconfig_text() -> str:
    try:
        raw = subprocess.run(
            ["ipconfig"], capture_output=True, timeout=15, check=False
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:  # ipconfig 都跑不了就算了
        _log(f"[lan_addr] 执行 ipconfig 失败：{exc}")
        return ""
    for enc in ("utf-8", locale.getpreferredencoding(False), "gbk"):
        if not enc:
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


def _parse_sections(text: str) -> list[tuple[str, list[str], bool]]:
    """把 ipconfig 输出按网卡分段：[(网卡名, IPv4 列表, 是否有默认网关), ...]。"""
    sections: list[tuple[str, list[str], bool]] = []
    name: str | None = None
    ips: list[str] = []
    gateway = False
    gateway_pending = False
    for line in text.splitlines():
        m = ADAPTER_RE.search(line.strip())
        if m:
            if name is not None:
                sections.append((name, ips, gateway))
            name, ips, gateway = m.group(1).strip(), [], False
            gateway_pending = False
            continue
        if name is None:
            continue
        if "IPv4" in line:  # 中英文 ipconfig 的 IPv4 行都含 "IPv4"
            m2 = IPV4_RE.search(line)
            if m2 and m2.group(1) not in ips:
                ips.append(m2.group(1))
        if ("Default Gateway" in line) or ("默认网关" in line):
            # 网关可能只有 IPv6 在标签行，IPv4 甩在下面一行：
            #   Default Gateway . . . . : fe80::1%20
            #                            192.168.1.1
            gateway_pending = True
            if IPV4_RE.search(line):
                gateway = True
                gateway_pending = False
            continue
        if gateway_pending:
            stripped = line.strip()
            if not stripped:
                gateway_pending = False
            elif ":" not in stripped and IPV4_RE.search(stripped):
                gateway = True  # 标签行下面缩进的那一行就是 IPv4 默认网关
                gateway_pending = False
            elif ":" in stripped:
                gateway_pending = False  # 已经碰到下一个字段了
    if name is not None:
        sections.append((name, ips, gateway))
    return sections


def _score(name: str, ip: str, gateway: bool) -> int | None:
    """给候选 IP 打分；明显不是局域网地址的返回 None。"""
    try:
        addr = ipaddress.IPv4Address(ip)
    except ValueError:
        return None
    if addr.is_loopback or addr.is_link_local or addr.is_unspecified:
        return None
    lowered = name.lower()
    score = 0
    if gateway:
        score += 1000  # 有默认网关 = 真正上外网的网卡，最可能是场馆 Wi-Fi
    if any(hint in lowered for hint in VIRTUAL_HINTS):
        score -= 800
    if any(hint in lowered for hint in GOOD_HINTS):
        score += 60
    if ip.startswith("192.168."):
        score += 300
    elif ip.startswith("10."):
        score += 200
    elif ip.startswith("172.") and 16 <= int(ip.split(".")[1]) <= 31:
        score += 150
    else:
        score += 40
    if ip.startswith("192.168.56."):
        # VirtualBox Host-Only 的默认网段：只在「没有默认网关」的平局里降权，
        # 避免现场没有默认路由时把虚拟网卡当成局域网地址。
        score -= 120
    return score


def _route_ip() -> str | None:
    """兜底：不真的发包，问系统「去 8.8.8.8 会走哪块网卡」。"""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return None
    finally:
        sock.close()


def find_lan_ip() -> str | None:
    ranked = []
    for name, ips, gateway in _parse_sections(_ipconfig_text()):
        for ip in ips:
            score = _score(name, ip, gateway)
            if score is not None:
                ranked.append((score, name, ip, gateway))
    if ranked:
        ranked.sort(key=lambda item: item[0], reverse=True)
        return ranked[0][2]
    return _route_ip()


# --------------------------------------------------------------------------- #
# ASCII 二维码
# --------------------------------------------------------------------------- #

def _qr_matrix(text: str) -> list[list[bool]] | None:
    """返回含静区的黑白点阵（True=黑）；没有二维码库返回 None。"""
    try:
        import qrcode  # 本机已装（qrcode 纯 Python，不依赖 PIL）

        qr = qrcode.QRCode(border=3, error_correction=qrcode.constants.ERROR_CORRECT_M)
        qr.add_data(text)
        qr.make(fit=True)
        return [[bool(cell) for cell in row] for row in qr.get_matrix()]
    except ImportError:
        pass
    except Exception as exc:  # 库在但画不出来也不能影响启动
        _log(f"[lan_addr] qrcode 生成失败，尝试 segno：{exc}")
    try:
        import segno

        qr = segno.make(text, error="m")
        return [[bool(cell) for cell in row] for row in qr.matrix_iter(border=3)]
    except ImportError:
        return None
    except Exception as exc:
        _log(f"[lan_addr] segno 生成失败：{exc}")
        return None


def _save_attr() -> int | None:
    """Windows 控制台：把背景临时改成白色（黑块白底，手机才扫得顺）。"""
    if os.name != "nt" or not sys.stdout.isatty():
        return None
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        info = ctypes.create_string_buffer(22)  # CONSOLE_SCREEN_BUFFER_INFO
        if not kernel32.GetConsoleScreenBufferInfo(handle, info):
            return None
        old_attr = int.from_bytes(info.raw[8:10], "little")
        if not kernel32.SetConsoleTextAttribute(handle, 0x70):  # 白底黑字
            return None
        return old_attr
    except Exception:  # noqa: BLE001 - 只是配色，失败就按默认色打
        return None


def _restore_attr(old_attr: int | None) -> None:
    if old_attr is None:
        return
    try:
        import ctypes

        ctypes.windll.kernel32.SetConsoleTextAttribute(
            ctypes.windll.kernel32.GetStdHandle(-11), old_attr
        )
    except Exception:  # noqa: BLE001
        pass


def print_qr(text: str) -> int:
    matrix = _qr_matrix(text)
    if matrix is None:
        _log("[lan_addr] 没有可用的二维码库（qrcode / segno 都没有安装）")
        return 3
    height, width = len(matrix), len(matrix[0])
    # 终端字符高约为宽的两倍：两行拼一行，用半块字符补正比例。
    # 但 GBK(936) 没有上半块 ▀（U+2580），硬用会变成 ?，二维码就废了；
    # 所以先问编码能不能表示 ▀，不能就退回"整行整块"模式（只用 █ 和空格）。
    encoding = _console_encoding()
    try:
        "▀".encode(encoding)
        half_block: dict[str, str] | None = {"11": "█", "10": "▀", "01": "▄", "00": " "}
    except (UnicodeEncodeError, LookupError):
        half_block = None
    old_attr = _save_attr()
    try:
        if half_block is None:
            # 两行分开打：黑=██（方块宽高比接近 1:2，横向补一个）
            for row in range(height):
                print("".join("██" if cell else "  " for cell in matrix[row]))
        else:
            for row in range(0, height, 2):
                top = matrix[row]
                bottom = matrix[row + 1] if row + 1 < height else [False] * width
                line = "".join(
                    half_block[("1" if top[col] else "0") + ("1" if bottom[col] else "0")]
                    for col in range(width)
                )
                print(line)
    finally:
        _restore_attr(old_attr)
    print()
    print(f"  二维码内容：{text}（扫不出来就手动输入这个地址）", file=sys.stderr)
    return 0


# --------------------------------------------------------------------------- #

def main(argv: list[str]) -> int:
    if not argv:
        ip = find_lan_ip()
        if not ip:
            _log("[lan_addr] 没有找到局域网 IPv4：这台电脑可能没连 Wi-Fi / 网线。")
            return 1
        print(ip)
        return 0
    command = argv[0].lower()
    if command in ("--list", "list"):
        rows = []
        for name, ips, gateway in _parse_sections(_ipconfig_text()):
            for ip in ips:
                score = _score(name, ip, gateway)
                rows.append((score if score is not None else "跳过", name, ip, "有网关" if gateway else ""))
        for score, name, ip, gw in rows:
            print(f"  {str(score):>6}  {ip:<15} {gw:<5}  {name}")
        return 0
    if command == "qr":
        if len(argv) < 2 or not argv[1]:
            _log("用法：python deploy/lan_addr.py qr <文本>")
            return 2
        return print_qr(argv[1])
    _log(f"未知参数：{argv[0]}（支持：--list / qr <文本>）")
    return 2


if __name__ == "__main__":
    # 按控制台真实编码输出（deploy/*.bat 是 chcp 936），强行 utf-8 会乱码。
    _enc = _console_encoding()
    for _stream in (sys.stdout, sys.stderr):
        try:
            _stream.reconfigure(encoding=_enc, errors="replace")
        except Exception:  # noqa: BLE001 - 老环境没有 reconfigure
            pass
    raise SystemExit(main(sys.argv[1:]))
