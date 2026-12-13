"""A factory's schedule automations as Hermes cron jobs: what to create, the sync with Hermes, and what a
firing starts."""
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

try:
    from .findings import Finding, error, info, warning
    from .loader import FactoryTree
    from .resolve import slug
except ImportError:
    from findings import Finding, error, info, warning
    from loader import FactoryTree
    from resolve import slug

_DESCRIPTORS = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}
_EVERY_RE = re.compile(r"^@every (\d+)([mhd])$")


@dataclass(frozen=True)
class Job:
    name: str         # Hermes job name
    automation: str   # automation folder name, verbatim
    schedule: str     # what `hermes cron create` is given
    script: str       # file name inside the scripts folder


@dataclass(frozen=True)
class Launch:
    request: str                    # the automation's body, stripped
    worker: str | None              # a non-foreman target; None for the factory's normal start
    entry_stage: str | None         # a stage target
    model: str | None               # a per-run model that differs from the target worker's applied model
    model_worker: str | None        # the worker `model` applies to; None when model is None
    extra_repos: tuple[str, ...]    # "owner/name" keys to check out besides compiled.checkout


def launch(compiled, name: str, settings: dict) -> Launch:
    """What firing automation `name` of the applied factory starts.

    Raises KeyError(name) when the factory has no such automation, ValueError when its body is empty."""
    try:
        from . import support
    except ImportError:
        import support
    e, data, body = compiled.resolved.automations[name]
    request = (body or "").strip()
    if not request:
        raise ValueError(f"Automation '{name}' has no body, so there is no request to start a run with.")
    if "stage" in data:
        return Launch(request, None, data["stage"], None, None, ())
    foreman = next((n for n, w in compiled.resolved.workers.items() if w.role == "foreman"), None)
    if foreman is None:
        raise RuntimeError(f"factory '{compiled.name}' has no foreman")
    target = data.get("worker") if isinstance(data.get("worker"), str) else foreman
    model = None
    if "model" in data or "harness" in data:
        wanted = support.model_for(support.model_id(e), settings)
        model = wanted if wanted != compiled.models.get(target) else None
    extra: list[str] = []
    for r in e.required_repos if e is not None else []:
        key = f"{r.get('owner')}/{r.get('name')}"
        if key in compiled.repos and key not in compiled.checkout and key not in extra:
            extra.append(key)
    return Launch(request, target if target != foreman else None, None, model,
                  target if model is not None else None, tuple(extra))


def hermes_schedule(cron: str) -> str | None:
    """The schedule text `hermes cron create` accepts for `cron`, or None when Hermes cannot express it."""
    if not isinstance(cron, str):
        return None
    text = cron.strip()
    if text in _DESCRIPTORS:
        return _DESCRIPTORS[text]
    every = _EVERY_RE.match(text)
    if every:
        return f"every {int(every.group(1))}{every.group(2)}" if int(every.group(1)) > 0 else None
    fields = text.split()
    if len(fields) == 5 and not text.startswith("@"):
        return " ".join(fields)
    return None


def plan(tree: FactoryTree, factory_slug: str) -> tuple[list[Job], list[Finding]]:
    """The jobs the factory asks for, and findings about the schedules that get none."""
    jobs: dict[str, Job] = {}
    script_owner: dict[str, str] = {}   # automation slug -> the automation whose jobs use that script
    findings: list[Finding] = []
    for name in sorted(tree.automations):
        doc = tree.automations[name]
        triggers = doc.data.get("triggers")
        schedules = [t.get("schedule") for t in triggers if isinstance(t, dict) and t.get("provider") == "schedule"] \
            if isinstance(triggers, list) else []
        if not schedules:
            continue
        if doc.data.get("enabled") is False:
            findings.append(info("I_AUTOMATION_DISABLED", doc.path,
                                 f"Automation '{name}' is disabled (enabled: false): no job is scheduled."))
            continue
        if not doc.body.strip():
            findings.append(warning("W_NOT_ENFORCED", doc.path,
                                    f"Automation '{name}' has no body, so there is no request to start a run with: "
                                    "no job is scheduled."))
            continue
        for schedule in schedules:
            schedule = schedule if isinstance(schedule, dict) else {}
            cron = schedule.get("cron")
            if cron is None:
                findings.append(warning("W_NOT_ENFORCED", doc.path,
                                        f"Automation '{name}' has a schedule trigger with no cron schedule: "
                                        "no job is scheduled for it."))
                continue
            translated = hermes_schedule(cron)
            if translated is None:
                findings.append(warning("W_NOT_ENFORCED", doc.path,
                                        f"Automation '{name}' schedule '{cron}' cannot be expressed as a Hermes "
                                        "cron job: no job is scheduled for it."))
                continue
            auto_slug = slug(name)
            if not auto_slug:
                findings.append(error("E_SCHEDULE_JOB_NAME", doc.path,
                                      f"Automation '{name}' has no letters or digits in its name, so no job name "
                                      f"of-{factory_slug}.<name> can be made for it."))
                continue
            script = f"of-{factory_slug}.{auto_slug}.sh"
            if script_owner.setdefault(auto_slug, name) != name:
                findings.append(error("E_SCHEDULE_JOB_NAME", doc.path,
                                      f"Automation '{name}' would share the job script {script} with automation "
                                      f"'{script_owner[auto_slug]}', whose name makes the same job name prefix: "
                                      "rename one of them."))
                continue
            job_name = f"of-{factory_slug}.{auto_slug}"
            sched_slug = slug(schedule.get("name")) if schedule.get("name") else ""
            if sched_slug:
                job_name += f".{sched_slug}"
            if job_name in jobs:
                findings.append(error("E_SCHEDULE_JOB_NAME", doc.path,
                                      f"Automation '{name}' lists the same schedule more than once (both give the "
                                      f"job name {job_name}): give the schedules different names."))
                continue
            jobs[job_name] = Job(job_name, name, translated, script)
    return [jobs[k] for k in sorted(jobs)], findings


def script_text(factory_slug: str, automation: str) -> str:
    return ("#!/bin/sh\n"
            f"# Written by `hermes factory apply` for factory {factory_slug}. Changes are lost on the next apply.\n"
            f"exec hermes factory run {shlex.quote(factory_slug)} {shlex.quote('--automation=' + automation)}\n")


def clear(factory_slug: str, *, board, scripts_dir: Path) -> None:
    """Remove every Hermes job and job script that belongs to the factory."""
    prefix = f"of-{factory_slug}."
    for job_id, name in board.cron_jobs():
        if name.startswith(prefix):
            board.cron_remove(job_id)
    scripts_dir = Path(scripts_dir)
    if scripts_dir.is_dir():
        for path in scripts_dir.glob(f"{glob_escape(prefix)}*.sh"):
            if path.is_file() or path.is_symlink():
                path.unlink()


def glob_escape(text: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", text)


def sync(jobs: list[Job], *, factory_slug: str, board, scripts_dir: Path, created: list[Job] | None = None) -> None:
    """Make Hermes hold exactly `jobs` for the factory (replacing whatever it held).

    Each job Hermes creates is appended to `created` as soon as it exists, so after a failure the caller still
    knows which ones did."""
    clear(factory_slug, board=board, scripts_dir=scripts_dir)
    scripts_dir = Path(scripts_dir)
    scripts_dir.mkdir(parents=True, exist_ok=True)
    for job in jobs:
        path = scripts_dir / job.script
        if not path.exists():
            path.write_text(script_text(factory_slug, job.automation), encoding="utf-8")
            path.chmod(0o755)
    for job in jobs:
        board.cron_create(job.name, job.schedule, job.script)
        if created is not None:
            created.append(job)
