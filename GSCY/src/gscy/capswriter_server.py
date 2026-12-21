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


_MODEL_TYPE_RE = re.compile(r"^(\s*model_type\s*=\s*)['\"]([^'\"]+)['\"]", re.MULTILINE)


def read_server_model(server_dir: Path) -> str | None:
    """读取 config_server.py 里当前的 model_type；文件或字段不存在时返回 None。"""
    cfg_file = server_dir / "config_server.py"
    if not cfg_file.exists():
        return None
    match = _MODEL_TYPE_RE.search(cfg_file.read_text(encoding="utf-8"))
    return match.group(2) if match else None


def ensure_server_model(server_dir: Path, model_type: str = "sensevoice") -> bool:
    """把 config_server.py 的 model_type 改成指定引擎；返回是否发生了修改。"""
    cfg_file = server_dir / "config_server.py"
    if not cfg_file.exists():
        return False
    text = cfg_file.read_text(encoding="utf-8")
    new_text, count = _MODEL_TYPE_RE.subn(rf"\g<1>'{model_type}'", text, count=1)
    if count == 0 or new_text == text:
        return False
    cfg_file.write_text(new_text, encoding="utf-8")
    logger.info("已将 CapsWriter config_server.py 的 model_type 设置为 %s", model_type)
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


_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


def parse_listening_pid(netstat_output: str, port: int) -> int | None:
    """从 ``netstat -ano -p TCP`` 的输出里解析监听指定端口的进程 PID。"""
    suffix = f":{port}"
    for line in netstat_output.splitlines():
        parts = line.split()
        if len(parts) < 5 or parts[0].upper() != "TCP":
            continue
        local, state, pid = parts[1], parts[3].upper(), parts[4]
        if state != "LISTENING" or not local.endswith(suffix):
            continue
        if pid.isdigit():
            return int(pid)
    return None


def parse_tasklist_image(tasklist_output: str) -> str | None:
    """从 ``tasklist /FO CSV /NH`` 的输出里解析进程名（如 start_server.exe）。"""
    for line in tasklist_output.splitlines():
        line = line.strip()
        if line.startswith('"'):
            parts = line.split('"')
            if len(parts) >= 2 and parts[1]:
                return parts[1]
    return None


def find_listening_pid(port: int) -> int | None:
    try:
        out = subprocess.run(
            ["netstat", "-ano", "-p", "TCP"],
            capture_output=True, text=True, errors="replace", timeout=10,
            creationflags=_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("netstat 查询失败: %s", exc)
        return None
    return parse_listening_pid(out, port)


def process_image_name(pid: int) -> str | None:
    try:
        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
            capture_output=True, text=True, errors="replace", timeout=10,
            creationflags=_NO_WINDOW,
        ).stdout
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("tasklist 查询失败: %s", exc)
        return None
    return parse_tasklist_image(out)


def terminate_process_tree(pid: int) -> bool:
    try:
        proc = subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            capture_output=True, text=True, errors="replace", timeout=15,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("taskkill 失败: %s", exc)
        return False
    return proc.returncode == 0


def stop_capswriter_server(port: int, wait: float = 10.0) -> bool:
    """结束占用端口的 CapsWriter 服务端（仅当进程名是 start_server.exe 时才动手）。

    返回 True 表示端口已释放；找不到进程、不是 CapsWriter 或没关掉都返回 False。
    """
    pid = find_listening_pid(port)
    if pid is None:
        return False
    image = process_image_name(pid)
    if (image or "").lower() != "start_server.exe":
        logger.warning(
            "端口 %d 被 %s (PID %d) 占用，不是 CapsWriter 的 start_server.exe，不自动结束",
            port, image or "未知进程", pid,
        )
        return False
    logger.info("正在关闭旧引擎的 CapsWriter 服务端（PID %d）…", pid)
    terminate_process_tree(pid)
    deadline = time.time() + wait
    while time.time() < deadline:
        if find_listening_pid(port) is None:
            return True
        time.sleep(0.3)
    return False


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
            current = read_server_model(self.server_dir)
            if not current or current == self.cfg.model_type:
                logger.info(
                    "CapsWriter 服务端已在运行: %s（引擎 %s）",
                    self.cfg.url,
                    current or self.cfg.model_type,
                )
                return
            # 引擎与当前配置不一致（例如界面切换了性能档位）：尝试关掉旧服务端再按新引擎启动
            if self.cfg.autostart and stop_capswriter_server(self.host_port[1]):
                logger.info(
                    "已关闭旧引擎的 CapsWriter 服务端并切换引擎: %s -> %s",
                    current,
                    self.cfg.model_type,
                )
            else:
                logger.warning(
                    "CapsWriter 服务端已在运行（引擎 %s），与配置 [capswriter].model_type=%s 不一致；"
                    "改引擎需先关闭服务端再重启",
                    current,
                    self.cfg.model_type,
                )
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

        ensure_server_model(entry.parent, self.cfg.model_type)
        logger.info("启动 CapsWriter 服务端（引擎 %s）", self.cfg.model_type)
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
