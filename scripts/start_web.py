"""Windows-friendly launcher for the local AI Report Workbench."""

from __future__ import annotations

import importlib
import ipaddress
import os
import socket
import sys
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from pathlib import Path


BIND_HOST = "0.0.0.0"
LOCAL_HOST = "127.0.0.1"
PORT = 8001
APP_TARGET = "app.main:app"
LOCAL_BASE_URL = f"http://{LOCAL_HOST}:{PORT}"
HEALTH_URL = f"{LOCAL_BASE_URL}/api/health"
PAGE_URL = f"{LOCAL_BASE_URL}/#home"
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def check_project() -> bool:
    if not (PROJECT_ROOT / "app" / "main.py").is_file():
        print("[ERROR] FastAPI entry file app/main.py was not found.", flush=True)
        return False

    if str(PROJECT_ROOT) not in sys.path:
        sys.path.insert(0, str(PROJECT_ROOT))
    try:
        module = importlib.import_module("app.main")
        application = getattr(module, "app")
    except Exception as exc:
        print(
            f"[ERROR] FastAPI application could not be imported ({type(exc).__name__}): {exc}",
            flush=True,
        )
        print("Run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt", flush=True)
        return False

    if application is None:
        print("[ERROR] FastAPI application object app.main:app is missing.", flush=True)
        return False
    return True


def check_port() -> bool:
    probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        probe.bind((BIND_HOST, PORT))
    except OSError:
        print(f"[ERROR] Port {PORT} is already in use.", flush=True)
        print(f"If the app is already running, open: {PAGE_URL}", flush=True)
        return False
    finally:
        probe.close()
    return True


def detect_lan_ipv4() -> str | None:
    """Return one unambiguous private IPv4 address, otherwise ask for ipconfig."""

    candidates: set[str] = set()
    try:
        addresses = socket.getaddrinfo(
            socket.gethostname(), None, family=socket.AF_INET, type=socket.SOCK_STREAM
        )
    except OSError:
        addresses = []
    for address in addresses:
        candidates.add(address[4][0])

    try:
        route_probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            route_probe.connect(("192.0.2.1", 9))
            candidates.add(route_probe.getsockname()[0])
        finally:
            route_probe.close()
    except OSError:
        pass

    usable = []
    for candidate in candidates:
        try:
            address = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if (
            address.version == 4
            and address.is_private
            and not address.is_loopback
            and not address.is_link_local
            and not address.is_unspecified
        ):
            usable.append(candidate)
    return usable[0] if len(usable) == 1 else None


def log_access_urls() -> None:
    print(f"[INFO] Local access: {LOCAL_BASE_URL}", flush=True)
    lan_ipv4 = detect_lan_ipv4()
    if lan_ipv4:
        print(f"[INFO] LAN access: http://{lan_ipv4}:{PORT}", flush=True)
    else:
        print(
            f"[INFO] LAN access: run ipconfig and open http://<IPv4>:{PORT}",
            flush=True,
        )


def log_ai_provider_mode() -> None:
    try:
        from app.api.unknown_issue import get_ai_provider, _provider_runtime_label
        from app.services.unknown_issue_ai_provider import AIProviderConfigurationError

        provider, provider_label = get_ai_provider()
    except AIProviderConfigurationError as exc:
        print(f"[WARN] AI Provider: configuration error ({exc})", flush=True)
    except Exception as exc:
        print(
            f"[WARN] AI Provider status could not be checked ({type(exc).__name__}).",
            flush=True,
        )
    else:
        print(
            f"[INFO] AI Provider: {_provider_runtime_label(provider, provider_label)}",
            flush=True,
        )


def open_browser_when_ready() -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(HEALTH_URL, timeout=1) as response:
                if response.status == 200:
                    try:
                        opened = webbrowser.open(PAGE_URL, new=2)
                    except Exception:
                        opened = False
                    if opened:
                        print(f"[INFO] Browser opened: {PAGE_URL}", flush=True)
                    else:
                        print(f"[WARN] Open this address manually: {PAGE_URL}", flush=True)
                    return
        except (OSError, urllib.error.URLError):
            time.sleep(0.25)
    print(f"[WARN] Open this address manually: {PAGE_URL}", flush=True)


def main() -> int:
    os.chdir(PROJECT_ROOT)
    try:
        import uvicorn
    except ImportError:
        print("[ERROR] Uvicorn is not installed in the project virtual environment.", flush=True)
        print("Run: .venv\\Scripts\\python.exe -m pip install -r requirements.txt", flush=True)
        return 2

    if not check_project():
        return 3
    log_ai_provider_mode()
    if not check_port():
        return 4

    print(f"[INFO] Listening on all network interfaces: {BIND_HOST}:{PORT}", flush=True)
    log_access_urls()
    print("[INFO] Keep this window open. Close it or press Ctrl+C to stop the server.", flush=True)
    if "--no-browser" in sys.argv[1:]:
        print(f"[INFO] Browser auto-open skipped. Open: {PAGE_URL}", flush=True)
    else:
        threading.Thread(target=open_browser_when_ready, daemon=True).start()

    try:
        uvicorn.run(APP_TARGET, host=BIND_HOST, port=PORT, reload=False)
    except KeyboardInterrupt:
        pass
    except Exception as exc:
        print(f"[ERROR] The web server could not start: {exc}", flush=True)
        return 5
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
