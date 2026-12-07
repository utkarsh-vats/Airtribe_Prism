import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path


@dataclass(frozen=True)
class Price:
    input_per_1m: Decimal
    output_per_1m: Decimal


def load_prices(path: Path) -> dict[str, Price]:
    """Read the price table; floats are parsed straight to Decimal so no float ever exists."""
    raw = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    return {
        model: Price(Decimal(entry["input_per_1m"]), Decimal(entry["output_per_1m"]))
        for model, entry in raw.items()
        if not model.startswith("_")
    }
