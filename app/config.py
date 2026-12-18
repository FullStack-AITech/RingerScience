"""Runtime configuration, read from environment variables."""

import os
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DATASET = PROJECT_ROOT / "Data Engineer-AbbVie AI Data Collection.xlsx"


def dataset_path() -> Path:
    return Path(os.environ.get("DATASET_PATH", DEFAULT_DATASET))
