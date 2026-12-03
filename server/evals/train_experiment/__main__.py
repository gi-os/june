import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from train_experiment import cli  # noqa: E402

sys.exit(cli.main())
