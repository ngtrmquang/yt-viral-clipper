"""Settings loader: config/settings.yaml (+ optional config/local.yaml overrides) and .env secrets."""
from __future__ import annotations

import copy
import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"
DEFAULT_FILE = CONFIG_DIR / "settings.yaml"
LOCAL_FILE = CONFIG_DIR / "local.yaml"  # user overrides written by the UI (gitignored-friendly)

load_dotenv(ROOT / ".env")


def _deep_merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (extra or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


class Settings(dict):
    """dict with attribute-style section access: settings.clip['min_seconds']."""

    def __getattr__(self, item: str) -> Any:
        try:
            return self[item]
        except KeyError as e:
            raise AttributeError(item) from e

    def path(self, key: str) -> Path:
        p = Path(self["paths"][key])
        return p if p.is_absolute() else ROOT / p


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    data = yaml.safe_load(DEFAULT_FILE.read_text(encoding="utf-8")) or {}
    if LOCAL_FILE.exists():
        data = _deep_merge(data, yaml.safe_load(LOCAL_FILE.read_text(encoding="utf-8")) or {})
    return Settings(data)


def save_local(overrides: dict) -> None:
    """Persist UI choices (e.g. music folder) into config/local.yaml."""
    current = {}
    if LOCAL_FILE.exists():
        current = yaml.safe_load(LOCAL_FILE.read_text(encoding="utf-8")) or {}
    merged = _deep_merge(current, overrides)
    LOCAL_FILE.write_text(yaml.safe_dump(merged, allow_unicode=True, sort_keys=False), encoding="utf-8")
    get_settings.cache_clear()


def gemini_api_key() -> str | None:
    return (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") or "").strip() or None


def save_gemini_api_key(api_key: str) -> None:
    """Persist GEMINI_API_KEY into .env and apply immediately to current process."""
    key = api_key.strip()
    env_file = ROOT / ".env"
    lines = env_file.read_text(encoding="utf-8").splitlines() if env_file.exists() else []
    out: list[str] = []
    replaced = False
    for line in lines:
        if line.strip().startswith("GEMINI_API_KEY="):
            if key:
                out.append(f"GEMINI_API_KEY={key}")
            replaced = True
        else:
            out.append(line)
    if not replaced and key:
        out.append(f"GEMINI_API_KEY={key}")
    env_file.write_text("\n".join(out) + ("\n" if out else ""), encoding="utf-8")
    if key:
        os.environ["GEMINI_API_KEY"] = key
    else:
        os.environ.pop("GEMINI_API_KEY", None)


def cookies_path() -> Path | None:
    raw = (get_settings().paths.get("cookies_file") or "").strip()
    if not raw:
        return None
    p = Path(raw)
    if not p.is_absolute():
        p = ROOT / p
    try:
        return p if (p.is_file() and p.stat().st_size > 0) else None
    except OSError:
        return None


def cookies_status() -> dict:
    raw = (get_settings().paths.get("cookies_file") or "").strip()
    p = cookies_path()
    if not p:
        return {"path": raw, "valid": False, "count": 0}
    try:
        import http.cookiejar

        cj = http.cookiejar.MozillaCookieJar(str(p))
        cj.load(ignore_discard=True, ignore_expires=True)
        return {"path": str(p), "valid": True, "count": len(cj)}
    except Exception:  # noqa: BLE001
        return {"path": str(p), "valid": False, "count": 0}
