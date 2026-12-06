import pytest

from agent.grounding import extract_numbers, unverified_numbers

SRC = ['{"total": 726929.95, "change_pct": 5.6101, "top_n_share_pct": 49.1117, "n": 196, '
       '"r2_in_sample": 0.000525476, "key": "010386", "change_abs": -13199.94}']


@pytest.mark.parametrize("answer", [
    "Q2 2025 procurement was $726,929.95.",
    "About $727K in Q2.",
    "Roughly $0.73 million.",
    "Up 5.6% (5.61%) from Q1.",
    "Top five stores held 49.1% of dollars.",
    "Store 010386 led; n = 196; R² = 0.0005.",
    "Q4 fell by $13,199.94 versus Q3 (2025-10-01 to 2025-12-31).",
    "The top 5 stores in Q2 of 2025",           # small ints, labels, user/year handled
])
def test_grounded_numbers_pass(answer):
    assert unverified_numbers(answer, SRC + ["2025"]) == []


@pytest.mark.parametrize("answer,bad", [
    ("Q2 was $812,000.", ["812,000"]),
    ("Up 7.2% from Q1.", ["7.2"]),
    ("Top five held 49.2%.", ["49.2"]),
    ("Combined, Q1 and Q2 were $1.42 million.", ["1.42 million"]),
])
def test_ungrounded_numbers_flagged(answer, bad):
    assert unverified_numbers(answer, SRC) == bad


def test_scaled_extraction():
    (n,) = extract_numbers("$2.98 million")
    assert n.value == pytest.approx(2.98e6) and n.tolerance == pytest.approx(5000)


def test_small_percentages_and_dollars_are_not_exempt():
    assert unverified_numbers("Grew 12% to $7.", SRC) == ["12", "7"]
