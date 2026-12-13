"""The worker tools: schemas, and thin handlers over the runtime. A handler never raises."""
import json
import os

try:
    from . import runtime as runtime_mod
except ImportError:
    import runtime as runtime_mod

TOOLSET = "open_factory"

_TEXT = {"type": "string"}

SCHEMAS: dict[str, dict] = {
    "factory_status": {
        "name": "factory_status",
        "description": "Show the Open Factory stage this task is doing, what it asks for, and which stages may "
                       "come next. Call it first, and again whenever you are unsure what to do.",
        "parameters": {"type": "object", "properties": {}},
    },
    "factory_advance": {
        "name": "factory_advance",
        "description": "Record that this stage's work is done and move the run on. Call it when the stage is "
                       "finished, before completing the task; its answer says what to do next.",
        "parameters": {
            "type": "object",
            "properties": {
                "outputs": {**_TEXT, "description": "What the stage produced, as text."},
                "to": {**_TEXT, "description": "The next stage, when factory_status says you choose it."},
                "reason": {**_TEXT, "description": "Why you chose `to`."},
                "gates": {
                    "type": "object",
                    "description": "For each conditional gate factory_advance asks about: whether its condition "
                                   "holds, and why.",
                    "additionalProperties": {
                        "type": "object",
                        "properties": {"holds": {"type": "boolean"}, "reason": _TEXT},
                        "required": ["holds", "reason"],
                    },
                },
            },
        },
    },
    "factory_gate": {
        "name": "factory_gate",
        "description": "Ask a person to decide something the current stage declares a gate for. Call it when "
                       "the stage needs that decision; then stop and wait for the answer.",
        "parameters": {
            "type": "object",
            "properties": {
                "gate": {**_TEXT, "description": "The gate's name, as factory_status lists it."},
                "question": {**_TEXT, "description": "The question for the person; the gate's own prompt if "
                                                     "left out."},
            },
            "required": ["gate"],
        },
    },
    "factory_spawn": {
        "name": "factory_spawn",
        "description": "Start another worker on a task of its own, in a factory that has no blueprint. Its "
                       "result reaches you when you wait for it with kanban_block.",
        "parameters": {
            "type": "object",
            "properties": {
                "worker": {**_TEXT, "description": "The worker to start, as factory_status lists it under "
                                                   "`can_spawn`."},
                "prompt": {**_TEXT, "description": "What the worker should do."},
            },
            "required": ["worker", "prompt"],
        },
    },
}


def _text(value):
    """A tool argument the runtime treats as text: structured values a model sends are kept as JSON."""
    if value is None or isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def _call(name: str, args: dict, rt) -> dict:
    task, profile = os.environ.get("HERMES_KANBAN_TASK"), os.environ.get("HERMES_PROFILE")
    if name == "factory_status":
        return rt.status(task, profile)
    if name == "factory_advance":
        return rt.advance(task, profile, outputs=_text(args.get("outputs")), to=_text(args.get("to")),
                          reason=_text(args.get("reason")), gates=args.get("gates"))
    if name == "factory_gate":
        return rt.open_gate(task, profile, _text(args.get("gate")), _text(args.get("question")))
    if name == "factory_spawn":
        return rt.spawn(task, profile, _text(args.get("worker")), _text(args.get("prompt")))
    raise KeyError(f"unknown factory tool {name}")


def handle(name: str, args: dict | None, runtime=None) -> str:
    """Run one factory tool for the task and profile in the environment (finding 9). Returns JSON text."""
    try:
        args = args if isinstance(args, dict) else {}
        rt = runtime if runtime is not None else runtime_mod.default_runtime()
        return json.dumps(_call(name, args, rt), ensure_ascii=False)
    except Exception as exc:
        runtime_mod.log_exception(f"tool {name} task {os.environ.get('HERMES_KANBAN_TASK')}")
        return json.dumps({"result": "rejected", "error": "internal",
                           "message": f"The factory tool failed ({type(exc).__name__}: {exc}); stop and report "
                                      "this."})


def _handler(name: str):
    def handler(args=None, **_kwargs):
        return handle(name, args)
    return handler


def register(ctx) -> None:
    for name, schema in SCHEMAS.items():
        ctx.register_tool(name=name, toolset=TOOLSET, schema=schema, handler=_handler(name),
                          description=schema["description"])
