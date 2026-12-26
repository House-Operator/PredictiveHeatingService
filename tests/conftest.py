import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent))


# Test layers, so CI can run and report each one on its own (`pytest -m unit`).
# A test that requests the `hass` fixture is an integration test, everything else is
# a unit test; the lifecycle module marks itself `e2e`.
def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if item.get_closest_marker("e2e"):
            continue
        fixtures: set[str] = set(getattr(item, "fixturenames", ()))
        item.add_marker(pytest.mark.integration if "hass" in fixtures else pytest.mark.unit)
