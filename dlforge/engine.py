from __future__ import annotations

import json
import locale
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Callable


PROGRESS_PREFIX = "DLFORGE_PROGRESS:"
FILE_PREFIX = "DLFORGE_FILE:"
PROXY_ENVIRONMENT_VARIABLES = {
    "HTTP_PROXY",
    "HTTPS_PROXY",
    "ALL_PROXY",
    "FTP_PROXY",
    "NO_PROXY",
}


@dataclass(frozen=True)
class DownloadOptions:
    url: str
    output_dir: Path
    preset: str
    playlist: bool = False
    subtitles: bool = False
    playlist_items: tuple[int, ...] = ()
    expected_items: tuple[int, ...] = ()


def decode_subprocess_output(data: bytes) -> str:
    """Decode yt-dlp output without corrupting localized Windows filenames."""
    encodings = ("utf-8", locale.getpreferredencoding(False), "mbcs", "gb18030")
    tried: set[str] = set()
    for encoding in encodings:
        normalized = encoding.lower()
        if normalized in tried:
            continue
        tried.add(normalized)
        try:
            return data.decode(encoding)
        except (UnicodeDecodeError, LookupError):
            continue
    return data.decode("utf-8", errors="replace")


def app_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[1]


def _bundled_tool_candidates(name: str) -> list[Path]:
    suffix = ".exe" if os.name == "nt" else ""
    candidates = [app_root() / "tools" / f"{name}{suffix}"]
    if getattr(sys, "frozen", False):
        # The installer keeps updateable tools beside DLForge.exe instead of
        # inside PyInstaller's private runtime directory.
        candidates.insert(0, Path(sys.executable).resolve().parent / "tools" / f"{name}{suffix}")
    return candidates


def subprocess_environment(*, ignore_proxy_environment: bool = False) -> dict[str, str]:
    """Return an isolated environment for bundled media tools.

    A downloaded Windows executable may be subject to redirection-trust
    mitigation.  Traversing a Microsoft Store or other untrusted junction on
    the user's PATH can then raise WinError 448 before yt-dlp even reaches the
    supplied URL.  Frozen builds need only their private tools and Windows
    system directories, so never expose the user's PATH to their subprocesses.
    """
    environment = os.environ.copy()
    if getattr(sys, "frozen", False):
        roots = [candidate.parent for candidate in _bundled_tool_candidates("yt-dlp")]
        if os.name == "nt":
            windows = Path(environment.get("SystemRoot") or r"C:\Windows")
            roots.extend((windows / "System32", windows, windows / "System32" / "Wbem"))
        paths: list[str] = []
        seen: set[str] = set()
        for root in roots:
            value = str(root)
            key = os.path.normcase(value)
            if key not in seen:
                seen.add(key)
                paths.append(value)
        environment["PATH"] = os.pathsep.join(paths)
        environment.pop("PYTHONHOME", None)
        environment.pop("PYTHONPATH", None)
    if ignore_proxy_environment:
        for name in tuple(environment):
            if name.upper() in PROXY_ENVIRONMENT_VARIABLES:
                environment.pop(name, None)
    return environment


def tool_path(name: str) -> str:
    suffix = ".exe" if os.name == "nt" else ""
    for bundled in _bundled_tool_candidates(name):
        if bundled.exists():
            return str(bundled)
    if getattr(sys, "frozen", False):
        raise FileNotFoundError(f"发布包不完整：缺少内置组件 {name}{suffix}。请重新安装 DLForge。")
    found = shutil.which(name)
    if found:
        return found
    raise FileNotFoundError(f"找不到 {name}。请先运行 scripts/prepare_tools.ps1。")


def _startupinfo() -> subprocess.STARTUPINFO | None:
    if os.name != "nt":
        return None
    info = subprocess.STARTUPINFO()
    info.dwFlags |= subprocess.STARTF_USESHOWWINDOW
    return info


class DownloadEngine:
    def __init__(self, emit: Callable[[dict], None]):
        self.emit = emit
        self._process: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()
        self._cancel_requested = False
        self._completed_items: set[int] = set()
        self._saved_count = 0
        self._expected_items: tuple[int, ...] = ()
        self._ignore_proxy_environment = False
        self._direct_connection = False

    def inspect(self, url: str) -> None:
        threading.Thread(target=self._inspect_worker, args=(url,), daemon=True).start()

    def _inspect_worker(self, url: str) -> None:
        self.emit({"type": "inspect_started"})
        try:
            self._ignore_proxy_environment = False
            self._direct_connection = False
            connection_fallback: str | None = None
            command = [
                tool_path("yt-dlp"),
                "--ignore-config",
                "--no-js-runtimes",
                "--js-runtimes",
                f"deno:{tool_path('deno')}",
                "--dump-single-json",
                "--no-warnings",
                "--flat-playlist",
                url,
            ]
            result = self._run_inspection(command)
            if result.returncode != 0:
                proxy_error = decode_subprocess_output(result.stderr)
                if not self._is_proxy_connection_error(proxy_error):
                    raise RuntimeError(self._last_error(proxy_error))

                # A launcher or a stopped proxy client may leave stale
                # HTTP(S)_PROXY values in DLForge's process.  Retry without
                # those values first so Windows' current proxy setting can be
                # used, then make one final direct-connection attempt.
                self._ignore_proxy_environment = True
                result = self._run_inspection(command, ignore_proxy_environment=True)
                connection_fallback = "system_proxy"
                if result.returncode != 0:
                    system_error = decode_subprocess_output(result.stderr)
                    direct_command = [command[0], "--proxy", "", *command[1:]]
                    result = self._run_inspection(direct_command, ignore_proxy_environment=True)
                    self._direct_connection = True
                    connection_fallback = "direct"
                    if result.returncode != 0:
                        direct_error = decode_subprocess_output(result.stderr)
                        raise RuntimeError(self._proxy_failure_message(proxy_error, system_error, direct_error))
            data = json.loads(decode_subprocess_output(result.stdout))
            event = self._metadata_event(data, url)
            if connection_fallback:
                event["connection_fallback"] = connection_fallback
            self.emit(event)
        except Exception as exc:
            self.emit({"type": "inspect_error", "message": f"链接解析失败：{exc}"})

    @staticmethod
    def _run_inspection(
        command: list[str], *, ignore_proxy_environment: bool = False
    ) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            command,
            capture_output=True,
            startupinfo=_startupinfo(),
            env=subprocess_environment(ignore_proxy_environment=ignore_proxy_environment),
            timeout=45,
        )

    def download(self, options: DownloadOptions) -> None:
        with self._lock:
            self._cancel_requested = False
        threading.Thread(target=self._download_worker, args=(options,), daemon=True).start()

    def _download_worker(self, options: DownloadOptions) -> None:
        try:
            self._completed_items.clear()
            self._saved_count = 0
            self._expected_items = options.expected_items
            options.output_dir.mkdir(parents=True, exist_ok=True)
            command = self._build_command(options)
            self.emit({"type": "started", "command": command})
            creationflags = 0
            if os.name == "nt":
                creationflags = subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP
            process = subprocess.Popen(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                bufsize=0,
                startupinfo=_startupinfo(),
                creationflags=creationflags,
                env=subprocess_environment(ignore_proxy_environment=self._ignore_proxy_environment),
            )
            with self._lock:
                self._process = process
                cancel_immediately = self._cancel_requested
            if cancel_immediately:
                self._terminate_process_tree(process)
            assert process.stdout is not None
            for raw_line in process.stdout:
                self._parse_line(decode_subprocess_output(raw_line.rstrip(b"\r\n")))
            return_code = process.wait()
            with self._lock:
                self._process = None
                cancelled = self._cancel_requested
            if cancelled:
                self.emit({"type": "cancelled"})
            elif return_code == 0:
                self.emit({"type": "finished"})
            elif self._saved_count:
                expected = set(options.expected_items)
                failed_items = tuple(sorted(expected - self._completed_items))
                completed = len(self._completed_items) if expected else self._saved_count
                self.emit(
                    {
                        "type": "partial",
                        "completed": completed,
                        "expected": len(expected) or None,
                        "failed_items": failed_items,
                        "return_code": return_code,
                    }
                )
            else:
                self.emit({"type": "error", "message": f"下载失败（退出码 {return_code}），请查看任务日志。"})
        except Exception as exc:
            with self._lock:
                self._process = None
            self.emit({"type": "error", "message": str(exc)})

    def _build_command(self, options: DownloadOptions) -> list[str]:
        ffmpeg = tool_path("ffmpeg")
        command = [
            tool_path("yt-dlp"),
            "--ignore-config",
            "--no-js-runtimes",
            "--js-runtimes",
            f"deno:{tool_path('deno')}",
            "--newline",
            "--windows-filenames",
            "--no-color",
            "--progress",
            "--ffmpeg-location",
            str(Path(ffmpeg).parent),
            "--progress-template",
            f"download:{PROGRESS_PREFIX}%(playlist_index|)s|%(progress._percent_str)s|%(progress._speed_str)s|%(progress._eta_str)s",
            "--print",
            f"after_move:{FILE_PREFIX}%(playlist_index|)s|%(filepath)s",
            "--output",
            str(options.output_dir / "%(title).180B [%(id)s].%(ext)s"),
        ]
        if self._direct_connection:
            command[1:1] = ["--proxy", ""]
        presets = {
            "best": ["-f", "bv*+ba/b", "--merge-output-format", "mp4"],
            "1080": ["-f", "bv*[height<=1080]+ba/b[height<=1080]", "--merge-output-format", "mp4"],
            "720": ["-f", "bv*[height<=720]+ba/b[height<=720]", "--merge-output-format", "mp4"],
            "audio": ["-f", "ba/b", "-x", "--audio-format", "mp3", "--audio-quality", "0"],
        }
        command.extend(presets[options.preset])
        command.append("--yes-playlist" if options.playlist else "--no-playlist")
        if options.playlist and options.playlist_items:
            command.extend(["--playlist-items", ",".join(str(item) for item in options.playlist_items)])
        if options.subtitles:
            command.extend(["--write-subs", "--write-auto-subs", "--sub-langs", "zh.*,en.*", "--convert-subs", "srt"])
        command.append(options.url)
        return command

    def cancel(self) -> None:
        with self._lock:
            process = self._process
            self._cancel_requested = True
        if process and process.poll() is None:
            self.emit({"type": "cancelling"})
            self._terminate_process_tree(process)

    @staticmethod
    def _terminate_process_tree(process: subprocess.Popen[bytes]) -> None:
        if os.name == "nt":
            subprocess.run(
                ["taskkill.exe", "/PID", str(process.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                startupinfo=_startupinfo(),
                creationflags=subprocess.CREATE_NO_WINDOW,
                check=False,
            )
        else:
            process.terminate()

    def _metadata_event(self, data: dict, url: str) -> dict:
        entries = data.get("entries") or []
        is_playlist = data.get("_type") in {"playlist", "multi_video"} or bool(entries)
        event = {
            "type": "metadata",
            "title": data.get("title") or "未命名视频",
            "uploader": data.get("uploader") or data.get("channel") or "未知作者",
            "duration": data.get("duration"),
            "thumbnail": data.get("thumbnail"),
            "entries": [],
        }
        if not is_playlist:
            return event

        event["entries"] = [
            {
                "index": index,
                "title": entry.get("title") or f"第 {index} 项",
                "duration": entry.get("duration"),
                "url": entry.get("url") or entry.get("webpage_url"),
            }
            for index, entry in enumerate(entries, 1)
        ]
        bili = self._bilibili_metadata(url)
        if bili:
            event.update({key: value for key, value in bili.items() if key != "entries" and value is not None})
            if bili.get("entries"):
                event["entries"] = bili["entries"]
        elif entries:
            first = entries[0]
            event["uploader"] = event["uploader"] if event["uploader"] != "未知作者" else (first.get("uploader") or first.get("channel") or "未知作者")
        return event

    @staticmethod
    def _bilibili_metadata(url: str) -> dict | None:
        host = urllib.parse.urlparse(url).hostname or ""
        if host.lower() not in {"bilibili.com", "www.bilibili.com", "m.bilibili.com"}:
            return None
        match = re.search(r"/(BV[0-9A-Za-z]+)", url, re.IGNORECASE)
        if not match:
            return None
        endpoint = "https://api.bilibili.com/x/web-interface/view?" + urllib.parse.urlencode({"bvid": match.group(1)})
        request = urllib.request.Request(endpoint, headers={"User-Agent": "Mozilla/5.0 DLForge/0.2"})
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                payload = json.load(response)
            info = payload.get("data") if payload.get("code") == 0 else None
            if not info:
                return None
            pages = info.get("pages") or []
            return {
                "title": info.get("title"),
                "uploader": (info.get("owner") or {}).get("name"),
                "duration": info.get("duration"),
                "thumbnail": info.get("pic"),
                "entries": [
                    {
                        "index": page.get("page") or index,
                        "title": page.get("part") or f"第 {index} 集",
                        "duration": page.get("duration"),
                        "url": f"https://www.bilibili.com/video/{match.group(1)}?p={page.get('page') or index}",
                    }
                    for index, page in enumerate(pages, 1)
                ],
            }
        except (OSError, ValueError, json.JSONDecodeError):
            return None

    def _parse_line(self, line: str) -> None:
        if line.startswith(PROGRESS_PREFIX):
            fields = line[len(PROGRESS_PREFIX) :].split("|", 3)
            try:
                item_index = int(fields[0])
            except (ValueError, IndexError):
                item_index = None
            match = re.search(r"([\d.]+)%", fields[1] if len(fields) > 1 else "")
            item_percent = float(match.group(1)) if match else 0.0
            total = len(self._expected_items) or 1
            completed = len(self._completed_items)
            overall_percent = min(100.0, (completed + item_percent / 100.0) / total * 100.0)
            self.emit(
                {
                    "type": "progress",
                    "percent": overall_percent,
                    "item_percent": item_percent,
                    "item_index": item_index,
                    "completed": completed,
                    "total": total,
                    "speed": fields[2].strip() if len(fields) > 2 else "",
                    "eta": fields[3].strip() if len(fields) > 3 else "",
                }
            )
        elif line.startswith(FILE_PREFIX):
            item_text, separator, path = line[len(FILE_PREFIX) :].partition("|")
            if not separator:
                path = item_text
                item_text = ""
            try:
                item_index = int(item_text)
            except ValueError:
                item_index = None
            if item_index is not None:
                self._completed_items.add(item_index)
            self._saved_count += 1
            self.emit(
                {
                    "type": "file",
                    "path": path,
                    "item_index": item_index,
                    "completed": len(self._completed_items) if self._expected_items else self._saved_count,
                    "total": len(self._expected_items) or 1,
                }
            )
        elif line:
            self.emit({"type": "log", "message": line})

    @staticmethod
    def _last_error(stderr: str) -> str:
        lines = [line.strip() for line in stderr.splitlines() if line.strip()]
        return lines[-1] if lines else "未知错误"

    @classmethod
    def _compact_error(cls, stderr: str, limit: int = 180) -> str:
        error = cls._last_error(stderr)
        if len(error) <= limit:
            return error
        return f"{error[: limit - 3]}..."

    @staticmethod
    def _is_proxy_connection_error(stderr: str) -> bool:
        message = stderr.lower()
        return "proxy" in message and any(
            marker in message
            for marker in (
                "unable to connect",
                "connection refused",
                "failed to establish a new connection",
                "winerror 10061",
            )
        )

    @classmethod
    def _proxy_failure_message(cls, process_error: str, system_error: str, direct_error: str) -> str:
        return (
            "检测到代理配置无法连接，DLForge 已自动尝试 Windows 当前网络设置和直连，但都未成功。"
            "请启动代理软件，或在 Windows“网络和 Internet → 代理”中关闭失效代理后重试。"
            f" 进程代理：{cls._compact_error(process_error)}"
            f"；系统网络：{cls._compact_error(system_error)}"
            f"；直连：{cls._compact_error(direct_error)}"
        )
