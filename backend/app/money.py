from decimal import ROUND_HALF_EVEN, Decimal

NANO = Decimal("0.000000001")
_PER_MILLION = Decimal(1_000_000)


def round_usd(value: Decimal) -> Decimal:
    """The single rounding step for money: nano-USD, half-even."""
    return value.quantize(NANO, rounding=ROUND_HALF_EVEN)


def _raw_cost(
    prompt_tokens: int, completion_tokens: int, input_per_1m: Decimal, output_per_1m: Decimal
) -> Decimal:
    return (
        Decimal(prompt_tokens) * input_per_1m / _PER_MILLION
        + Decimal(completion_tokens) * output_per_1m / _PER_MILLION
    )


def cost_usd(
    prompt_tokens: int, completion_tokens: int, input_per_1m: Decimal, output_per_1m: Decimal
) -> Decimal:
    return round_usd(_raw_cost(prompt_tokens, completion_tokens, input_per_1m, output_per_1m))


def billed_usd(
    prompt_tokens: int,
    completion_tokens: int,
    input_per_1m: Decimal,
    output_per_1m: Decimal,
    markup_pct: Decimal,
) -> tuple[Decimal, Decimal]:
    """(provider_cost, billed), each rounded once from the exact cost; margin = billed - provider_cost."""
    raw = _raw_cost(prompt_tokens, completion_tokens, input_per_1m, output_per_1m)
    return round_usd(raw), round_usd(raw * (1 + markup_pct / 100))


def to_nano(value: Decimal) -> int:
    if value != round_usd(value):
        raise ValueError("to_nano needs an already-rounded nano-USD value")
    return int(value.scaleb(9))


def format_usd(value: Decimal) -> str:
    """Plain decimal string with no exponent or trailing zeros ('0' for zero)."""
    return format(value.normalize(), "f") if value else "0"
