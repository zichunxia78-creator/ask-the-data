"""User-stated periods (agent/provenance.py) and unsupported-concept detection (agent/scope.py)."""
import datetime as dt

import pandas as pd
import pytest

from agent import scope
from agent.provenance import stated_periods

TODAY = dt.date(2026, 12, 3)


def spans(text):
    return [(str(a.date()), str(b.date())) for a, b in stated_periods([text], [2025], TODAY)]


@pytest.mark.parametrize("text,expected", [
    ("Which county led in the second quarter of 2025?", [("2025-04-01", "2025-06-30")]),
    ("Total dollars in May 2025?", [("2025-05-01", "2025-05-31")]),
    ("Compare January 2025 and January 2024.", [("2025-01-01", "2025-01-31"), ("2024-01-01", "2024-01-31")]),
    ("the last three months of 2025", [("2025-10-01", "2025-12-31")]),
    ("the first half of 2025", [("2025-01-01", "2025-06-30")]),
    ("calendar Q1 2025", [("2025-01-01", "2025-03-31")]),
    ("between 2025-04-01 and 2025-06-30, i.e. 2025-04-01 to 2025-06-30", [("2025-04-01", "2025-06-30")]),
    ("Which shop did the best job last year?", [("2025-01-01", "2025-12-31")]),
    ("Fine, and in Q3?", [("2025-07-01", "2025-09-30")]),
    # not stated: must lead to a clarifying question
    ("Who had the most sales last quarter?", []),
    ("Bottles ordered in the summer of 2025?", []),
    ("Total procurement dollars in FY2025?", []),
    ("What were total procurement dollars?", []),
    ("You may want to check this", []),                                 # "may" the verb
])
def test_stated_periods(text, expected):
    assert spans(text) == expected


@pytest.mark.parametrize("text,codes", [
    ("Which products ran out of stock during the summer?", ["STOCK_NOT_IN_DATA"]),
    ("Are there products whose orders dropped to zero, and does that mean they sold out?", ["STOCK_NOT_IN_DATA"]),
    ("Which category earns retailers the best margin?", ["PROFIT_NOT_IN_DATA"]),
    ("How many purchases did customers make at these stores?", ["CONSUMER_NOT_IN_DATA"]),
    ("What share of Iowa's statewide liquor purchases do these stores represent?", ["STATEWIDE_NOT_IN_DATA"]),
    ("Rank the top five stores by procurement dollars in 2025-Q1.", []),
    ("What is missing in this dataset?", []),
])
def test_scope_detection(text, codes):
    assert scope.detect(text) == codes
