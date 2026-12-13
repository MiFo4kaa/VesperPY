import copy
from pathlib import Path
import re
import yaml

BASE_DIR = Path(__file__).resolve().parent.parent
MAIN_CONFIG_PATH = BASE_DIR / "config.yaml"

_cached_config: dict | None = None
_cached_mtime_ns: int | None = None


def resolve_path(raw_path: str | Path) -> Path:
    candidate = Path(raw_path)
    return candidate if candidate.is_absolute() else BASE_DIR / candidate


def load_main_config() -> dict:
    global _cached_config, _cached_mtime_ns
    if not MAIN_CONFIG_PATH.exists():
        raise FileNotFoundError(f"Файл {MAIN_CONFIG_PATH} не найден.")
    stat_mtime = MAIN_CONFIG_PATH.stat().st_mtime_ns
    if _cached_config is None or _cached_mtime_ns != stat_mtime:
        with open(MAIN_CONFIG_PATH, "r", encoding="utf-8") as stream:
            _cached_config = yaml.safe_load(stream) or {}
        _cached_mtime_ns = stat_mtime
    return copy.deepcopy(_cached_config)


def parse_id_set(values) -> set[int]:
    result: set[int] = set()
    for item in values or ():
        if isinstance(item, int):
            result.add(item)
        elif isinstance(item, str):
            cleaned = item.strip()
            if cleaned.isdigit():
                result.add(int(cleaned))
            else:
                match = re.match(r"^(\d+)", cleaned)
                if match:
                    result.add(int(match.group(1)))
    return result
