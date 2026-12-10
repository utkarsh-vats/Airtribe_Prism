from decimal import Decimal as D
from typing import Any

import pytest

from app.config import ConfigError, PricingConfig, load_config
from app.gateway.pipeline import Pipeline
from app.metering.events import RequestTrace
from app.metering.pricing import load_prices
from app.money import billed_usd
from app.providers.base import Usage
from tests.test_config import DATA, PRICES, _write


@pytest.mark.parametrize(
    ("prompt", "completion", "pct", "provider", "billed"),
    [
        (1000, 500, "10", "0.00045", "0.000495"),
        (1000, 500, "0", "0.00045", "0.00045"),
        (1000, 500, "2.5", "0.00045", "0.000461250"),
        (1, 1, "10", "0.00000075", "0.000000825"),
    ],
)
def test_billed_provider_margin(
    prompt: int, completion: int, pct: str, provider: str, billed: str
) -> None:
    p = load_prices(PRICES)["alpha-small"]
    got_provider, got_billed = billed_usd(
        prompt, completion, p.input_per_1m, p.output_per_1m, D(pct)
    )
    assert (got_provider, got_billed) == (D(provider), D(billed))
    assert got_billed - got_provider >= 0


def test_rounding_edge_each_rounded_once() -> None:
    # Prices are per 1M tokens, so 1 token at 0.0005 costs exactly 5e-10.
    # provider: tie rounds half-even to 0; billed: 5.5e-10 -> 1e-9. Margin comes from the exact
    # value, not from the rounded provider cost.
    assert billed_usd(1, 0, D("0.0005"), D(0), D(10)) == (D("0E-9"), D("1E-9"))
    # exact 1.5e-9: provider tie -> 2e-9 (even); billed 1.65e-9 -> 2e-9
    assert billed_usd(1, 0, D("0.0015"), D(0), D(10)) == (D("2E-9"), D("2E-9"))
    # exact 1e-9 x 1.5 = 1.5e-9 -> tie to even 2e-9; provider 1e-9
    assert billed_usd(1, 0, D("0.001"), D(0), D(50)) == (D("1E-9"), D("2E-9"))


def test_override_precedence_and_validation(tmp_path: Any) -> None:
    cfg = PricingConfig(default_markup_pct="10", provider_markup_pct={"alpha": "25"})  # type: ignore[arg-type]
    assert cfg.markup_for("alpha") == D(25) and cfg.markup_for("beta") == D(10)
    assert PricingConfig().markup_for("alpha") == 0
    prices = load_prices(PRICES)
    shipped = load_config(DATA / "gateway.json", prices)
    assert shipped.pricing.default_markup_pct == D(10)
    for bad, msg in [
        ({"default_markup_pct": "-1", "provider_markup_pct": {}}, "non-negative"),
        ({"default_markup_pct": "10", "provider_markup_pct": {"nope": "5"}}, "unknown provider"),
    ]:
        path = _write(tmp_path, lambda c, bad=bad: c.update(pricing=bad))
        with pytest.raises(ConfigError, match=msg):
            load_config(path, prices)


def test_pipeline_bills_with_provider_override() -> None:
    prices = load_prices(PRICES)
    base = load_config(DATA / "gateway.json", prices)
    cfg = base.model_copy(
        update={
            "pricing": PricingConfig(default_markup_pct=D(10), provider_markup_pct={"beta": D(50)})
        }
    )
    pipe = Pipeline(cfg, prices, {}, None)  # type: ignore[arg-type]
    for provider, model, expect_billed in [
        ("alpha", "alpha-small", "0.000495"),
        ("beta", "beta-small", "0.000450"),
    ]:
        trace = RequestTrace(requested_model="fast")
        trace.provider = provider
        billed = pipe._cost(model, Usage(1000, 500), trace)
        assert billed == D(expect_billed)
        assert trace.provider_cost < billed
    assert trace.provider_cost == D("0.0003")  # beta-small: 0.10 / 0.40 per 1M
