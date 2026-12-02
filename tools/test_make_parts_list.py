import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


TOOLS = Path(__file__).resolve().parent
SCRIPT = TOOLS / "make-parts-list"

LOCK = '''version = 1
requires-python = ">=3.12"

[[package]]
name = "june-server"
version = "1.2.3"
source = { editable = "." }
dependencies = [
    { name = "web-lib" },
]

[package.dev-dependencies]
dev = [
    { name = "Test_Runner" },
]

[[package]]
name = "web-lib"
version = "2.0.0"
source = { registry = "https://pypi.org/simple" }
dependencies = [
    { name = "core-lib" },
    { name = "win-only", marker = "sys_platform == 'win32'" },
    { name = "fancy", extra = ["speed"] },
]
sdist = { url = "https://files.example.invalid/web_lib-2.0.0.tar.gz", hash = "sha256:aaaa", size = 1 }
wheels = [
    { url = "https://files.example.invalid/web_lib-2.0.0-py3-none-any.whl", hash = "sha256:bbbb", size = 1 },
]

[[package]]
name = "core-lib"
version = "1.0.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.example.invalid/core_lib-1.0.0-py3-none-any.whl", hash = "sha256:cccc", size = 1 },
]

[[package]]
name = "win-only"
version = "3.0.0"
source = { registry = "https://pypi.org/simple" }
dependencies = [
    { name = "deep-win" },
]
wheels = [
    { url = "https://files.example.invalid/win_only-3.0.0-py3-none-any.whl", hash = "sha256:dddd", size = 1 },
]

[[package]]
name = "deep-win"
version = "0.1.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.example.invalid/deep_win-0.1.0-py3-none-any.whl", hash = "sha256:eeee", size = 1 },
]

[[package]]
name = "fancy"
version = "4.0.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.example.invalid/fancy-4.0.0-py3-none-any.whl", hash = "sha256:ffff", size = 1 },
]

[package.optional-dependencies]
speed = [
    { name = "fast-bits" },
]

[[package]]
name = "fast-bits"
version = "5.0.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.example.invalid/fast_bits-5.0.0-py3-none-any.whl", hash = "sha256:1111", size = 1 },
]

[[package]]
name = "test-runner"
version = "9.0.0"
source = { registry = "https://pypi.org/simple" }
wheels = [
    { url = "https://files.example.invalid/test_runner-9.0.0-py3-none-any.whl", hash = "sha256:2222", size = 1 },
]
'''


def load():
    loader = importlib.machinery.SourceFileLoader("make_parts_list", str(SCRIPT))
    spec = importlib.util.spec_from_loader("make_parts_list", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


class MakePartsListTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.dir = Path(temporary.name)
        self.lock = self.dir / "uv.lock"
        self.lock.write_text(LOCK, encoding="utf-8")
        self.tool = load()

    def parts(self, **kwargs):
        return self.tool.build(self.lock, **kwargs)

    def components(self, parts):
        return {c["name"]: c for c in parts["components"]}

    def test_lists_every_package_at_its_exact_version_with_hashes(self):
        parts = self.parts()
        self.assertEqual(parts["bomFormat"], "CycloneDX")
        self.assertEqual(parts["specVersion"], "1.5")
        components = self.components(parts)
        self.assertEqual(set(components), {
            "web-lib", "core-lib", "win-only", "deep-win", "fancy", "fast-bits", "test-runner",
        })
        web = components["web-lib"]
        self.assertEqual(web["version"], "2.0.0")
        self.assertEqual(web["purl"], "pkg:pypi/web-lib@2.0.0")
        hashes = {r["url"].rsplit("/", 1)[1]: r["hashes"][0]["content"] for r in web["externalReferences"]}
        self.assertEqual(hashes, {"web_lib-2.0.0.tar.gz": "aaaa", "web_lib-2.0.0-py3-none-any.whl": "bbbb"})
        self.assertTrue(all(r["hashes"][0]["alg"] == "SHA-256" for r in web["externalReferences"]))

    def test_the_project_itself_is_the_main_component(self):
        parts = self.parts(commit="abc123", contract="0.8")
        root = parts["metadata"]["component"]
        self.assertEqual((root["name"], root["version"], root["type"]), ("june-server", "1.2.3", "application"))
        properties = {p["name"]: p["value"] for p in root["properties"]}
        self.assertEqual(properties["june:commit"], "abc123")
        self.assertEqual(properties["june:contract-version"], "0.8")
        import hashlib
        self.assertEqual(properties["june:uv-lock-sha256"], hashlib.sha256(LOCK.encode()).hexdigest())

    def test_version_argument_wins_and_wheel_hash_goes_on_the_project(self):
        wheel = self.dir / "june_server-1.2.4-py3-none-any.whl"
        wheel.write_bytes(b"not really a wheel")
        parts = self.parts(version="1.2.4", wheel=wheel)
        root = parts["metadata"]["component"]
        self.assertEqual(root["version"], "1.2.4")
        import hashlib
        self.assertEqual(root["hashes"], [{"alg": "SHA-256", "content": hashlib.sha256(b"not really a wheel").hexdigest()}])

    def test_marks_what_is_not_always_installed(self):
        components = self.components(self.parts())
        use = lambda name: {p["name"]: p["value"] for p in components[name].get("properties", [])}.get("june:use")
        self.assertEqual(components["web-lib"]["scope"], "required")
        self.assertEqual(components["core-lib"]["scope"], "required")
        # reached through an extra of a required package: installed
        self.assertEqual(components["fast-bits"]["scope"], "required")
        # behind an environment marker, and everything below it
        self.assertEqual((components["win-only"]["scope"], use("win-only")), ("optional", "conditional"))
        self.assertEqual((components["deep-win"]["scope"], use("deep-win")), ("optional", "conditional"))
        # names are matched the way pip matches them (Test_Runner is test-runner)
        self.assertEqual((components["test-runner"]["scope"], use("test-runner")), ("optional", "dev"))

    def test_dependency_graph_lists_what_each_package_needs(self):
        graph = {d["ref"]: d["dependsOn"] for d in self.parts()["dependencies"]}
        self.assertEqual(graph["june-server@1.2.3"], ["pkg:pypi/web-lib@2.0.0"])
        self.assertIn("pkg:pypi/core-lib@1.0.0", graph["pkg:pypi/web-lib@2.0.0"])
        # an extra that web-lib asks of fancy brings fast-bits into the graph
        self.assertEqual(graph["pkg:pypi/fancy@4.0.0"], ["pkg:pypi/fast-bits@5.0.0"])
        self.assertEqual(graph["pkg:pypi/win-only@3.0.0"], ["pkg:pypi/deep-win@0.1.0"])
        self.assertEqual(graph["pkg:pypi/core-lib@1.0.0"], [])

    def test_every_required_package_can_be_reached_from_june_in_the_graph(self):
        parts = self.parts()
        graph = {d["ref"]: d["dependsOn"] for d in parts["dependencies"]}
        seen, pending = set(), ["june-server@1.2.3"]
        while pending:
            ref = pending.pop()
            if ref not in seen:
                seen.add(ref)
                pending += graph.get(ref, [])
        for component in parts["components"]:
            if component["scope"] == "required":
                self.assertIn(component["bom-ref"], seen)

    def test_real_lock_graph_reaches_every_required_package(self):
        real = TOOLS.parent / "server" / "uv.lock"
        parts = self.tool.build(real)
        graph = {d["ref"]: d["dependsOn"] for d in parts["dependencies"]}
        root = parts["metadata"]["component"]["bom-ref"]
        seen, pending = set(), [root]
        while pending:
            ref = pending.pop()
            if ref not in seen:
                seen.add(ref)
                pending += graph.get(ref, [])
        missing = [c["name"] for c in parts["components"] if c["scope"] == "required" and c["bom-ref"] not in seen]
        self.assertEqual(missing, [])

    def test_same_lock_gives_the_same_file(self):
        first = json.dumps(self.parts())
        second = json.dumps(self.tool.build(self.lock))
        self.assertEqual(first, second)
        self.assertNotIn("timestamp", self.parts()["metadata"])
        self.assertEqual(self.parts(timestamp="2026-12-10T10:00:00Z")["metadata"]["timestamp"], "2026-12-10T10:00:00Z")

    def test_a_package_with_no_hash_is_an_error(self):
        self.lock.write_text(LOCK.replace('hash = "sha256:cccc", ', ""), encoding="utf-8")
        with self.assertRaises(self.tool.PartsError):
            self.parts()

    def test_works_on_the_real_lock_with_no_network(self):
        real = TOOLS.parent / "server" / "uv.lock"
        if not real.exists():
            self.skipTest("no server/uv.lock")
        parts = self.tool.build(real)
        self.assertGreater(len(parts["components"]), 10)
        for component in parts["components"]:
            self.assertRegex(component["version"], r"^\d")
            self.assertTrue(component["externalReferences"])

    def test_command_line_writes_the_file(self):
        out = self.dir / "parts.json"
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--lock", str(self.lock), "-o", str(out)],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(out.read_text())["metadata"]["component"]["version"], "1.2.3")

    def test_command_line_error_is_plain(self):
        result = subprocess.run(
            [sys.executable, str(SCRIPT), "--lock", str(self.dir / "missing.lock")],
            capture_output=True, text=True,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("make-parts-list:", result.stderr)
        self.assertNotIn("Traceback", result.stderr)

    # An install is checked against the file.

    def installed(self, **changes):
        base = {"june-server": "1.2.3", "web-lib": "2.0.0", "core-lib": "1.0.0", "fancy": "4.0.0",
                "fast-bits": "5.0.0", "test-runner": "9.0.0"}
        base.update(changes)
        return {name: version for name, version in base.items() if version is not None}

    def test_install_that_matches_passes_even_without_platform_packages(self):
        lines, ok = self.tool.compare(self.parts(), self.installed())
        self.assertTrue(ok, lines)

    def test_missing_wrong_and_extra_packages_are_reported(self):
        lines, ok = self.tool.compare(
            self.parts(), self.installed(**{"core-lib": None, "web-lib": "2.0.1", "stowaway": "1.0"})
        )
        text = "\n".join(lines)
        self.assertFalse(ok)
        self.assertIn("core-lib 1.0.0 is missing", text)
        self.assertIn("web-lib is 2.0.1, the parts list says 2.0.0", text)
        self.assertIn("stowaway 1.0 is installed but not in the parts list", text)

    def test_wrong_june_version_is_reported(self):
        lines, ok = self.tool.compare(self.parts(), self.installed(**{"june-server": "1.2.2"}))
        self.assertFalse(ok)
        self.assertIn("june-server is 1.2.2, the parts list says 1.2.3", "\n".join(lines))

    def test_check_reads_a_real_python(self):
        installed = self.tool.installed_packages(sys.executable)
        self.assertIsInstance(installed, dict)
        self.assertTrue(all(isinstance(v, str) for v in installed.values()))


if __name__ == "__main__":
    unittest.main()
