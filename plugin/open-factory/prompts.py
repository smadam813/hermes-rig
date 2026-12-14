"""Every piece of text a worker reads: task titles and bodies, tool answers, the system-prompt section."""
try:
    from .blueprint import Edge, Stage
except ImportError:
    from blueprint import Edge, Stage

MAX_OUTPUT_CHARS = 20_000
TRUNCATED = "… [truncated]"


def _cut(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + TRUNCATED


def task_title(run_id: str, kind: str, stage: str, request: str = "", worker: str = "", prompt: str = "") -> str:
    """`stage` is the stage worked on or left; "single" takes its title from the request, "spawn" from the prompt."""
    if kind == "spawn":
        return f"{run_id} · {worker}: {' '.join((prompt or '').split())[:50]}"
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


GITHUB_NOTE = ("This run works in a clone of a GitHub repository. Commit your work on the current branch. "
               "Do not push and do not open a pull request: the factory pushes the branch and opens the pull request "
               "when the run finishes.")


def task_body(*, run, factory_name: str, kind: str, stage: Stage | None, options: list[Edge],
              history: list[dict], note: str | None, github: bool = False) -> str:
    """`github`: the run works in at least one GitHub clone, so the worker is told not to push."""
    out = [f"This task is part of Open Factory run `{run['id']}` of factory `{factory_name}`. "
           "The first thing to do is call the tool `factory_status`.", "",
           "## Request", "", run["request"], ""]
    if github:
        out += ["## Repository", "", GITHUB_NOTE, ""]
    if note and kind == "spawn":
        out += ["## Your task", "", note, ""]
    elif note:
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
    if kind not in ("single", "spawn"):
        out += _history(history)
    return "\n".join(out).rstrip() + "\n"


# --- Text the factory tools return to a worker -----------------------------------------------

REQUEUE_NOTE = ("The previous attempt ended without calling factory_advance. "
                "Do the work, then call factory_advance before you complete the task.")
NOT_DRIVER_NOTE = "the scope's driving worker chooses the next stage"


def _targets(legal: list[str]) -> str:
    return ", ".join(f"`{t}`" for t in legal) or "none"


def rejection(code: str, **detail) -> dict:
    """A tool call that changed nothing: `code` and one sentence telling the worker what to do."""
    messages = {
        "not_in_run": "This task is not part of a factory run; ignore the factory tools and do the task as written.",
        "wrong_worker": "This task belongs to another worker; do not call the factory tools for it.",
        "run_not_active": f"The run is {detail.get('status')}; stop work on this task now.",
        "not_current": "This task is no longer the run's current work; stop work on it now.",
        "no_blueprint": "This factory has no blueprint, so there is no stage to advance; do the request, "
                        "then call kanban_complete with a summary.",
        "outputs_required": f"Stage `{detail.get('stage')}` declares outputs ({detail.get('expected')}); "
                            "call factory_advance again with outputs filled in.",
        "to_required": "You choose the next stage; call factory_advance again with `to` set to one of: "
                       f"{_targets(detail.get('legal', []))}.",
        "illegal_to": f"`{detail.get('to')}` is not a legal next stage; call factory_advance again with `to` "
                      f"set to one of: {_targets(detail.get('legal', []))}.",
        "gate_decision_required": f"Gate `{detail.get('gate')}` applies only when: {detail.get('when')}. Call "
                                  "factory_advance again with `gates` set to "
                                  f"{{\"{detail.get('gate')}\": {{\"holds\": true or false, \"reason\": \"why\"}}}}.",
        "gate_open": f"Gate `{detail.get('gate')}` is waiting for a person's answer; stop work on this task now "
                     "and call no more tools.",
        "no_stage": "This task is not working on a stage, so it has no gate to open; carry on with what "
                    "factory_status says.",
        "has_blueprint": "This factory has a blueprint, which decides who works when; factory_spawn is not "
                         "available. Carry on with what factory_status says.",
        "unknown_worker": f"`{detail.get('worker')}` is not a worker of this factory; you may spawn: "
                          f"{_targets(detail.get('allowed', []))}.",
        "not_spawnable": f"You may not spawn `{detail.get('worker')}`; you may spawn: "
                         f"{_targets(detail.get('allowed', []))}.",
        "prompt_required": "Call factory_spawn again with `prompt` saying what the worker should do.",
        "unknown_gate": f"`{detail.get('gate')}` is not a gate on this stage; the stage's gates are: "
                        f"{_targets(detail.get('declared', []))}.",
    }
    return {"result": "rejected", "error": code, "message": messages[code]}


def work_instructions(*, you_choose_next: bool, outputs_expected: bool, answered: list[str] | None = None) -> str:
    if answered:
        names = ", ".join(f"`{n}`" for n in answered)
        again = ("call factory_advance again (your earlier attempt is under `draft`; you may choose a different "
                 "`to`)" if you_choose_next else
                 "call factory_advance again (your earlier attempt is under `draft`)")
        return (f"A person has answered gate {names}; the answer is under `gates`. If the answer gives what the "
                f"gate's `outputs` asks for, {again}. If it does not, call factory_gate with that gate's name and "
                "a follow-up question.")
    what = "with `outputs` (what you produced, as text)" if outputs_expected else \
        "with `outputs` (a short account of what you did)"
    if you_choose_next:
        return (f"Do the work the stage prompt asks for. When it is done, call factory_advance {what}, `to` set "
                "to one of the stages under `next`, and `reason` saying why. Do not complete the task on the "
                "board until factory_advance tells you to.")
    return (f"Do the work the stage prompt asks for. When it is done, call factory_advance {what}; the scope's "
            "driving worker chooses the next stage, so leave `to` out. Do not complete the task on the board "
            "until factory_advance tells you to.")


def route_instructions() -> str:
    return ("Read what has happened so far and choose the next stage: call factory_advance with `to` set to one "
            "of the stages under `next` and `reason` saying why. Do no other work in this task.")


def single_instructions() -> str:
    return "Do what the request asks. When it is done, call kanban_complete with a summary of what you did."


def spawned_instructions(worker: str) -> str:
    return (f"Worker `{worker}` has been started on a new task. To wait for its result, call kanban_block with "
            "kind `dependency`; this task will be run again with the result in its context.")


def spawned_task_instructions() -> str:
    return ("Do only the task under `task`, not the whole request. When it is done, call kanban_complete with "
            "the result as the summary; the worker that started you reads it.")


def spawn_queued_instructions(worker: str) -> str:
    return (f"Worker `{worker}` is queued and its task will be created shortly. Do not spawn again. To wait for "
            "its result, call kanban_block with kind `dependency`.")


def complete_instructions(final: bool) -> str:
    if final:
        return run_complete_instructions()
    return ("Your part of this task is recorded. Call kanban_complete now with a one-line summary of what you "
            "did, then stop.")


def handoff_instructions(next_worker: str) -> str:
    return (f"Recorded. The next step belongs to worker `{next_worker}`. Call kanban_complete now with a "
            "one-line summary of what you did, then stop.")


def run_complete_instructions() -> str:
    return ("Recorded: the run has reached its end. Call kanban_complete now with the final outputs as the "
            "summary, then stop.")


def gate_opened_instructions(gate: str) -> str:
    return (f"Gate `{gate}` is open and this task is now waiting for a person to answer it. Stop now: call no "
            "more tools and do not complete the task. When the answer arrives the task runs again and "
            "factory_status will show it.")


# --- The system-prompt section every worker sees while its task belongs to a run ----------------

SECTION = """\
You are working inside an Open Factory run. The factory's blueprint decides what happens, and
these tools are how you take part:

- factory_status: call this first, and again whenever you are unsure. It tells you which stage
  you are doing, what the stage asks for, and which stages may come next.
- factory_advance: call this when the stage's work is done. Give the stage's outputs in
  `outputs`. If factory_status says you choose the next stage, give it in `to` and say why in
  `reason`.
- factory_gate: call this when a person must decide something the stage declares a gate for.

Rules:
1. Do only the stage factory_status describes. Do not do later stages early.
2. Never complete this task before factory_advance has told you to. If it answers "continue",
   keep working on the stage it describes. If it tells you to complete the task, do that at
   once and stop.
3. If a tool tells you to stop, stop: call no more tools and end your turn.
4. If factory_advance rejects your call, read its message, fix the call and try again."""
