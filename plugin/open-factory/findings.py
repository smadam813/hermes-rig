"""The Finding type every check returns."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Finding:
    severity: str   # "error" | "warning" | "info"
    code: str       # e.g. "E_YAML"
    path: str       # file path relative to the factory root, "" when not file-specific
    message: str    # one sentence, plain words


def error(code: str, path: str, message: str) -> Finding:
    return Finding("error", code, path, message)


def warning(code: str, path: str, message: str) -> Finding:
    return Finding("warning", code, path, message)


def info(code: str, path: str, message: str) -> Finding:
    return Finding("info", code, path, message)
