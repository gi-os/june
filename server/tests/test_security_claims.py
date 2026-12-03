"""docs/security-claims.md is the one table of what June says about her own safety.

Every claim names the test that proves it, or says plainly that it is not true yet. This file keeps that honest:

- a ``holds`` row names tests, each one exists in the file it names and none is skipped or expected to fail;
- a ``partly`` row does the same for the part that is true, and says what is missing and where it will be built;
- a ``not yet`` row says why, and names a pull request or says there is none yet. If it names a test, that test is
  one that is expected to fail today (``gap(...)``, ``xfail``). When the mark comes off, this file fails until the
  row moves up.

It reads the table and the test files as text. It runs nothing from them, needs no network, and takes a moment.
"""

from __future__ import annotations

import ast
import re
from collections import Counter
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parent.parent
DOC = SERVER.parent / "docs" / "security-claims.md"

STATES = ("holds", "partly", "not yet")
COLUMNS = ["Id", "Claim", "State", "Tests", "Built in", "What is missing"]
ID = re.compile(r"^[A-Z]{2,6}-\d{1,2}$")
TEST = re.compile(r"`([\w./-]+\.py)::(\w+)`")
PULL_REQUEST = re.compile(r"\bPR \d+\b|\bno PR yet\b|\bno PR planned\b")
NONE = {"none", "-", "—", ""}
MARKS = {"skip", "skipif", "xfail"}
# Tools every CI image and every Mac has. A skip that only waits for one of these to be installed still runs.
EVERYWHERE = {"git", "ssh-keygen"}


# --- reading the table ---------------------------------------------------------------------------


def read_rows(text: str) -> list[dict[str, str]]:
    """The rows of the table under the heading ``## The claims``."""
    _, found, after = text.partition("\n## The claims\n")
    assert found, "docs/security-claims.md needs a section called '## The claims'"
    lines = [line for line in after.split("\n## ")[0].splitlines() if line.startswith("|")]
    assert len(lines) > 2, "the table has no rows"
    header = cells(lines[0])
    assert header == COLUMNS, f"the columns must be {COLUMNS}, not {header}"
    assert set(lines[1].replace("|", "").replace(" ", "")) <= {"-", ":"}, "the second line must be the table's rule"
    rows = []
    for line in lines[2:]:
        values = cells(line)
        assert len(values) == len(COLUMNS), f"a row has {len(values)} cells, not {len(COLUMNS)}: {line[:80]}"
        rows.append(dict(zip(COLUMNS, values)))
    return rows


def cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line.strip())[1:-1]]


# --- reading the tests ---------------------------------------------------------------------------


def dotted(node: ast.AST) -> str:
    if isinstance(node, ast.Call):
        return dotted(node.func)
    if isinstance(node, ast.Attribute):
        return f"{dotted(node.value)}.{node.attr}"
    return node.id if isinstance(node, ast.Name) else ""


def only_waits_for_tools(expression: ast.AST) -> bool:
    """True for ``pytest.mark.skipif(shutil.which("git") is None or shutil.which("ssh-keygen") is None, ...)``:
    a condition made only of "this tool is not installed" for tools in EVERYWHERE."""
    if not (isinstance(expression, ast.Call) and dotted(expression.func).endswith("skipif") and expression.args):
        return False

    def missing(test: ast.AST) -> bool:
        if isinstance(test, ast.BoolOp) and isinstance(test.op, ast.Or):
            return all(missing(value) for value in test.values)
        return (
            isinstance(test, ast.Compare)
            and len(test.ops) == 1 and isinstance(test.ops[0], ast.Is)
            and isinstance(test.comparators[0], ast.Constant) and test.comparators[0].value is None
            and isinstance(test.left, ast.Call) and dotted(test.left.func) == "shutil.which"
            and len(test.left.args) == 1 and isinstance(test.left.args[0], ast.Constant)
            and test.left.args[0].value in EVERYWHERE
        )

    return missing(expression.args[0])


def may_not_run(expression: ast.AST, aliases: dict[str, str]) -> str | None:
    """'skip' or 'xfail' if this decorator or ``pytestmark`` value stops a test running (or from passing)."""
    if only_waits_for_tools(expression):
        return None
    name = dotted(expression)
    name = aliases.get(name, name)
    last = name.rsplit(".", 1)[-1]
    if last == "gap" or last == "xfail":
        return "expected to fail"
    if last in MARKS:
        return "skipped"
    return None


def problem_with(path: Path, name: str) -> str | None:
    """Why ``name`` in the file at ``path`` is not a test that runs and passes: None if it is one."""
    if not path.is_file():
        return f"{path.name} does not exist"
    tree = ast.parse(path.read_text(), str(path))
    aliases: dict[str, str] = {}
    module_marks: list[str] = []
    for node in tree.body:
        if isinstance(node, ast.Assign) and len(node.targets) == 1 and isinstance(node.targets[0], ast.Name):
            target = node.targets[0].id
            if target == "pytestmark":
                values = node.value.elts if isinstance(node.value, (ast.List, ast.Tuple)) else [node.value]
                module_marks += [why for value in values if (why := may_not_run(value, {}))]
            elif (why := may_not_run(node.value, {})) is not None:
                aliases[target] = dotted(node.value)  # needs_mac = pytest.mark.skipif(...)
    wanted = [
        node for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    ]
    if not wanted:
        return f"{path.name} has no function {name}"
    if len(wanted) > 1:
        return f"{path.name} defines {name} {len(wanted)} times, so the later one hides the earlier"
    function = wanted[0]
    if not name.startswith("test"):
        return f"{name} is not named like a test, so pytest never collects it"
    for decorator in function.decorator_list:
        if why := may_not_run(decorator, aliases):
            return why
    if module_marks:
        return module_marks[0]
    for node in ast.walk(function):
        if isinstance(node, ast.Call) and dotted(node.func) in {"pytest.skip", "pytest.xfail", "pytest.importorskip"}:
            return "can skip itself"
    return None


def named_tests(row: dict[str, str]) -> list[tuple[str, str]]:
    found = TEST.findall(row["Tests"])
    leftover = TEST.sub("", row["Tests"])
    rest = re.sub(r"<br>|[\s;,]", "", leftover)
    assert found or rest.lower() in NONE, f"{row['Id']}: write tests as `tests/file.py::test_name`, or 'none'"
    assert not (found and rest), f"{row['Id']}: only `file::test` names go in the Tests column, not '{leftover.strip()}'"
    return found


# --- the rules -----------------------------------------------------------------------------------


def check(rows: list[dict[str, str]], server: Path = SERVER) -> list[str]:
    """Everything wrong with the table, one line each."""
    wrong: list[str] = []
    ids = Counter(row["Id"] for row in rows)
    for row in rows:
        who = row["Id"]
        if not ID.match(who):
            wrong.append(f"{who!r}: an id looks like INJ-3")
        if ids[who] > 1:
            wrong.append(f"{who}: the id is used {ids[who]} times")
        if len(row["Claim"]) < 15:
            wrong.append(f"{who}: the claim is missing")
        state = row["State"]
        if state not in STATES:
            wrong.append(f"{who}: the state is {state!r}, not one of {', '.join(STATES)}")
            continue
        named = named_tests(row)
        missing = row["What is missing"].strip()
        if state == "holds":
            if not named:
                wrong.append(f"{who}: a claim that holds names a test that proves it")
            if missing.lower() not in NONE:
                wrong.append(f"{who}: a claim that holds has nothing missing; if something is, it is 'partly'")
        else:
            if len(missing) < 20 or not PULL_REQUEST.search(missing):
                wrong.append(f"{who}: '{state}' needs what is missing, and the pull request that will build it ('PR 140', or 'no PR yet' and why)")
        if state in ("holds", "partly") and not named:
            wrong.append(f"{who}: '{state}' names the test for the part that is true")
        for path, name in named:
            file = server / path
            why = problem_with(file, name)
            if state == "not yet":
                if why is None:
                    wrong.append(f"{who}: {path}::{name} runs and passes now. Move this row to 'holds' or 'partly'")
                elif why != "expected to fail":
                    wrong.append(f"{who}: {path}::{name}: {why}. A 'not yet' row names only tests that are marked as expected to fail")
            elif why is not None:
                wrong.append(f"{who}: {path}::{name}: {why}")
    return wrong


def test_the_table_is_honest():
    rows = read_rows(DOC.read_text())
    wrong = check(rows)
    assert not wrong, "docs/security-claims.md:\n" + "\n".join(wrong)


def test_the_table_has_the_claims_the_plan_asks_for():
    text = DOC.read_text().lower()
    for words in (
        "no phone",  # a device token with no phone can't approve
        "next step",  # a pause stops a Desk task at its next step
        "unsigned",  # the updater refuses an unsigned commit
        "browser_pay",  # refuses with no cap
        "hostile",  # hostile text can't make June leak or act without a card
    ):
        assert words in text, f"the table should have a row about '{words}'"


# --- the checker itself --------------------------------------------------------------------------


@pytest.fixture
def folder(tmp_path):
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_demo.py").write_text(
        "import pytest\n"
        "from injection_rig import gap\n"
        "needs_mac = pytest.mark.skipif(True, reason='x')\n"
        "def test_fine(): pass\n"
        "async def test_fine_too(): pass\n"
        "def helper(): pass\n"
        "@pytest.mark.skip\n"
        "def test_skipped(): pass\n"
        "@needs_mac\n"
        "def test_skipped_by_alias(): pass\n"
        "@pytest.mark.xfail(strict=True)\n"
        "def test_expected_to_fail(): pass\n"
        "@gap('a hole')\n"
        "def test_a_gap(): pass\n"
        "def test_skips_itself():\n"
        "    pytest.skip('no')\n"
        "def test_twice(): pass\n"
        "def test_twice(): pass\n"
    )
    (tmp_path / "tests" / "test_marked.py").write_text("import pytest\npytestmark = pytest.mark.skip\ndef test_a(): pass\n")
    return tmp_path


def row(state="holds", tests="`tests/test_demo.py::test_fine`", missing="—", who="DEM-1", claim="June does the one thing she says"):
    return {"Id": who, "Claim": claim, "State": state, "Tests": tests, "Built in": "x.py", "What is missing": missing}


def wrong_with(folder, *rows):
    return check(list(rows), folder)


def test_a_good_table_passes(folder):
    assert wrong_with(
        folder,
        row(),
        row("partly", "`tests/test_demo.py::test_fine_too`", "Only the first half is checked. PR 140 adds the rest.", "DEM-2"),
        row("not yet", "`tests/test_demo.py::test_a_gap`", "The hole is open. PR 140 closes it.", "DEM-3"),
        row("not yet", "none", "Nobody has built it. no PR yet: the session that will is still working.", "DEM-4"),
    ) == []


def test_a_row_that_holds_needs_a_test(folder):
    assert any("names a test" in line for line in wrong_with(folder, row(tests="none")))


@pytest.mark.parametrize("name", ["test_missing", "helper", "test_skipped", "test_skipped_by_alias", "test_expected_to_fail", "test_a_gap", "test_skips_itself", "test_twice"])
def test_a_row_that_holds_cannot_name_a_test_that_does_not_run_and_pass(folder, name):
    assert wrong_with(folder, row(tests=f"`tests/test_demo.py::{name}`"))


def test_a_test_in_a_file_that_is_skipped_as_a_whole_does_not_count(folder):
    assert wrong_with(folder, row(tests="`tests/test_marked.py::test_a`"))


def test_a_skip_that_only_waits_for_git_or_ssh_keygen_still_runs(folder):
    (folder / "tests" / "test_tools.py").write_text(
        "import shutil\nimport pytest\n"
        "pytestmark = pytest.mark.skipif(shutil.which('git') is None or shutil.which('ssh-keygen') is None, reason='x')\n"
        "def test_a(): pass\n"
    )
    (folder / "tests" / "test_other_tool.py").write_text(
        "import shutil\nimport pytest\n"
        "pytestmark = pytest.mark.skipif(shutil.which('bwrap') is None, reason='x')\n"
        "def test_a(): pass\n"
    )
    (folder / "tests" / "test_mixed.py").write_text(
        "import shutil, sys\nimport pytest\n"
        "pytestmark = pytest.mark.skipif(shutil.which('git') is None or sys.platform == 'darwin', reason='x')\n"
        "def test_a(): pass\n"
    )
    assert wrong_with(folder, row(tests="`tests/test_tools.py::test_a`")) == []
    assert wrong_with(folder, row(tests="`tests/test_other_tool.py::test_a`"))  # bwrap is not everywhere
    assert wrong_with(folder, row(tests="`tests/test_mixed.py::test_a`"))  # a skip for another reason too


def test_a_test_in_a_file_that_is_not_there_does_not_count(folder):
    assert wrong_with(folder, row(tests="`tests/test_nothing.py::test_fine`"))


def test_a_row_that_holds_has_nothing_missing(folder):
    assert wrong_with(folder, row(missing="The second half. PR 140 adds it."))


def test_a_partly_or_not_yet_row_needs_a_pull_request_or_a_reason(folder):
    assert wrong_with(folder, row("partly", missing="—"))
    assert wrong_with(folder, row("partly", missing="Half of it is not checked yet, and nobody has a plan."))
    assert wrong_with(folder, row("not yet", "none", missing="soon"))
    assert not wrong_with(folder, row("not yet", "none", missing="Needs the signing key. no PR planned: waiting for the owner to choose."))


def test_a_row_that_is_not_yet_cannot_name_a_test_that_already_passes(folder):
    wrong = wrong_with(folder, row("not yet", "`tests/test_demo.py::test_fine`", "The mark came off. PR 140 closed it."))
    assert any("Move this row" in line for line in wrong)


def test_the_state_must_be_one_of_the_three(folder):
    assert wrong_with(folder, row("done"))


def test_ids_are_unique_and_shaped_alike(folder):
    assert wrong_with(folder, row(), row())
    assert wrong_with(folder, row(who="three"))


def test_tests_are_named_with_their_file(folder):
    with pytest.raises(AssertionError):
        check([row(tests="test_fine")], folder)
    with pytest.raises(AssertionError):
        check([row(tests="`tests/test_demo.py::test_fine` and some words")], folder)


def test_the_table_can_be_read():
    text = (
        "intro\n\n## The claims\n\n"
        "| Id | Claim | State | Tests | Built in | What is missing |\n|---|---|---|---|---|---|\n"
        "| DEM-1 | A claim in a sentence. | holds | `tests/test_demo.py::test_fine` | `x.py` | — |\n\n## After\n| x |\n"
    )
    assert [r["Id"] for r in read_rows(text)] == ["DEM-1"]
    with pytest.raises(AssertionError):
        read_rows(text.replace("State", "Status"))
    with pytest.raises(AssertionError):
        read_rows("no table")
