"""Chargement de la configuration YAML (avec valeurs par défaut)."""
from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = ROOT / "config" / "config.yaml"


def _deep_merge(base: dict, override: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in (override or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _deep_merge(out[k], v)
        else:
            out[k] = v
    return out


def load_config(path: str | os.PathLike | None = None) -> dict[str, Any]:
    """Charge config.yaml puis, s'il existe, config.local.yaml (surcharges perso)."""
    path = Path(path or os.environ.get("SCANNER_CONFIG", DEFAULT_CONFIG_PATH))
    with open(path, encoding="utf-8") as f:
        cfg = yaml.safe_load(f) or {}
    local = path.with_name("config.local.yaml")
    if local.exists():
        with open(local, encoding="utf-8") as f:
            cfg = _deep_merge(cfg, yaml.safe_load(f) or {})
    cfg["_path"] = str(path)
    return cfg


def resolve_path(p: str) -> Path:
    """Chemins relatifs à la racine du projet."""
    pp = Path(p)
    return pp if pp.is_absolute() else ROOT / pp


def save_local_overrides(overrides: dict, path: str | os.PathLike | None = None) -> Path:
    path = Path(path or DEFAULT_CONFIG_PATH).with_name("config.local.yaml")
    with open(path, "w", encoding="utf-8") as f:
        yaml.safe_dump(overrides, f, allow_unicode=True, sort_keys=False)
    return path
