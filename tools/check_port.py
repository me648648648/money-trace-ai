"""启动前检查端口是否已有服务在监听（start.bat 用）。

Windows 下 SO_REUSEADDR 默认允许两个实例绑同一端口、静默共存，
这里用一次本地连接探测，占用就让启动脚本 fail-fast。
"""

import socket
import sys


def main() -> int:
    host = "127.0.0.1"
    try:
        port = int(sys.argv[1]) if len(sys.argv) > 1 else 8000
    except ValueError:
        print(f"端口参数不是整数：{sys.argv[1]}", file=sys.stderr)
        return 2

    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.settimeout(0.5)
    try:
        sock.connect((host, port))
    except OSError:
        return 0
    finally:
        sock.close()

    print(f"端口 {host}:{port} 已有服务在监听，未启动新实例。", file=sys.stderr)
    print("请关掉旧窗口，或修改 start.bat 里的 --port。", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
