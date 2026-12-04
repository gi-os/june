"""Three small things a mature app has right (#480): a capital on the restart line, `remember` told off for a number, and
`june --help` that doesn't load the whole app."""

import subprocess
import sys

from test_activity import now, real, real_settings, state, tool  # noqa: F401 (fixtures)


def test_remember_is_told_off_for_a_number_or_a_list_and_makes_no_page(real):
    said, *_ = tool(real, "remember", about=5, fact=["a"])  # the wrong types a model sometimes sends
    assert said == "Those arguments weren't JSON. Try again."
    assert state(real).mine.store.find("5") is None
    said, *_ = tool(real, "remember", about="Dana", fact=7)
    assert said == "Those arguments weren't JSON. Try again."
    assert state(real).mine.store.find("Dana") is None  # a good name with a bad fact makes nothing either
    said, *_ = tool(real, "remember", about="Dana", kind="person", fact="Likes oat milk")
    assert said == "Saved on Dana." and state(real).mine.store.find("Dana") is not None  # and the right ones still work


def test_remember_still_asks_for_both_when_one_is_missing(real):
    said, *_ = tool(real, "remember", about="Sam")
    assert said == "Say what it's about and the fact."


def test_importing_the_command_line_does_not_load_the_app():
    """`june --help`, `june devices`, `june pair` and the rest import the module first: it must not pay for the whole app."""
    code = (
        "import sys\n"
        "from june_server.cli import june\n"
        "june(['--help'])\n"
        "print(sorted(m for m in ('june_server.app', 'june_server.state', 'june_server.brain', 'june_server.devices', "
        "'june_server.voice', 'june_server.probe', 'anthropic', 'playwright', 'fastapi') if m in sys.modules))\n"
    )
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith("june: set up and run June") and done.stdout.rstrip().endswith("[]")
