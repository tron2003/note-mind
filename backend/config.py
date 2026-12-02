"""Configuration storage for NoteMind.

Config lives outside the vault (in the OS app-data dir) so a vault stays a
plain folder of markdown files with nothing of ours inside it.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from . import secrets_store

APP_NAME = "NoteMind"

_lock = threading.RLock()


def app_dir() -> Path:
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))
    d = base / APP_NAME
    d.mkdir(parents=True, exist_ok=True)
    return d


def config_path() -> Path:
    return app_dir() / "config.json"


def index_path(vault: str) -> Path:
    """One index db per vault, keyed by a stable hash of its path."""
    import hashlib

    key = hashlib.sha256(str(Path(vault).resolve()).encode("utf-8")).hexdigest()[:16]
    d = app_dir() / "indexes"
    d.mkdir(parents=True, exist_ok=True)
    return d / f"{key}.db"


@dataclass
class ProviderConfig:
    """An OpenAI-compatible endpoint.

    OpenRouter, vLLM (local or hosted), OpenAI, LM Studio and Ollama's /v1
    shim all speak this protocol, so one config shape covers every option.
    Set ``kind`` to "local" to use in-process fastembed instead (embeddings
    only) -- useful for the first index of a large vault, where thousands of
    HTTP round-trips are the bottleneck.
    """

    kind: str = "openai"  # "openai" | "local"
    base_url: str = "http://localhost:8000/v1"
    api_key: str = ""
    model: str = ""
    # Only meaningful for embeddings.
    dim: int = 0  # 0 = detect on first call
    batch_size: int = 64
    # Extra headers (OpenRouter likes HTTP-Referer / X-Title).
    headers: dict[str, str] = field(default_factory=dict)
    timeout: float = 120.0
    max_retries: int = 4

    def signature(self) -> str:
        return f"{self.kind}:{self.base_url}:{self.model}:{self.dim}"


@dataclass
class RagConfig:
    top_k: int = 8  # chunks handed to the model
    candidates: int = 30  # per-retriever candidate pool before fusion
    query_expansion: bool = False
    temperature: float = 0.1
    max_tokens: int = 1200


@dataclass
class IndexConfig:
    max_chars: int = 1200  # ~300 tokens
    overlap: int = 200
    related_threshold: float = 0.60
    related_k: int = 8
    exclude_dirs: list = field(
        default_factory=lambda: [
            ".obsidian",
            ".trash",
            ".git",
            "node_modules",
            ".notemind",
        ]
    )


@dataclass
class Config:
    vault_path: str = ""
    llm: ProviderConfig = field(
        default_factory=lambda: ProviderConfig(
            kind="openai",
            base_url="https://openrouter.ai/api/v1",
            model="",
            headers={"HTTP-Referer": "https://localhost/notemind", "X-Title": "NoteMind"},
        )
    )
    embeddings: ProviderConfig = field(
        default_factory=lambda: ProviderConfig(
            kind="local",
            base_url="http://localhost:8000/v1",
            model="BAAI/bge-small-en-v1.5",
            batch_size=64,
        )
    )
    rag: RagConfig = field(default_factory=RagConfig)
    index: IndexConfig = field(default_factory=IndexConfig)

    # ---- serialisation -------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_dict(d: dict[str, Any]) -> Config:
        base = Config()
        if not isinstance(d, dict):
            return base
        base.vault_path = d.get("vault_path", "") or ""
        for name in ("llm", "embeddings", "rag", "index"):
            raw = d.get(name)
            if isinstance(raw, dict):
                cur = getattr(base, name)
                for k, v in raw.items():
                    if hasattr(cur, k):
                        setattr(cur, k, v)
        return base

    # ---- validation ----------------------------------------------------
    def validate(self) -> list:
        """Return a list of human-readable problems; empty means usable."""
        problems: list = []
        for name in ("llm", "embeddings"):
            provider: ProviderConfig = getattr(self, name)
            if provider.kind not in ("openai", "local"):
                problems.append(f"{name}.kind must be 'openai' or 'local'")
            if provider.kind == "openai":
                url = (provider.base_url or "").strip()
                if not url.startswith(("http://", "https://")):
                    problems.append(
                        f"{name}.base_url must start with http:// or https://"
                    )
                elif not url.rstrip("/").endswith("/v1"):
                    # Not fatal, but it is the single most common misconfiguration.
                    problems.append(f"{name}.base_url usually ends in /v1 (got {url!r})")
            if provider.batch_size < 1 or provider.batch_size > 512:
                problems.append(f"{name}.batch_size must be between 1 and 512")
            if provider.timeout <= 0:
                problems.append(f"{name}.timeout must be positive")
        if not 1 <= self.rag.top_k <= 50:
            problems.append("rag.top_k must be between 1 and 50")
        if self.rag.candidates < self.rag.top_k:
            problems.append("rag.candidates must be >= rag.top_k")
        if not 0.0 <= self.index.related_threshold <= 1.0:
            problems.append("index.related_threshold must be between 0 and 1")
        if self.index.max_chars < 200:
            problems.append("index.max_chars must be at least 200")
        if self.index.overlap >= self.index.max_chars:
            problems.append("index.overlap must be smaller than index.max_chars")
        return problems


_cached: Config | None = None

# Bump when the on-disk shape changes, and add a step to _migrate_raw.
CONFIG_VERSION = 2
SECRET_SECTIONS = ("llm", "embeddings")


def _secret_name(section: str) -> str:
    return f"{section}.api_key"


def _migrate_raw(raw: dict[str, Any]) -> tuple[dict[str, Any], bool]:
    """Bring an old config dict forward. Returns (raw, changed)."""
    changed = False
    version = int(raw.get("config_version") or 1)
    if version < 2:
        # v1 (app 0.1.x) stored API keys in plaintext. Move them into the
        # keychain; save() then rewrites the file without them.
        for section in SECRET_SECTIONS:
            sub = raw.get(section)
            if isinstance(sub, dict) and sub.get("api_key"):
                secrets_store.set_secret(_secret_name(section), str(sub["api_key"]))
                sub["api_key"] = ""
        version = 2
        changed = True
    raw["config_version"] = version
    return raw, changed


def load() -> Config:
    global _cached
    with _lock:
        if _cached is not None:
            return _cached
        p = config_path()
        if not p.exists():
            _cached = _with_secrets(Config())
            return _cached
        try:
            raw = json.loads(p.read_text("utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("top level is not an object")
            raw, migrated = _migrate_raw(raw)
            _cached = _with_secrets(Config.from_dict(raw))
            if migrated:
                save(_cached)
        except Exception as exc:
            # Never silently discard a user's settings: keep the broken file
            # so anything inside it can be recovered by hand.
            backup = p.with_suffix(".invalid.json")
            try:
                p.replace(backup)
            except OSError:
                backup = p
            print(
                f"[notemind] config at {p} was unreadable ({exc}); "
                f"moved to {backup} and started from defaults",
                file=sys.stderr,
            )
            _cached = _with_secrets(Config())
        return _cached


def _with_secrets(cfg: Config) -> Config:
    for section in SECRET_SECTIONS:
        getattr(cfg, section).api_key = secrets_store.get_secret(_secret_name(section))
    return cfg


def save(cfg: Config) -> Config:
    global _cached
    with _lock:
        data = cfg.to_dict()
        data["config_version"] = CONFIG_VERSION
        for section in SECRET_SECTIONS:
            key = data[section].pop("api_key", "") or ""
            if key != secrets_store.get_secret(_secret_name(section)):
                secrets_store.set_secret(_secret_name(section), key)
        _cached = cfg
        tmp = config_path().with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2), encoding="utf-8")
        tmp.replace(config_path())
        return cfg


def reset_cache() -> None:
    """Forget the in-memory copy so the next load() re-reads disk."""
    global _cached
    with _lock:
        _cached = None


def update(patch: dict[str, Any]) -> Config:
    """Shallow-merge a patch into the stored config."""
    cur = load().to_dict()
    for k, v in (patch or {}).items():
        if isinstance(v, dict) and isinstance(cur.get(k), dict):
            cur[k].update(v)
        else:
            cur[k] = v
    return save(Config.from_dict(cur))
