"""open-factory: a Hermes plugin that runs Open Factory Spec v0.1 factories."""
import json

from . import cli, hooks, tools

PING_SCHEMA = {
    "name": "factory_ping",
    "description": "Check that the open-factory plugin is loaded. Returns {\"ok\": true}.",
    "parameters": {"type": "object", "properties": {}},
}


def _ping(args=None, **kwargs):
    return json.dumps({"ok": True})


def register(ctx):
    ctx.register_cli_command(
        name="factory",
        help="Validate and run Open Factory Spec factories",
        setup_fn=cli.register_cli,
        handler_fn=cli.handle,
    )
    ctx.register_command("factory", cli.chat_command, description="Show Open Factory runs", args_hint="status")
    ctx.register_tool(
        name="factory_ping",
        toolset=tools.TOOLSET,
        schema=PING_SCHEMA,
        handler=_ping,
        description=PING_SCHEMA["description"],
    )
    tools.register(ctx)
    hooks.register(ctx)
