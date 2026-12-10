import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config import ConfigError, load_config
from app.metering.pricing import load_prices

DATA = Path(__file__).resolve().parents[1] / "data"
PRICES = DATA / "model_pricing.json"


def _write(tmp_path: Path, mutate: Callable[[dict[str, Any]], object]) -> Path:
    cfg = json.loads((DATA / "gateway.json").read_text())
    mutate(cfg)
    path = tmp_path / "gateway.json"
    path.write_text(json.dumps(cfg))
    return path


def test_shipped_config_is_valid() -> None:
    cfg = load_config(DATA / "gateway.json", load_prices(PRICES))
    assert set(cfg.model_aliases) == {
        "fast",
        "smart",
        "live",
        "auto",
        "hermes",
        "daedalus",
        "thoth",
        "athena",
        "argus",
    }


def test_prices_are_decimal() -> None:
    prices = load_prices(PRICES)
    assert str(prices["beta-small"].input_per_1m) == "0.10"
    assert str(prices["alpha-large"].output_per_1m) == "15.00"


@pytest.mark.parametrize(
    ("mutate", "message"),
    [
        (
            lambda c: c["model_aliases"]["fast"].update(primary="nope/alpha-small"),
            "unknown provider",
        ),
        (lambda c: c["model_aliases"]["fast"].update(primary="alpha/unpriced"), "price table"),
        (lambda c: c["model_aliases"]["fast"].update(primary="alpha-small"), "provider/model"),
        (
            lambda c: c["model_aliases"]["auto"]["route_by_difficulty"].update(simple="ghost"),
            "ghost",
        ),
        (
            lambda c: c["model_aliases"]["auto"]["route_by_difficulty"].update(simple="auto"),
            "not a direct alias",
        ),
        (lambda c: c["limits"]["max_tokens_ceiling"].update(ghost=1), "ghost"),
    ],
)
def test_invalid_config_fails_fast(
    tmp_path: Path, mutate: Callable[[dict[str, Any]], object], message: str
) -> None:
    path = _write(tmp_path, mutate)
    with pytest.raises(ConfigError, match=message):
        load_config(path, load_prices(PRICES))


def test_target_splits_on_first_slash_only(tmp_path: Path) -> None:
    from app.gateway.executor import Target

    assert Target.parse("openrouter/google/x") == Target("openrouter", "google/x")

    prices = load_prices(PRICES)
    prices["google/x"] = prices["alpha-small"]
    path = _write(
        tmp_path, lambda c: c["model_aliases"]["fast"].update(primary="openrouter/google/x")
    )
    cfg = load_config(path, prices)
    assert cfg.model_aliases["fast"].primary == "openrouter/google/x"
