from decimal import Decimal

import pytest

from app.metering.pricing import load_prices, price_for
from app.money import cost_usd, format_usd, round_usd, to_nano
from tests.test_config import PRICES

D = Decimal


@pytest.mark.parametrize(
    ("model", "prompt", "completion", "expected"),
    [
        ("alpha-small", 1000, 500, "0.000450000"),
        ("alpha-large", 1000, 500, "0.010500000"),
        ("beta-small", 1000, 500, "0.000300000"),
        ("beta-large", 1000, 500, "0.007500000"),
        ("alpha-small", 0, 0, "0.000000000"),
    ],
)
def test_cost_per_model(model: str, prompt: int, completion: int, expected: str) -> None:
    p = price_for(load_prices(PRICES), model)
    assert cost_usd(prompt, completion, p.input_per_1m, p.output_per_1m) == D(expected)


def test_rounding_is_half_even_and_applied_once() -> None:
    assert round_usd(D("0.0000000005")) == D("0.000000000")  # tie rounds to even
    assert round_usd(D("0.0000000015")) == D("0.000000002")
    # 4.9e-10 + 4.9e-10 = 9.8e-10 -> 1e-9; rounding each term first would give 0.
    assert cost_usd(1, 1, D("0.00049"), D("0.00049")) == D("0.000000001")


def test_format_and_nano() -> None:
    assert format_usd(D("0")) == "0"
    assert format_usd(D("0.000000000")) == "0"
    assert format_usd(D("0.000450000")) == "0.00045"
    assert format_usd(D("0.000000001")) == "0.000000001"
    assert format_usd(D("10.500000000")) == "10.5"
    assert to_nano(D("0.000450000")) == 450_000
