import webbrowser
import threading
import time
import os
import socket
import subprocess
import urllib.request


def is_port_listening(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.4):
            return True
    except OSError:
        return False


def free_port(port: int):
    """Kill any stale process currently listening on the given port on Windows."""
    if os.name != "nt":
        return
    try:
        out = subprocess.check_output(
            f'netstat -ano | findstr ":{port} "', shell=True, text=True, stderr=subprocess.DEVNULL
        )
        my_pid = os.getpid()
        killed = set()
        for line in out.splitlines():
            if "LISTENING" in line:
                parts = line.split()
                if parts and parts[-1].isdigit():
                    pid = int(parts[-1])
                    if pid != my_pid and pid not in killed:
                        killed.add(pid)
                        print(f"[!] Closing stale server process (PID {pid}) on port {port}...")
                        subprocess.run(["taskkill", "/F", "/PID", str(pid)], capture_output=True)
        if killed:
            time.sleep(0.6)
    except Exception:
        pass


def pick_clean_port(preferred_port: int) -> int:
    free_port(preferred_port)
    port = preferred_port
    while is_port_listening(port):
        print(f"[!] Port {port} is still occupied, trying port {port + 1}...")
        port += 1
    return port


def open_browser_when_ready(port: int):
    url = f"http://127.0.0.1:{port}"
    for _ in range(40):
        try:
            with urllib.request.urlopen(url, timeout=1.0) as resp:
                if resp.status == 200:
                    print(f"\n[+] Server ready! Opening frontend: {url}\n", flush=True)
                    webbrowser.open(url)
                    return
        except Exception:
            time.sleep(0.25)


if __name__ == "__main__":
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    preferred = int(os.environ.get("PORT", 8000))
    port = pick_clean_port(preferred)

    threading.Thread(target=open_browser_when_ready, args=(port,), daemon=True).start()

    from app import app
    print("=" * 60)
    print("  FINANCIAL STATEMENT EXPORTER")
    print(f"  Backend & Frontend serving on: http://127.0.0.1:{port}")
    print("  Press Ctrl+C to stop the server.")
    print("=" * 60)
    app.run(host="0.0.0.0", port=port, debug=False, threaded=True)
