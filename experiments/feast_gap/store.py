from pathlib import Path

import pandas as pd
from feast import FeatureStore


def create_store(directory: Path, rows: pd.DataFrame) -> FeatureStore:
    """Create a local Feast project in `directory` that serves `rows`."""
    raise NotImplementedError
