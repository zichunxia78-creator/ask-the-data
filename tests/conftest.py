import json

import pandas as pd
import pytest

from agent.data import ROOT, load_fixture, load_view

FIXTURES = ROOT / "tests" / "fixtures"


@pytest.fixture(scope="session")
def prepared():
    return load_view("prepared")


@pytest.fixture(scope="session")
def raw():
    return load_view("raw")


@pytest.fixture(scope="session")
def missing_fixture():
    return load_fixture(FIXTURES / "missing_values_synthetic.csv")


@pytest.fixture(scope="session")
def constant_price_fixture():
    return load_fixture(FIXTURES / "constant_price_synthetic.csv")


@pytest.fixture(scope="session")
def fixture_expected():
    return json.loads((FIXTURES / "expected_results.json").read_text())


@pytest.fixture(scope="session")
def reference():
    # Answer key: read ONLY by tests, never by the runtime agent.
    return json.loads((ROOT / "evaluation" / "reference_results.json").read_text())


@pytest.fixture
def tiny():
    """Hand-made rows for rule tests; values chosen to make sums obvious."""
    return pd.DataFrame({
        "ordered_on": pd.to_datetime(["2025-01-10", "2025-01-20", "2025-02-05", "2025-04-01"]),
        "store_no": ["010386", "4001", "4001", "4001"],
        "store_name": ["A STORE", "B STORE", "B STORE #2", "B STORE"],
        "county_name": ["POLK", None, "POLK", "POLK"],
        "item_no": ["1", "1", "2", "2"],
        "sales_dollars": [100.0, 50.0, -20.0, 0.0],
        "sales_bottles": [10.0, 5.0, -2.0, 0.0],
    })
