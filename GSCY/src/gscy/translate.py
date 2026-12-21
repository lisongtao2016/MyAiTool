"""机器翻译：Ollama 本地大模型（离线）、OpenAI 兼容接口（在线可选）、echo（调试）。"""

from __future__ import annotations

import json
import logging
import time
from typing import Callable, Protocol

import httpx

from .config import MTConfig, OllamaConfig, OpenAIConfig

logger = logging.getLogger(__name__)

ZH_TO_JA = "zh"
JA_TO_ZH = "ja"

_SYSTEM_PROMPT = {
    ZH_TO_JA: (
        "你是专业的中日同声传译。把用户给出的中文口语翻译成自然、地道的日语。"
        "只输出日语译文本身，不要解释、不要注音、不要加引号或任何多余内容。"
        "保留人名、数字、专有名词；若原文是语气词或短促回应，译成对应的日语口语表达。"
    ),
    JA_TO_ZH: (
        "你是专业的中日同声传译。把用户给出的日语口语翻译成自然、地道的简体中文。"
        "只输出中文译文本身，不要解释、不要注音、不要加引号或任何多余内容。"
        "保留人名、数字、专有名词；若原文是语气词或短促回应，译成对应的中文口语表达。"
    ),
}


class Translator(Protocol):
    def translate(self, text: str, source_lang: str) -> str: ...


def _clean_output(text: str) -> str:
    """去掉模型偶尔带出的思考块、引号与首尾空白。"""
    out = text.strip()
    for marker in ("</think>", "<｜end▁of▁thinking｜>"):
        if marker in out:
            out = out.split(marker)[-1].strip()
    if out.startswith("```"):
        out = out.strip("`").strip()
    if len(out) >= 2 and out[0] == out[-1] and out[0] in "\"'“”「」『』":
        out = out[1:-1].strip()
    return out


class EchoTranslator:
    """调试用：原样返回，并加方向前缀。"""

    def translate(self, text: str, source_lang: str) -> str:
        prefix = "[JA] " if source_lang == ZH_TO_JA else "[ZH] "
        return prefix + text


class OllamaTranslator:
    """通过 Ollama /api/chat 调用本地模型翻译。"""

    def __init__(self, cfg: OllamaConfig):
        self.cfg = cfg
        self.base_url = cfg.host.rstrip("/")
        # 本地 Ollama 不走系统代理（否则代理会把 127.0.0.1 也接管掉）
        self._client = httpx.Client(timeout=cfg.timeout, trust_env=False)
        self._options = {
            "temperature": cfg.temperature,
            "num_predict": cfg.num_predict,
            "num_ctx": cfg.num_ctx,
        }
        # 相同句子（如口头禅/应答）直接复用上次译文，省掉一次模型调用
        self._cache: dict[tuple[str, str], str] = {}

    def check(self) -> None:
        """启动时检查 Ollama 与模型是否可用。"""
        try:
            resp = self._client.get(f"{self.base_url}/api/tags", timeout=5.0)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"无法连接 Ollama（{self.base_url}）：{exc}") from exc
        names = {m.get("name", "") for m in resp.json().get("models", [])}
        model = self.cfg.model
        if model not in names and f"{model}:latest" not in names:
            raise RuntimeError(
                f"Ollama 中没有模型 “{model}”。已安装: {sorted(names)}；"
                f"请先执行 ollama pull {model}（或 pwsh -File scripts\\pull_models.ps1）"
                f"，或在 config.toml 中修改 [general] profile / mt.ollama.model"
            )

    def translate(self, text: str, source_lang: str) -> str:
        text = text.strip()
        if not text:
            return ""
        cache_key = (source_lang, text)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return cached
        payload = {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT[source_lang]},
                {"role": "user", "content": text},
            ],
            "stream": False,
            "think": bool(self.cfg.think),
            "keep_alive": self.cfg.keep_alive,
            "options": self._options,
        }
        started = time.perf_counter()
        try:
            resp = self._client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
        except httpx.HTTPStatusError as exc:
            body = exc.response.text[:200]
            raise RuntimeError(f"Ollama 返回错误 {exc.response.status_code}: {body}") from exc
        except httpx.HTTPError as exc:
            raise RuntimeError(f"Ollama 请求失败: {exc}") from exc
        content = ((resp.json().get("message") or {}).get("content") or "").strip()
        elapsed = time.perf_counter() - started
        if elapsed > 1.5:
            logger.warning(
                "Ollama 翻译较慢（%.2fs，模型 %s）：可能是同时常驻了多个 Ollama 模型或显存不足，"
                "可用 `ollama ps` 查看、`ollama stop <模型>` 释放",
                elapsed,
                self.cfg.model,
            )
        else:
            logger.debug("Ollama 翻译 %.2fs: %s -> %s", elapsed, text, content)
        result = _clean_output(content)
        if result:
            if len(self._cache) >= 256:
                self._cache.pop(next(iter(self._cache)))
            self._cache[cache_key] = result
        return result

    def close(self) -> None:
        self._client.close()


class OpenAITranslator:
    """OpenAI 兼容 /chat/completions（可选在线引擎）。"""

    def __init__(self, cfg: OpenAIConfig):
        self.cfg = cfg
        self.base_url = cfg.base_url.rstrip("/")
        self._client = httpx.Client(timeout=cfg.timeout)

    def check(self) -> None:
        if not self.cfg.api_key:
            raise RuntimeError("mt.engine=openai 需要提供 mt.openai.api_key")

    def translate(self, text: str, source_lang: str) -> str:
        text = text.strip()
        if not text:
            return ""
        payload = {
            "model": self.cfg.model,
            "messages": [
                {"role": "system", "content": _SYSTEM_PROMPT[source_lang]},
                {"role": "user", "content": text},
            ],
            "temperature": self.cfg.temperature,
            "stream": False,
        }
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"}
        try:
            resp = self._client.post(f"{self.base_url}/chat/completions", json=payload, headers=headers)
            resp.raise_for_status()
        except httpx.HTTPError as exc:
            raise RuntimeError(f"OpenAI 兼容接口请求失败: {exc}") from exc
        choices = resp.json().get("choices") or []
        content = ""
        if choices:
            content = ((choices[0].get("message") or {}).get("content") or "").strip()
        return _clean_output(content)

    def close(self) -> None:
        self._client.close()


def build_translator(cfg: MTConfig) -> Translator:
    engine = cfg.engine.lower()
    if engine == "ollama":
        return OllamaTranslator(cfg.ollama)
    if engine == "openai":
        return OpenAITranslator(cfg.openai)
    if engine == "echo":
        return EchoTranslator()
    raise ValueError(f"未知翻译引擎: {cfg.engine}（可选 ollama / openai / echo）")


def ollama_models(cfg: OllamaConfig) -> list[tuple[str, int]] | None:
    """查询 Ollama 已安装的模型 [(模型名, 字节大小), ...]（按大小升序）；连不上时返回 None。"""
    base_url = cfg.host.rstrip("/")
    try:
        with httpx.Client(timeout=3.0, trust_env=False) as client:
            resp = client.get(f"{base_url}/api/tags")
            resp.raise_for_status()
            models = resp.json().get("models", [])
    except (httpx.HTTPError, ValueError):
        return None
    result: list[tuple[str, int]] = []
    for m in models:
        if not isinstance(m, dict):
            continue
        name = str(m.get("name") or "").strip()
        if not name:
            continue
        try:
            size = int(m.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        result.append((name, size))
    result.sort(key=lambda item: (item[1], item[0]))
    return result


def installed_ollama_models(cfg: OllamaConfig) -> set[str] | None:
    """查询 Ollama 已安装的模型名；连不上 Ollama 时返回 None。"""
    models = ollama_models(cfg)
    return None if models is None else {name for name, _size in models}


def ollama_model_ready(cfg: OllamaConfig) -> bool | None:
    """Ollama 里是否已有 cfg.model；None 表示连不上 Ollama。"""
    names = installed_ollama_models(cfg)
    if names is None:
        return None
    return cfg.model in names or f"{cfg.model}:latest" in names


def pull_ollama_model(
    cfg: OllamaConfig, on_progress: Callable[[str], None] | None = None
) -> None:
    """调用 Ollama /api/pull 下载模型（流式），进度按每 10% 或阶段变化回调一次。"""

    def report(text: str) -> None:
        if on_progress is not None:
            on_progress(text)

    base_url = cfg.host.rstrip("/")
    last_bucket = -1
    last_status = ""
    timeout = httpx.Timeout(connect=10.0, read=None, write=None, pool=10.0)
    try:
        with httpx.Client(timeout=timeout, trust_env=False) as client:
            with client.stream(
                "POST", f"{base_url}/api/pull", json={"model": cfg.model, "stream": True}
            ) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line:
                        continue
                    try:
                        data = json.loads(line)
                    except ValueError:
                        continue
                    if data.get("error"):
                        raise RuntimeError(f"Ollama 下载模型失败: {data['error']}")
                    status = str(data.get("status") or "")
                    total = int(data.get("total") or 0)
                    completed = int(data.get("completed") or 0)
                    if total > 0:
                        bucket = min(100, completed * 100 // total) // 10
                        if bucket != last_bucket:
                            last_bucket = bucket
                            report(f"下载 {cfg.model}: {min(100, completed * 100 // total)}%")
                    elif status and status != last_status:
                        last_status = status
                        report(f"下载 {cfg.model}: {status}")
    except httpx.HTTPError as exc:
        raise RuntimeError(f"下载 Ollama 模型 {cfg.model} 失败: {exc}") from exc
    report(f"模型 {cfg.model} 下载完成")
