"""Hypothesis profiles for the property tests.

`ci` (the default) is derandomized: every run tries the same examples, so a red run is
reproducible and a green one stays green until the code changes. `dev` explores new random
examples on each run, `nightly` explores many more. Pick one with `HYPOTHESIS_PROFILE`.

With `CI` set, hypothesis starts from its own derandomized `ci` settings without an example
database, and a profile inherits what it leaves unset, so `nightly` sets both explicitly.
"""

import os

from hypothesis import HealthCheck, settings
from hypothesis.database import DirectoryBasedExampleDatabase

_SLOW_GENERATION = [HealthCheck.too_slow, HealthCheck.data_too_large]

settings.register_profile(
    "ci",
    max_examples=100,
    derandomize=True,
    deadline=None,
    database=None,
    print_blob=True,
    suppress_health_check=_SLOW_GENERATION,
)
settings.register_profile(
    "dev",
    max_examples=200,
    deadline=None,
    print_blob=True,
    suppress_health_check=_SLOW_GENERATION,
)
settings.register_profile(
    "nightly",
    max_examples=5000,
    derandomize=False,
    database=DirectoryBasedExampleDatabase(".hypothesis/examples"),
    deadline=None,
    print_blob=True,
    suppress_health_check=_SLOW_GENERATION,
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "ci"))
