"""Run the backend and the Vite frontend together, reachable from your phone.

Usage (from the project root):
    uv run ftna-start              # this computer and phones on the same network
    uv run ftna-start --local-only # this computer only

Both servers bind every interface, so a phone on the same Wi-Fi can open the
app at the address printed on startup and add it to its home screen. There is
no login, so anything on that network can use the app: fine at home, worth
knowing on a shared network. The backend reloads itself when the code changes.

Refreshing from Yahoo and changing lineups still run through the Chrome
extension on this computer. Press Ctrl-C to stop both servers.
"""
import os
import shutil
import signal
import socket
import subprocess
import sys

from ftna.config import PORT, ROOT

FRONTEND_DIR = ROOT / "frontend"
FRONTEND_PORT = int(os.environ.get("FTNA_APP_PORT", "5300"))


def lan_ip() -> str | None:
    """This computer's address on the local network, or None if offline.

    Wi-Fi / Ethernet are asked first: the route-based probe below returns the
    VPN's address when one is connected, which a phone on the Wi-Fi can't reach.
    """
    for iface in ("en0", "en1") if sys.platform == "darwin" else ():
        try:
            found = subprocess.run(["ipconfig", "getifaddr", iface],
                                   capture_output=True, text=True, timeout=2).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            break  # not macOS
        if found:
            return found
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.connect(("8.8.8.8", 80))
            return sock.getsockname()[0]
    except OSError:
        return None


def port_in_use(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        return sock.connect_ex(("127.0.0.1", port)) == 0


def main() -> None:
    local_only = "--local-only" in sys.argv
    host = "127.0.0.1" if local_only else "0.0.0.0"

    # A server left over from an earlier run (e.g. its terminal was killed) still holds the port;
    # starting anyway would leave the app talking to that old server.
    busy = [p for p in (PORT, FRONTEND_PORT) if port_in_use(p)]
    if busy:
        ports = " and ".join(str(p) for p in busy)
        print(f"Port {ports} is already in use, probably by an earlier ftna-start that is still running.\n"
              f"Stop it (Ctrl-C in its window), or on macOS: lsof -ti tcp:{busy[0]} | xargs kill\n"
              f"On Windows: netstat -ano | findstr :{busy[0]}  then  taskkill /F /PID <the last number>", file=sys.stderr)
        sys.exit(1)

    npm = shutil.which("npm")  # npm.cmd on Windows, which Popen won't find by the bare name
    if npm is None:
        print("npm wasn't found: install Node.js (it comes with npm) and open a new terminal.", file=sys.stderr)
        sys.exit(1)
    procs = [subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "ftna.main:app", "--reload", "--reload-dir", str(ROOT / "src"),
         "--host", host, "--port", str(PORT)],
        env={**os.environ, "FTNA_HOST": host},
    )]
    if not (FRONTEND_DIR / "node_modules").is_dir():
        print("Installing frontend dependencies (first run)…")
        subprocess.run([npm, "install"], cwd=FRONTEND_DIR, check=True)
    # The page calls /api on whatever host served it, and Vite forwards that
    # to the backend, so the phone only needs to reach the frontend.
    dev = [npm, "run", "dev", "--", "--port", str(FRONTEND_PORT)] + ([] if local_only else ["--host"])
    procs.append(subprocess.Popen(dev, cwd=FRONTEND_DIR, env={**os.environ, "FTNA_PORT": str(PORT)}))

    print(f"\nBackend:  http://127.0.0.1:{PORT}", flush=True)
    print(f"App:      http://localhost:{FRONTEND_PORT}", flush=True)
    ip = None if local_only else lan_ip()
    if ip:
        print(f"On your phone (same Wi-Fi): http://{ip}:{FRONTEND_PORT}", flush=True)
        print("  iPhone: Safari, Share → Add to Home Screen. Android: Chrome menu → Add to Home screen.", flush=True)
    print(flush=True)

    def shutdown(*_):
        for p in procs:
            p.terminate()
        # uvicorn's reloader can hang on terminate once its worker has died, and would then hold
        # the port with no one serving it: give each a few seconds, then kill it.
        for p in procs:
            try:
                p.wait(timeout=5)
            except subprocess.TimeoutExpired:
                p.kill()
        sys.exit(0)

    signal.signal(signal.SIGINT, shutdown)
    signal.signal(signal.SIGTERM, shutdown)
    if hasattr(signal, "SIGHUP"):  # terminal window closed (not on Windows)
        signal.signal(signal.SIGHUP, shutdown)
    for p in procs:
        p.wait()


if __name__ == "__main__":
    main()
