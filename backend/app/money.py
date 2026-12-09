from decimal import ROUND_HALF_EVEN, Decimal

NANO = Decimal("0.000000001")
_PER_MILLION = Decimal(1_000_000)


def round_usd(value: Decimal) -> Decimal:
    """The single rounding step for money: nano-USD, half-even."""
    return value.quantize(NANO, rounding=ROUND_HALF_EVEN)


def cost_usd(
    prompt_tokens: int, completion_tokens: int, input_per_1m: Decimal, output_per_1m: Decimal
) -> Decimal:
    raw = (
        Decimal(prompt_tokens) * input_per_1m / _PER_MILLION
        + Decimal(completion_tokens) * output_per_1m / _PER_MILLION
    )
    return round_usd(raw)


def to_nano(value: Decimal) -> int:
    if value != round_usd(value):
        raise ValueError("to_nano needs an already-rounded nano-USD value")
    return int(value.scaleb(9))


def format_usd(value: Decimal) -> str:
    """Plain decimal string with no exponent or trailing zeros ('0' for zero)."""
    return format(value.normalize(), "f") if value else "0"
