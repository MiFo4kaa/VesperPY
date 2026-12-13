import asyncio
from collections.abc import Callable
import copy
import os
from pathlib import Path
import tempfile
from typing import TypeVar
import yaml

T = TypeVar("T")

_yaml_cache: dict[Path, tuple[int, dict]] = {}
_file_locks: dict[Path, asyncio.Lock] = {}


def get_file_lock(file_path: Path) -> asyncio.Lock:
    resolved = file_path.resolve()
    lock = _file_locks.get(resolved)
    if lock is None:
        lock = asyncio.Lock()
        _file_locks[resolved] = lock
    return lock


def read_yaml_sync(file_path: Path) -> dict:
    resolved = file_path.resolve()
    if not resolved.exists():
        return {}
    try:
        mtime_ns = resolved.stat().st_mtime_ns
        cached = _yaml_cache.get(resolved)
        if cached is not None and cached[0] == mtime_ns:
            return copy.deepcopy(cached[1])
        with open(resolved, "r", encoding="utf-8") as stream:
            parsed = yaml.safe_load(stream) or {}
        if not isinstance(parsed, dict):
            parsed = {}
        _yaml_cache[resolved] = (mtime_ns, copy.deepcopy(parsed))
        return parsed
    except Exception:
        return {}


def write_yaml_atomic_sync(file_path: Path, data: dict) -> None:
    resolved = file_path.resolve()
    resolved.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=resolved.parent, prefix=f".{resolved.name}.", suffix=".tmp")
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            yaml.dump(data, stream, default_flow_style=False, allow_unicode=True)
        os.replace(tmp_path, resolved)
        mtime_ns = resolved.stat().st_mtime_ns
        _yaml_cache[resolved] = (mtime_ns, copy.deepcopy(data))
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise


async def read_yaml(file_path: Path) -> dict:
    async with get_file_lock(file_path):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, read_yaml_sync, file_path)


async def write_yaml(file_path: Path, data: dict) -> None:
    async with get_file_lock(file_path):
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(None, write_yaml_atomic_sync, file_path, copy.deepcopy(data))


async def update_yaml(file_path: Path, mutator: Callable[[dict], T]) -> T:
    async with get_file_lock(file_path):
        loop = asyncio.get_running_loop()
        data = await loop.run_in_executor(None, read_yaml_sync, file_path)
        result = mutator(data)
        await loop.run_in_executor(None, write_yaml_atomic_sync, file_path, copy.deepcopy(data))
        return result
