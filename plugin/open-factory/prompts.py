"""Every piece of text a worker reads: task titles and bodies."""
try:
    from .blueprint import Edge, Stage
except ImportError:
    from blueprint import Edge, Stage

MAX_OUTPUT_CHARS = 20_000
TRUNCATED = "… [truncated]"


def _cut(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + TRUNCATED


def task_title(run_id: str, kind: str, stage: str, request: str = "") -> str:
    """`stage` is the stage worked on or left; for kind "single" the request supplies the title."""
    if kind == "work":
        return f"{run_id} · {stage}"
    if kind == "route":
        return f"{run_id} · " + ("choose the first stage" if stage == "start" else f"choose next after {stage}")
    return f"{run_id} · {' '.join(request.split())[:60]}"


def _outputs_lines(outputs) -> list[str]:
    if isinstance(outputs, dict):
        return [f"- {name}: {_cut(str(value))}" for name, value in outputs.items()]
    if outputs:
        return [_cut(str(outputs))]
    return []


def _history(history: list[dict]) -> list[str]:
    out = ["## What has happened so far", ""]
    if not history:
        return out + ["Nothing yet: this is the first task of the run."]
    for item in history:
        out.append(f"### {item['stage']} (worker: {item['worker']})")
        lines = _outputs_lines(item.get("outputs"))
        out += lines or ["(no outputs recorded)"]
        for gate in item.get("gates") or []:
            out.append(f"Gate {gate['name']}: {gate['answer']}")
        out.append("")
    return out


def task_body(*, run, factory_name: str, kind: str, stage: Stage | None, options: list[Edge],
              history: list[dict], note: str | None) -> str:
    out = [f"This task is part of Open Factory run `{run['id']}` of factory `{factory_name}`. "
           "The first thing to do is call the tool `factory_status`.", "",
           "## Request", "", run["request"], ""]
    if note:
        out += ["## Note", "", note, ""]
    if kind == "work" and stage is not None:
        out += [f"## Stage: {stage.name}", ""]
        if stage.inputs:
            out += ["### Inputs", "", stage.inputs, ""]
        if stage.prompt:
            out += [stage.prompt, ""]
        if stage.outputs:
            out += ["### Expected outputs", "", stage.outputs, ""]
    elif kind == "route":
        out += ["## Choose the next stage", ""]
        out += [f"- `{e.to}`: {e.when}" if e.when else f"- `{e.to}`" for e in options]
        out.append("")
    if kind != "single":
        out += _history(history)
    return "\n".join(out).rstrip() + "\n"
