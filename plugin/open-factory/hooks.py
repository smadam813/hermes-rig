"""Board hooks, the reconcile trigger and the system-prompt section.

Hooks fire in whichever process commits the board change (finding 3, finding 9), including the plugin's
own `hermes kanban` subprocesses, so nothing here assumes which process it is in. Nothing here raises.
"""
import fcntl
import os
import threading
import time

try:
    from . import paths, prompts
    from . import runtime as runtime_mod
    from .store import one
except ImportError:
    import paths
    import prompts
    import runtime as runtime_mod
    from store import one

RECONCILE_EVERY = 60.0   # seconds, across all processes

_thread: threading.Thread | None = None   # the latest reconcile thread this process started


def on_completed(**kw) -> None:
    """kanban_task_completed: the task is done on the board."""
    try:
        task_id = kw.get("task_id")
        if not task_id or not paths.db_path().exists():
            return
        runtime_mod.default_runtime().task_completed(str(task_id), kw.get("summary"))
    except Exception:
        runtime_mod.log_exception(f"kanban_task_completed {kw.get('task_id')}")


def on_blocked(**kw) -> None:
    """kanban_task_blocked: the task is blocked on the board."""
    try:
        task_id = kw.get("task_id")
        if not task_id or not paths.db_path().exists():
            return
        runtime_mod.default_runtime().task_blocked(str(task_id), kw.get("reason"))
    except Exception:
        runtime_mod.log_exception(f"kanban_task_blocked {kw.get('task_id')}")


def _claim_reconcile() -> int | None:
    """Take the reconcile lock when no process holds it and no reconcile ran in the last RECONCILE_EVERY
    seconds. Returns the locked file descriptor (the caller closes it to release), else None."""
    lock = paths.home() / "reconcile.lock"
    existed = lock.exists()
    fd = os.open(lock, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        os.close(fd)
        return None
    try:
        if existed and time.time() - os.fstat(fd).st_mtime < RECONCILE_EVERY:
            os.close(fd)
            return None
        os.utime(fd)
    except BaseException:
        os.close(fd)
        raise
    return fd


def _reconcile(fd: int) -> None:
    try:
        runtime_mod.default_runtime().reconcile()
    except Exception:
        runtime_mod.log_exception("reconcile")
    finally:
        os.close(fd)


def on_tick(**kw) -> None:
    """on_kanban_dispatch_tick: start a reconcile in a daemon thread, at most once per RECONCILE_EVERY."""
    global _thread
    try:
        if not paths.db_path().exists():
            return
        fd = _claim_reconcile()
        if fd is None:
            return
        try:
            thread = threading.Thread(target=_reconcile, args=(fd,), name="open-factory-reconcile", daemon=True)
            thread.start()
        except BaseException:
            os.close(fd)
            raise
        _thread = thread
    except Exception:
        runtime_mod.log_exception("on_kanban_dispatch_tick")


def prompt_section(info=None, **_kw) -> str:
    """The worker instructions, only for a board task that belongs to a run."""
    try:
        task_id = os.environ.get("HERMES_KANBAN_TASK")
        if not task_id or not paths.db_path().exists():
            return ""
        with runtime_mod.default_runtime().store.read() as c:
            found = one(c, "SELECT 1 FROM assignments WHERE task_id=?", task_id)
        return prompts.SECTION if found is not None else ""
    except Exception:
        runtime_mod.log_exception("system prompt section")
        return ""


def register(ctx) -> None:
    ctx.register_hook("kanban_task_completed", on_completed)
    ctx.register_hook("kanban_task_blocked", on_blocked)
    ctx.register_hook("on_kanban_dispatch_tick", on_tick)
    ctx.register_system_prompt_section("open-factory.run", prompt_section)
