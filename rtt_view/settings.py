"""The last successful connection, stored per Windows user."""

import json
import os
import tempfile
from dataclasses import asdict
from pathlib import Path

from .core import Connection


def settings_path() -> Path:
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    return base / "RTTView" / "settings.json"


def load_settings(path: Path) -> Connection | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        config = Connection(**data)
        if (
            type(config.serial) is int and 0 < config.serial <= 0xFFFFFFFF
            and isinstance(config.chip, str) and config.chip
            and config.interface in ("SWD", "JTAG")
            and type(config.speed) is int and 5 <= config.speed <= 50000
            and (
                config.address is None
                or type(config.address) is int and 0 < config.address <= 0xFFFFFFFF
            )
            and isinstance(config.dll, str)
        ):
            return config
    except (OSError, ValueError, TypeError):
        pass
    return None


def save_settings(path: Path, config: Connection) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=path.parent, prefix="settings-", delete=False,
        ) as stream:
            temporary = Path(stream.name)
            json.dump(asdict(config), stream, ensure_ascii=False, indent=2)
            stream.write("\n")
        temporary.replace(path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
