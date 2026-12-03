"""What the apps tests share: a runner that works on any machine, and small helpers.

``PlainRunner`` is the real runner (timeouts, the output cap, the exit codes, the answer checks) with one
change: it starts Python without the Seatbelt profile, so those paths can be tested anywhere. It is for
test code only; the server never runs an app outside the sandbox (``test_apps.py`` checks the sandbox itself
on a Mac, and that a machine without one runs nothing).
"""

import json
from pathlib import Path

from june_server.apps import Apps, SandboxRunner


class PlainRunner(SandboxRunner):
    def ready(self) -> bool:
        return True

    def command(self, folder: Path) -> list[str]:
        return [str(self.python), "-I", "-S", "-B", "app.py"]


def program(blocks=None, state=None, summary=None, message=None, **more) -> str:
    """The source of an app that prints a fixed answer, and ignores its input."""
    answer = {"blocks": blocks if blocks is not None else [{"type": "text", "text": "hello"}]}
    if state is not None:
        answer["state"] = state
    if summary is not None:
        answer["summary"] = summary
    if message is not None:
        answer["message"] = message
    answer.update(more)
    return f"import json, sys\njson.load(sys.stdin)\nprint(json.dumps({answer!r}))\n"


ECHO = """\
import json, sys
request = json.load(sys.stdin)
state = request["state"]
state["runs"] = state.get("runs", 0) + 1
if request.get("action"):
    state["last"] = [request["action"], request.get("values")]
blocks = [
    {"type": "text", "text": "runs: %d" % state["runs"]},
    {"type": "text", "text": json.dumps(request["data"], sort_keys=True)},
    {"type": "buttons", "items": [{"action_id": "tap", "label": "Tap"}]},
    {"type": "form", "id": "add", "fields": [{"id": "amount", "label": "Amount", "kind": "money", "required": True}], "submit": {"action_id": "add", "label": "Add"}},
]
print(json.dumps({"blocks": blocks, "state": state, "summary": "runs %d" % state["runs"], "message": "done"}))
"""


def new_apps(tmp_path, data=None, runner=None) -> Apps:
    return Apps(root=tmp_path / "apps", data=data or (lambda kind: {"kind": kind}), runner=runner or PlainRunner())


def state_of(apps: Apps, app_id: str) -> dict:
    return json.loads((apps.root / app_id / "state.json").read_text())
