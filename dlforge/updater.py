from __future__ import annotations

import hashlib
import os
import re
import subprocess
import tempfile
import threading
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlparse

from .engine import subprocess_environment, tool_path


LATEST_RELEASE_URL = "https://github.com/yt-dlp/yt-dlp/releases/latest"
OFFICIAL_RELEASE_PATH = "/yt-dlp/yt-dlp/releases/tag/"
OFFICIAL_DOWNLOAD_PREFIX = "https://github.com/yt-dlp/yt-dlp/releases/download/"
USER_AGENT = "DLForge yt-dlp updater (+https://github.com/0higgs/DLForge)"
MAX_CHECKSUM_BYTES = 256 * 1024
MAX_EXECUTABLE_BYTES = 100 * 1024 * 1024


class ResilientUrlOpener:
    """Open update URLs without getting trapped by a stale local proxy."""

    def __init__(self, routes: list[tuple[str, Callable]] | None = None):
        self._routes = routes or self._default_routes()
        self._selected_route: str | None = None

    @staticmethod
    def _default_routes() -> list[tuple[str, Callable]]:
        routes: list[tuple[str, Callable]] = [("configured", urllib.request.urlopen)]

        # urllib normally lets HTTP(S)_PROXY override the Windows Internet
        # Settings proxy.  Build an explicit registry-backed opener so a
        # launcher-provided, stopped localhost proxy cannot mask the current
        # Windows setting.
        registry_reader = getattr(urllib.request, "getproxies_registry", None)
        if callable(registry_reader):
            try:
                windows_proxies = registry_reader()
            except OSError:
                windows_proxies = {}
            if windows_proxies:
                windows_opener = urllib.request.build_opener(
                    urllib.request.ProxyHandler(windows_proxies)
                )
                routes.append(("windows", windows_opener.open))

        direct_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        routes.append(("direct", direct_opener.open))
        return routes

    @property
    def selected_route(self) -> str | None:
        return self._selected_route

    def open(self, request: urllib.request.Request, timeout: float = 12):
        routes = list(self._routes)
        if self._selected_route:
            routes.sort(key=lambda item: item[0] != self._selected_route)

        for _name, opener in routes:
            try:
                response = opener(request, timeout=timeout)
                self._selected_route = _name
                return response
            except Exception as exc:
                if not self._retryable_connection_error(exc):
                    raise

        raise RuntimeError(
            "无法连接 yt-dlp 更新服务器。请启动代理软件，或关闭 Windows 中的失效代理后重试。"
        )

    @staticmethod
    def _retryable_connection_error(exc: Exception) -> bool:
        if isinstance(exc, urllib.error.HTTPError):
            return False
        return isinstance(
            exc,
            (urllib.error.URLError, TimeoutError, ConnectionError, OSError),
        )


@dataclass(frozen=True)
class YtDlpRelease:
    version: str
    executable_url: str
    checksums_url: str


def version_key(version: str) -> tuple[int, ...]:
    """Return a comparable key for yt-dlp's date-based release versions."""
    normalized = version.strip().removeprefix("stable@").lstrip("v")
    parts = re.fullmatch(r"(\d{4})\.(\d{1,2})\.(\d{1,2})(?:\.(\d+))?", normalized)
    if not parts:
        raise ValueError(f"无法识别 yt-dlp 版本号：{version}")
    return tuple(int(part) for part in parts.groups() if part is not None)


def is_newer_version(latest: str, current: str) -> bool:
    return version_key(latest) > version_key(current)


def _request(url: str) -> urllib.request.Request:
    return urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": USER_AGENT,
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )


def _open(opener: Callable | None, request: urllib.request.Request, timeout: float):
    return (opener or urllib.request.urlopen)(request, timeout=timeout)


def _read_limited(response, limit: int) -> bytes:
    length = response.headers.get("Content-Length")
    if length and int(length) > limit:
        raise RuntimeError("更新服务器返回的文件大小异常。")
    data = response.read(limit + 1)
    if len(data) > limit:
        raise RuntimeError("更新服务器返回的文件超过安全大小限制。")
    return data


def fetch_latest_release(opener: Callable | None = None) -> YtDlpRelease:
    # GitHub's /releases/latest redirect selects the latest stable release and
    # does not consume the unauthenticated REST API rate limit shared by many
    # users on the same proxy exit IP.
    with _open(opener, _request(LATEST_RELEASE_URL), 12) as response:
        final_url = response.geturl()

    parsed = urlparse(final_url)
    if parsed.scheme != "https" or parsed.netloc.lower() != "github.com":
        raise RuntimeError("yt-dlp 最新版本跳转到了非官方地址。")
    if not parsed.path.startswith(OFFICIAL_RELEASE_PATH):
        raise RuntimeError("无法从 yt-dlp 官方 Release 识别最新版本。")
    tag_name = unquote(parsed.path[len(OFFICIAL_RELEASE_PATH) :]).strip("/")
    if not tag_name or "/" in tag_name:
        raise RuntimeError("无法从 yt-dlp 官方 Release 识别最新版本。")
    version = tag_name.lstrip("v")
    version_key(version)
    expected_prefix = f"{OFFICIAL_DOWNLOAD_PREFIX}{tag_name}/"
    executable_url = f"{expected_prefix}yt-dlp.exe"
    checksums_url = f"{expected_prefix}SHA2-256SUMS"
    return YtDlpRelease(version, executable_url, checksums_url)


def read_ytdlp_version(executable: str | Path) -> str:
    creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
    result = subprocess.run(
        [str(executable), "--version"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
        creationflags=creationflags,
        env=subprocess_environment(),
        check=False,
    )
    if result.returncode != 0:
        raise RuntimeError("无法读取当前 yt-dlp 核心版本。")
    version = result.stdout.strip().splitlines()[0]
    version_key(version)
    return version


def parse_executable_checksum(text: str) -> str:
    for line in text.splitlines():
        match = re.fullmatch(r"([0-9a-fA-F]{64})\s+\*?yt-dlp\.exe", line.strip())
        if match:
            return match.group(1).lower()
    raise RuntimeError("官方校验文件中没有 yt-dlp.exe 的 SHA-256。")


def _download_to_file(url: str, destination: Path, opener: Callable | None = None) -> str:
    digest = hashlib.sha256()
    total = 0
    with _open(opener, _request(url), 45) as response, destination.open("wb") as output:
        length = response.headers.get("Content-Length")
        if length and int(length) > MAX_EXECUTABLE_BYTES:
            raise RuntimeError("yt-dlp 更新文件大小异常。")
        while True:
            chunk = response.read(1024 * 1024)
            if not chunk:
                break
            total += len(chunk)
            if total > MAX_EXECUTABLE_BYTES:
                raise RuntimeError("yt-dlp 更新文件超过安全大小限制。")
            output.write(chunk)
            digest.update(chunk)
        output.flush()
        os.fsync(output.fileno())
    if total < 1024 * 1024:
        raise RuntimeError("下载的 yt-dlp 更新文件不完整。")
    return digest.hexdigest()


def install_release(
    release: YtDlpRelease,
    target: str | Path,
    opener: Callable | None = None,
    version_reader: Callable[[str | Path], str] = read_ytdlp_version,
) -> str:
    """Download, verify, self-test, and atomically replace yt-dlp.exe."""
    target_path = Path(target).resolve()
    target_path.parent.mkdir(parents=True, exist_ok=True)

    with _open(opener, _request(release.checksums_url), 20) as response:
        checksum_text = _read_limited(response, MAX_CHECKSUM_BYTES).decode("utf-8")
    expected_sha256 = parse_executable_checksum(checksum_text)

    handle, staged_name = tempfile.mkstemp(
        prefix=".yt-dlp-update-",
        suffix=".exe",
        dir=target_path.parent,
    )
    os.close(handle)
    staged = Path(staged_name)
    try:
        actual_sha256 = _download_to_file(release.executable_url, staged, opener)
        if actual_sha256 != expected_sha256:
            raise RuntimeError("yt-dlp 更新文件 SHA-256 校验失败，已保留原核心。")
        downloaded_version = version_reader(staged)
        if version_key(downloaded_version) != version_key(release.version):
            raise RuntimeError("下载的 yt-dlp 核心版本与官方 Release 不一致。")
        os.replace(staged, target_path)
        return downloaded_version
    finally:
        if staged.exists():
            staged.unlink()


class YtDlpUpdater:
    def __init__(
        self,
        emit: Callable[[dict], None],
        network: ResilientUrlOpener | None = None,
    ):
        self.emit = emit
        self._network = network or ResilientUrlOpener()
        self._lock = threading.Lock()
        self._checking = False
        self._installing = False

    def check_async(self, manual: bool = False) -> bool:
        with self._lock:
            if self._checking or self._installing:
                return False
            self._checking = True
        threading.Thread(target=self._check_worker, args=(manual,), daemon=True).start()
        return True

    def _check_worker(self, manual: bool) -> None:
        try:
            executable = tool_path("yt-dlp")
            current = read_ytdlp_version(executable)
            release = fetch_latest_release(self._network.open)
            if is_newer_version(release.version, current):
                self.emit(
                    {
                        "type": "core_update_available",
                        "current": current,
                        "latest": release.version,
                        "release": release,
                    }
                )
            elif manual:
                self.emit({"type": "core_update_current", "version": current})
        except Exception as exc:
            if manual:
                self.emit({"type": "core_update_check_error", "message": str(exc)})
        finally:
            with self._lock:
                self._checking = False

    def install_async(self, release: YtDlpRelease) -> bool:
        with self._lock:
            if self._checking or self._installing:
                return False
            self._installing = True
        threading.Thread(target=self._install_worker, args=(release,), daemon=True).start()
        return True

    def _install_worker(self, release: YtDlpRelease) -> None:
        self.emit({"type": "core_update_started", "version": release.version})
        try:
            version = install_release(
                release,
                tool_path("yt-dlp"),
                opener=self._network.open,
            )
            self.emit({"type": "core_update_installed", "version": version})
        except Exception as exc:
            self.emit({"type": "core_update_error", "message": str(exc)})
        finally:
            with self._lock:
                self._installing = False

