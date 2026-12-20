"""CapsWriter-Offline 服务端的探测、配置修正与自动启动。"""

from __future__ import annotations

import logging
import re
import socket
import subprocess
import time
from pathlib import Path
from urllib.parse import urlsplit

from .config import CapsWriterConfig, ROOT

logger = logging.getLogger(__name__)


def split_ws_url(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    host = parts.hostname or "127.0.0.1"
    port = parts.port or 6016
    return host, port


def is_port_open(host: str, port: int, timeout: float = 0.5) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def ensure_sensevoice_config(server_dir: Path) -> bool:
    """把 config_server.py 的 model_type 改成 sensevoice；返回是否发生了修改。"""
    cfg_file = server_dir / "config_server.py"
    if not cfg_file.exists():
        return False
    text = cfg_file.read_text(encoding="utf-8")
    new_text, count = re.subn(
        r"^(\s*model_type\s*=\s*)['\"][^'\"]+['\"]",
        r"\1'sensevoice'",
        text,
        count=1,
        flags=re.MULTILINE,
    )
    if count == 0 or new_text == text:
        return False
    cfg_file.write_text(new_text, encoding="utf-8")
    logger.info("已将 CapsWriter config_server.py 的 model_type 设置为 sensevoice")
    return True


def find_server_entry(server_dir: Path) -> Path | None:
    """定位 CapsWriter 服务端启动入口（优先 exe，其次 py 源码）。"""
    if not server_dir.is_dir():
        return None
    for name in ("start_server.exe", "start_server.py"):
        direct = server_dir / name
        if direct.exists():
            return direct
    for name in ("start_server.exe", "start_server.py"):
        found = next(server_dir.rglob(name), None)
        if found is not None:
            return found
    return None


class CapsWriterServerLauncher:
    """负责保证 CapsWriter 服务端在运行，并记录由本程序拉起的进程。"""

    def __init__(self, cfg: CapsWriterConfig, log_dir: Path):
        self.cfg = cfg
        server_dir = Path(cfg.server_dir)
        self.server_dir = server_dir if server_dir.is_absolute() else ROOT / server_dir
        self.log_dir = log_dir
        self._proc: subprocess.Popen | None = None

    @property
    def host_port(self) -> tuple[str, int]:
        return split_ws_url(self.cfg.url)

    def is_running(self) -> bool:
        host, port = self.host_port
        return is_port_open(host, port)

    def ensure_running(self) -> None:
        if self.is_running():
            logger.info("CapsWriter 服务端已在运行: %s", self.cfg.url)
            return
        if not self.cfg.autostart:
            raise RuntimeError(
                f"CapsWriter 服务端未启动（{self.cfg.url}），且配置中关闭了自动启动。"
            )

        server_dir = self.server_dir
        entry = find_server_entry(server_dir)
        if entry is None:
            raise RuntimeError(
                f"未找到 CapsWriter 服务端（{server_dir}）。请先运行 scripts\\setup_env.ps1 与 scripts\\download_models.ps1"
            )
        if entry.suffix == ".py":
            raise RuntimeError(
                f"仅找到源码入口 {entry}，请使用 CapsWriter 发行版（含 start_server.exe）或将 models 解压到正确目录"
            )

        ensure_sensevoice_config(entry.parent)
        self.log_dir.mkdir(parents=True, exist_ok=True)
        out_log = open(self.log_dir / "capswriter-server.log", "ab", buffering=0)
        logger.info("启动 CapsWriter 服务端: %s", entry)
        flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW if hasattr(subprocess, "CREATE_NO_WINDOW") else 0
        self._proc = subprocess.Popen(
            [str(entry)],
            cwd=str(entry.parent),
            stdout=out_log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL,
            creationflags=flags,
        )

        deadline = time.time() + float(self.cfg.start_timeout)
        while time.time() < deadline:
            if self.is_running():
                logger.info("CapsWriter 服务端已就绪: %s", self.cfg.url)
                return
            if self._proc.poll() is not None:
                raise RuntimeError(
                    f"CapsWriter 服务端启动后立即退出（退出码 {self._proc.returncode}），"
                    f"请查看 {self.log_dir / 'capswriter-server.log'}"
                )
            time.sleep(0.5)
        raise RuntimeError(
            f"等待 CapsWriter 服务端就绪超时（{self.cfg.start_timeout:.0f}s），请查看 {self.log_dir / 'capswriter-server.log'}"
        )

    def stop_if_started(self) -> None:
        if self._proc is None:
            return
        if not self.cfg.stop_on_exit:
            self._proc = None
            return
        try:
            if self._proc.poll() is None:
                self._proc.terminate()
                self._proc.wait(timeout=5)
        except Exception as exc:  # pragma: no cover
            logger.warning("停止 CapsWriter 服务端失败: %s", exc)
        finally:
            self._proc = None
