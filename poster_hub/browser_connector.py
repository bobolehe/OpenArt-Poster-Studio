from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import urlparse


class BrowserConnectorManager:
    """Keep the optional local Chrome connector available for Amazon research."""

    def __init__(self, root: Path, base_url: str, browser: str = "chrome"):
        self.root = root.resolve()
        self.base_url = str(base_url or "http://127.0.0.1:3456").rstrip("/")
        self.browser = browser
        self.process: subprocess.Popen | None = None
        self.thread: threading.Thread | None = None
        self.lock = threading.Lock()

    def configure(self, base_url: str) -> None:
        self.base_url = str(base_url or "http://127.0.0.1:3456").rstrip("/")

    def _request(self, path: str, timeout: float = 1.5) -> dict:
        with urllib.request.urlopen(self.base_url + path, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))

    def status(self, timeout: float = 1.2) -> dict:
        try:
            health = self._request("/health", timeout)
        except Exception as exc:
            return {
                "state": "service_not_running",
                "proxy_running": False,
                "browser_connected": False,
                "browser": None,
                "base_url": self.base_url,
                "message": "浏览器连接服务尚未启动，系统会在需要时自动启动。",
                "error": str(exc),
            }
        browser = health.get("browser") or {}
        connected = bool(health.get("connected"))
        return {
            "state": "connected" if connected else "browser_not_connected",
            "proxy_running": True,
            "browser_connected": connected,
            "browser": browser.get("label") or browser.get("id"),
            "base_url": self.base_url,
            "message": (
                f"已连接 {browser.get('label') or browser.get('id') or '浏览器'}，Amazon 提词可直接使用。"
                if connected
                else "连接服务已启动，正在等待 Chrome；系统会尝试打开 Chrome 并重新连接。"
            ),
            "error": None,
        }

    def _local_port(self) -> int | None:
        parsed = urlparse(self.base_url)
        if parsed.scheme != "http" or parsed.hostname not in {"127.0.0.1", "localhost", "::1"}:
            return None
        return parsed.port or 80

    def _proxy_script(self) -> Path | None:
        configured = os.environ.get("POSTER_HUB_CDP_PROXY_SCRIPT")
        candidates = [
            Path(configured) if configured else None,
            Path.home() / ".cc-switch" / "skills" / "web-access" / "scripts" / "cdp-proxy.mjs",
        ]
        return next((path.resolve() for path in candidates if path and path.is_file()), None)

    def _node(self) -> str | None:
        configured = os.environ.get("POSTER_HUB_NODE")
        if configured and Path(configured).is_file():
            return str(Path(configured).resolve())
        return shutil.which("node")

    def _chrome(self) -> str | None:
        configured = os.environ.get("POSTER_HUB_CHROME")
        candidates = [
            Path(configured) if configured else None,
            Path(os.environ.get("PROGRAMFILES", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("PROGRAMFILES(X86)", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
            Path(os.environ.get("LOCALAPPDATA", "")) / "Google" / "Chrome" / "Application" / "chrome.exe",
        ]
        existing = next((str(path.resolve()) for path in candidates if path and path.is_file()), None)
        return existing or shutil.which("chrome") or shutil.which("google-chrome")

    def _browser_running(self) -> bool:
        if os.name != "nt":
            return False
        try:
            result = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq chrome.exe", "/NH"],
                capture_output=True,
                text=True,
                timeout=5,
                creationflags=subprocess.CREATE_NO_WINDOW,
            )
            return "chrome.exe" in result.stdout.lower()
        except Exception:
            return False

    def _start_browser(self) -> bool:
        if self._browser_running():
            return False
        chrome = self._chrome()
        if not chrome:
            raise RuntimeError("未找到 Chrome 安装位置")
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        subprocess.Popen(
            [chrome],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )
        return True

    def _start_proxy(self, port: int) -> bool:
        node = self._node()
        script = self._proxy_script()
        if not node:
            raise RuntimeError("未找到 Node.js")
        if not script:
            raise RuntimeError("未找到浏览器连接服务脚本 cdp-proxy.mjs")
        log_path = self.root / "data" / "logs" / "browser-connector.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        environment = {**os.environ, "CDP_PROXY_PORT": str(port)}
        flags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
        with log_path.open("ab") as log:
            self.process = subprocess.Popen(
                [node, str(script), "--browser", self.browser],
                cwd=script.parent,
                stdout=log,
                stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL,
                env=environment,
                creationflags=flags,
            )
        return True

    def ensure(self, wait_seconds: float = 12.0) -> dict:
        with self.lock:
            current = self.status(0.7)
            if current["browser_connected"]:
                current["actions"] = []
                return current
            port = self._local_port()
            if port is None:
                current["message"] = "当前填写的是外部连接地址，请先启动该地址对应的浏览器连接服务。"
                current["actions"] = []
                return current
            actions: list[str] = []
            try:
                if self._start_browser():
                    actions.append("started_chrome")
                if not current["proxy_running"]:
                    self._start_proxy(port)
                    actions.append("started_connector")
            except Exception as exc:
                current["state"] = "start_error"
                current["message"] = str(exc)
                current["error"] = str(exc)
                current["actions"] = actions
                return current

            deadline = time.monotonic() + max(1.0, float(wait_seconds))
            latest = current
            while time.monotonic() < deadline:
                time.sleep(0.5)
                latest = self.status(0.7)
                if latest["proxy_running"] and not latest["browser_connected"]:
                    try:
                        self._request("/targets", 1.5)
                    except Exception:
                        pass
                    latest = self.status(0.7)
                if latest["browser_connected"]:
                    break
            latest["actions"] = actions
            if latest["proxy_running"] and not latest["browser_connected"]:
                latest["message"] = (
                    "Chrome 已打开。首次使用请在 Chrome 地址栏打开 "
                    "chrome://inspect/#remote-debugging，启用允许远程调试后再点一次重新连接。"
                )
            return latest

    def ensure_async(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(
            target=self.ensure,
            kwargs={"wait_seconds": 15.0},
            name="browser-connector",
            daemon=True,
        )
        self.thread.start()

    def close(self) -> None:
        process = self.process
        if process and process.poll() is None:
            process.terminate()
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()

