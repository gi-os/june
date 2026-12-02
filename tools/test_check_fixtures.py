import json
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory


TOOLS = Path(__file__).resolve().parent
FIXTURES = TOOLS.parent / "docs" / "fixtures"


class CheckFixturesTest(unittest.TestCase):
    def test_rejects_invalid_value_in_shared_schema(self):
        with TemporaryDirectory() as temp_dir:
            fixtures = Path(temp_dir) / "fixtures"
            shutil.copytree(FIXTURES, fixtures)
            today = fixtures / "get-today.json"
            response = json.loads(today.read_text(encoding="utf-8"))
            response["cards"][0]["pebble"] = "not-a-pebble"
            today.write_text(json.dumps(response), encoding="utf-8")

            result = subprocess.run(
                [sys.executable, str(TOOLS / "check-fixtures"), str(fixtures)],
                capture_output=True,
                text=True,
                check=False,
            )

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertIn(
            "get-today.json:$.cards[0].pebble: 'not-a-pebble'", result.stderr
        )
