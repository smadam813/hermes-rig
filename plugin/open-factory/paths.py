"""Where things live: plugin home, Hermes root, run store, compiled factories, workspaces."""
import os
from pathlib import Path

DEFAULT_HOME = "/opt/data/open-factory"
DEFAULT_WORKSPACES = "/workspaces"


def home() -> Path:
    return Path(os.environ.get("OPEN_FACTORY_HOME") or DEFAULT_HOME)


def hermes_root() -> Path:
    env = os.environ.get("OPEN_FACTORY_HERMES_ROOT")
    return Path(env) if env else home().parent


def scripts_dir() -> Path:
    return hermes_root() / "scripts"


def db_path() -> Path:
    return home() / "runs.db"


def factories_dir() -> Path:
    return home() / "factories"


def workspaces_root(settings: dict) -> Path:
    value = settings.get("workspaces_root") if isinstance(settings, dict) else None
    return Path(value) if isinstance(value, str) and value else Path(DEFAULT_WORKSPACES)
