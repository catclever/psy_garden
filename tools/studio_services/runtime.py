"""Dynamic runtime binding to the active `botanist_studio` module.

Existing tests load `botanist_studio.py` via `import botanist_studio` or custom
`importlib` module aliases and monkeypatch attributes on that module object
(`TURNTABLE_LAB_DIR`, `PLANTS_DIR`, `VIDEO36_JOBS`, `subprocess.Popen`, ...).
Resolving attributes dynamically through `get_studio_module()` ensures every
monkeypatch takes effect immediately without copying constants at import time.
"""

from __future__ import annotations

import os
import subprocess
from contextlib import contextmanager
from contextvars import ContextVar
from types import ModuleType
from typing import Any

REAL_TOOLS_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REAL_PROJECT_ROOT = os.path.dirname(REAL_TOOLS_DIR)

_DEFAULT_PATHS = {
    "PROJECT_ROOT": REAL_PROJECT_ROOT,
    "CANDIDATES_DIR": os.path.join(REAL_PROJECT_ROOT, "tools", "candidates"),
    "TRASH_DIR": os.path.join(REAL_PROJECT_ROOT, "tools", "trash"),
    "PLANTS_DIR": os.path.join(REAL_PROJECT_ROOT, "src", "assets", "plants"),
    "MANIFEST_JSON_PATH": os.path.join(REAL_PROJECT_ROOT, "src", "assets", "plants", "manifest.json"),
    "VIDEO36_RUNS_DIR": os.path.join(REAL_PROJECT_ROOT, "tools", "candidates", "video36_runs"),
    "TURNTABLE_LAB_DIR": os.path.join(REAL_PROJECT_ROOT, "src", "assets", "turntable_lab"),
    "VIDEO36_INDEX_PATH": os.path.join(
        REAL_PROJECT_ROOT, "src", "assets", "turntable_lab", "video36_index.json"
    ),
    "CONFIRMED_CANDIDATES_FILE": os.path.join(REAL_PROJECT_ROOT, "tools", "confirmed_candidates.json"),
    "CONFIRMED_PLANTS_FILE": os.path.join(REAL_PROJECT_ROOT, "tools", "confirmed_plants.json"),
    "VIDEO36_QUEUE_FILE": os.path.join(REAL_PROJECT_ROOT, "tools", "video36_queue.json"),
}

_DEFAULT_STUDIO_MOD: ModuleType | None = None
_ACTIVE_STUDIO_MOD: ContextVar[ModuleType | None] = ContextVar("studio_active_module", default=None)


def bind_studio_module(mod: ModuleType) -> ModuleType:
    """Bind the default studio module reference."""
    global _DEFAULT_STUDIO_MOD
    _DEFAULT_STUDIO_MOD = mod
    return mod


def get_studio_module() -> ModuleType:
    """Return the active studio module (request-scoped if set, else default)."""
    mod = _ACTIVE_STUDIO_MOD.get()
    if mod is not None:
        return mod
    if _DEFAULT_STUDIO_MOD is not None:
        return _DEFAULT_STUDIO_MOD
    import botanist_studio  # type: ignore

    return botanist_studio


@contextmanager
def use_studio_module(mod: ModuleType | None):
    """Temporarily bind a specific studio module alias for the current execution context."""
    if mod is None:
        yield
        return
    token = _ACTIVE_STUDIO_MOD.set(mod)
    try:
        yield
    finally:
        _ACTIVE_STUDIO_MOD.reset(token)


def cfg(name: str, default: Any = None) -> Any:
    """Read a live attribute from the active studio module."""
    return getattr(get_studio_module(), name, default)


def get_path(name: str) -> str:
    """Resolve a configured studio path, cascading cleanly if a parent directory was patched."""
    mod = get_studio_module()
    raw = getattr(mod, name, None)
    default_raw = _DEFAULT_PATHS.get(name)
    if raw is not None and raw != default_raw:
        return str(raw)

    if name == "PROJECT_ROOT":
        return str(raw or REAL_PROJECT_ROOT)

    proj = str(getattr(mod, "PROJECT_ROOT", REAL_PROJECT_ROOT) or REAL_PROJECT_ROOT)
    proj_patched = proj != REAL_PROJECT_ROOT

    if name == "CANDIDATES_DIR":
        return os.path.join(proj, "tools", "candidates") if proj_patched else str(raw or default_raw)
    if name == "TRASH_DIR":
        return os.path.join(proj, "tools", "trash") if proj_patched else str(raw or default_raw)
    if name == "PLANTS_DIR":
        return os.path.join(proj, "src", "assets", "plants") if proj_patched else str(raw or default_raw)
    if name == "TURNTABLE_LAB_DIR":
        return os.path.join(proj, "src", "assets", "turntable_lab") if proj_patched else str(raw or default_raw)
    if name == "CONFIRMED_CANDIDATES_FILE":
        return os.path.join(proj, "tools", "confirmed_candidates.json") if proj_patched else str(raw or default_raw)
    if name == "CONFIRMED_PLANTS_FILE":
        return os.path.join(proj, "tools", "confirmed_plants.json") if proj_patched else str(raw or default_raw)
    if name == "VIDEO36_QUEUE_FILE":
        return os.path.join(proj, "tools", "video36_queue.json") if proj_patched else str(raw or default_raw)

    if name == "MANIFEST_JSON_PATH":
        plants_dir = get_path("PLANTS_DIR")
        if plants_dir != _DEFAULT_PATHS["PLANTS_DIR"]:
            return os.path.join(plants_dir, "manifest.json")
        return str(raw or default_raw)

    if name == "VIDEO36_RUNS_DIR":
        cand_dir = get_path("CANDIDATES_DIR")
        if cand_dir != _DEFAULT_PATHS["CANDIDATES_DIR"]:
            return os.path.join(cand_dir, "video36_runs")
        return str(raw or default_raw)

    if name == "VIDEO36_INDEX_PATH":
        lab_dir = get_path("TURNTABLE_LAB_DIR")
        if lab_dir != _DEFAULT_PATHS["TURNTABLE_LAB_DIR"]:
            return os.path.join(lab_dir, "video36_index.json")
        return str(raw or default_raw)

    return str(raw or default_raw or "")


def get_subprocess():
    """Return the active `subprocess` module (preserving monkeypatches on `studio.subprocess`)."""
    return getattr(get_studio_module(), "subprocess", subprocess)


def is_safe_path_segment(value: Any) -> bool:
    """Validate that a plant_name, plant_id, job_id, or filename is a single safe path segment."""
    return (
        isinstance(value, str)
        and len(value) > 0
        and value not in (".", "..")
        and ".." not in value
        and "/" not in value
        and "\\" not in value
    )


def safe_read_json(path: str) -> dict[str, Any] | None:
    """Read a JSON object safely, returning None on missing/invalid content."""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json_load(f)
            return data if isinstance(data, dict) else None
    except Exception:
        return None


def json_load(fp):
    import json

    return json.load(fp)
