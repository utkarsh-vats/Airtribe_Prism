export function usd(value: string | number): string {
  const n = Number(value);
  if (!Number.isFinite(n)) return "-";
  const digits = n !== 0 && Math.abs(n) < 0.01 ? 6 : 2;
  return `$${n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

// Exact money for display sums: decimal strings -> integer nano-USD (BigInt), no floats.
export function toNano(value: string | number): bigint {
  const [whole, frac = ""] = String(value).split(".");
  const neg = whole.startsWith("-");
  const n = BigInt(whole.replace("-", "") || "0") * BigInt("1000000000") + BigInt((frac + "000000000").slice(0, 9));
  return neg ? -n : n;
}

export function usdNano(n: bigint): string {
  const neg = n < BigInt("0");
  const a = neg ? -n : n;
  // Same display rule as usd(): 2 dp normally, 6 dp for non-zero amounts under one cent.
  const digits = a !== BigInt("0") && a < BigInt("10000000") ? 6 : 2;
  const unit = BigInt("10") ** BigInt(9 - digits);
  const scaled = (a + unit / BigInt("2")) / unit; // round half up to `digits` decimals
  const s = scaled.toString().padStart(digits + 1, "0");
  const whole = s.slice(0, s.length - digits).replace(/\B(?=(\d{3})+(?!\d))/g, ",");
  return `${neg ? "-" : ""}$${whole}.${s.slice(s.length - digits)}`;
}

export function pct(part: number, whole: number): number {
  return whole > 0 ? Math.min(100, (part / whole) * 100) : 0;
}
