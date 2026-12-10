"""Ищет локальный прокси (SOCKS5/HTTP) и проверяет, что через него живёт Telegram.

Запуск:  .venv\\Scripts\\python.exe tools\\find_proxy.py

Если Happ/Clash/v2rayN подняли локальный порт — скрипт покажет готовую строку
для .env. Если не нашёл — значит клиент работает в режиме TUN, и прокси не нужен:
бот пойдёт через VPN как обычный процесс.
"""

from __future__ import annotations

import socket
import subprocess
import sys

TG_IP = "149.154.167.220"  # api.telegram.org, один из адресов
TG_PORT = 443
PROXY_NAMES = ("xray.exe", "sing-box.exe", "clash", "v2ray", "nekoray", "hiddify", "happ")
COMMON_PORTS = (
    1080, 1081, 10808, 10809, 2080, 2081, 7890, 7891, 8888, 9050,
    9150, 20808, 2334, 20170, 20171, 12334, 10801, 10810, 8118,
)


def listening_ports() -> dict[int, str]:
    """Порты, которые слушают прокси-клиенты: порт -> имя процесса."""
    found: dict[int, str] = {}
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True,
            text=True,
            timeout=20,
            errors="replace",
        ).stdout
    except Exception:
        return found

    pids = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[3] != "LISTENING":
            continue
        if not parts[1].startswith("127.0.0.1"):
            continue
        port = int(parts[1].rsplit(":", 1)[1])
        pid = parts[4]
        if pid not in pids:
            pids[pid] = _process_name(pid)
        name = pids[pid]
        if name and any(k in name.lower() for k in PROXY_NAMES):
            found[port] = name
    return found


def _process_name(pid: str) -> str:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True,
            text=True,
            timeout=10,
            errors="replace",
        ).stdout
        first = out.strip().splitlines()[0]
        return first.split(",")[0].strip('"')
    except Exception:
        return ""


def try_socks5(port: int, host: str = TG_IP, dst: int = TG_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            s.settimeout(4.0)
            s.sendall(b"\x05\x01\x00")  # без авторизации
            if s.recv(2) != b"\x05\x00":
                return False
            addr = b"\x01" + socket.inet_aton(host)
            s.sendall(b"\x05\x01\x00" + addr + dst.to_bytes(2, "big"))
            reply = s.recv(10)
            return len(reply) >= 2 and reply[1] == 0
    except Exception:
        return False


def try_http(port: int, host: str = TG_IP, dst: int = TG_PORT) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=2.0) as s:
            s.settimeout(4.0)
            s.sendall(
                f"CONNECT {host}:{dst} HTTP/1.1\r\nHost: {host}:{dst}\r\n\r\n".encode()
            )
            head = s.recv(64)
            return b" 200" in head.split(b"\r\n")[0]
    except Exception:
        return False


def main() -> int:
    ports: dict[int, str] = {p: "известный порт" for p in COMMON_PORTS}
    ports.update(listening_ports())

    print(f"Проверяю {len(ports)} портов на 127.0.0.1…\n")
    good: list[tuple[int, str, str]] = []
    for port in sorted(ports):
        if try_socks5(port):
            good.append((port, "socks5", ports[port]))
        elif try_http(port):
            good.append((port, "http", ports[port]))

    if not good:
        print("Прокси не найден.")
        print(
            "\nЭто нормально, если VPN-клиент работает в режиме TUN:\n"
            "тогда TG_PROXY не нужен вообще, бот пойдёт через VPN как обычная программа."
        )
        print("Включи VPN и запускай run.bat.")
        return 1

    print("Работающие прокси (Telegram через них доступен):\n")
    for port, scheme, who in good:
        print(f"  {scheme}://127.0.0.1:{port}   ({who})")
    port, scheme, _ = good[0]
    print(f"\nВпиши в .env:\n    TG_PROXY={scheme}://127.0.0.1:{port}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
