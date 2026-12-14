"""The Databricks golden tests reuse helpers from ``test_snowflake_golden``
(imported as a sibling module). Put this folder on the import path so that
works however pytest is started -- ``pytest Tests`` as well as
``pytest Tests/golden``."""

import sys
from pathlib import Path

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)
