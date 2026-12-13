"""One judge call: session export to transcript text, the prompt, the HTTP request, reading the reply."""
import http.client
import json
import urllib.error
import urllib.request
from pathlib import Path

from ruamel.yaml import YAML

try:
    from . import paths
except ImportError:
    import paths

MAX_TOOL_RESULT_CHARS = 4000
MAX_REASON_CHARS = 2000
QUOTE_CHARS = 200

SYSTEM_PROMPT = (
    "You are grading the work of an AI agent in a software factory. Read the rubric, what is being graded, "
    "and the transcript. Judge only from what the transcript and the recorded outputs show. Choose exactly "
    "one label. Reply with one JSON object and nothing else: "
    '{"label": "<one of the label values>", "reason": "<one to three sentences>"}'
)


class JudgeError(Exception):
    """str(exc) is a short reason fit to store and show."""


def render_session(export: dict) -> str:
    messages = export.get("messages") if isinstance(export, dict) else None
    blocks = []
    for message in messages if isinstance(messages, list) else []:
        if not isinstance(message, dict):
            continue
        role, content = message.get("role"), message.get("content")
        lines = []
        if role == "tool":
            if isinstance(content, str):
                extra = len(content) - MAX_TOOL_RESULT_CHARS
                if extra > 0:
                    content = f"{content[:MAX_TOOL_RESULT_CHARS]}… [cut {extra} characters]"
                lines.append(f"TOOL {message.get('tool_name') or ''}:\n{content}")
        else:
            if isinstance(content, str) and role in ("user", "assistant"):
                lines.append(f"{role.upper()}:\n{content}")
            calls = message.get("tool_calls")
            for call in calls if isinstance(calls, list) else []:
                function = call.get("function") if isinstance(call, dict) else None
                if not isinstance(function, dict):
                    continue
                arguments = function.get("arguments")
                if not isinstance(arguments, str):
                    arguments = json.dumps(arguments)
                lines.append(f"CALL {function.get('name') or ''} {arguments}")
        if lines:
            blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def fit(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    head = limit // 4
    tail = limit - head
    left_out = len(text) - head - tail
    return f"{text[:head]}\n… [{left_out} characters of the conversation left out] …\n{text[len(text) - tail:]}"


def build_messages(*, rubric: str, labels: list[tuple[str, float, str]], subject: str, transcript: str) -> list[dict]:
    label_lines = "\n".join(f"- {value} (score {score}): {description}" for value, score, description in labels)
    user = (f"# Rubric\n{rubric}\n\n# Labels\n{label_lines}\n\n"
            f"# What is being graded\n{subject}\n\n# Transcript\n{transcript}")
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": user}]


def _first_label_object(text: str):
    decoder = json.JSONDecoder()
    index = text.find("{")
    while index != -1:
        try:
            value, _ = decoder.raw_decode(text, index)
        except ValueError:
            value = None
        if isinstance(value, dict) and "label" in value:
            return value
        index = text.find("{", index + 1)
    return None


def parse_reply(text: str | None, label_values: list[str]) -> tuple[str, str]:
    quote = (text or "")[:QUOTE_CHARS]
    found = _first_label_object(text) if isinstance(text, str) else None
    if found is None:
        raise JudgeError(f"The judge's reply has no JSON object with a label: {quote!r}")
    label = found["label"]
    wanted = label.strip().lower() if isinstance(label, str) else None
    for value in label_values:
        if value.strip().lower() == wanted:
            reason = found.get("reason")
            return value, reason[:MAX_REASON_CHARS] if isinstance(reason, str) else ""
    raise JudgeError(f"The judge's label is not one of {label_values}: {quote!r}")


def endpoint(hermes_root: Path | None = None) -> tuple[str, str]:
    path = (hermes_root or paths.hermes_root()) / "config.yaml"
    try:
        data = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    except Exception:  # missing file or unparseable YAML: same answer for the caller
        data = None
    model = data.get("model") if isinstance(data, dict) else None
    base_url = model.get("base_url") if isinstance(model, dict) else None
    if not isinstance(base_url, str) or not base_url:
        raise JudgeError("Hermes root config has no model.base_url; scorers need an OpenAI-compatible endpoint.")
    api_key = model.get("api_key")
    return base_url, api_key if isinstance(api_key, str) and api_key else "none"


def complete(base_url: str, api_key: str, model: str, messages: list[dict], timeout: float) -> str:
    body = json.dumps({"model": model, "messages": messages, "temperature": 0}).encode()
    try:
        request = urllib.request.Request(
            f"{base_url.rstrip('/')}/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read())
        content = payload["choices"][0]["message"]["content"]
    except urllib.error.HTTPError as exc:
        exc.close()
        raise JudgeError(f"The model server answered HTTP {exc.code}.") from exc
    except (OSError, http.client.HTTPException, ValueError, KeyError, IndexError, TypeError) as exc:
        # OSError covers timeouts and connection errors; urllib's URLError is one; ValueError covers bad JSON and bad URLs
        raise JudgeError(f"The model server call failed: {type(exc).__name__}: {exc}"[:300]) from exc
    if not isinstance(content, str) or not content.strip():
        raise JudgeError("The model server's reply has no content.")
    return content
