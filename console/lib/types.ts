// Money fields are decimal strings from the backend; they are only parsed for display.
export type Usage = {
  requests: number;
  prompt_tokens: number;
  completion_tokens: number;
  cost_usd: string;
  billed_usd: string;
  provider_cost_usd: string;
  margin_usd: string;
  cache_hits: number;
  rejections: number;
};

export type DailyRow = Usage & { day: string };

export type KeyInfo = {
  id: string;
  key_prefix: string;
  team: string;
  status: string;
  monthly_budget_usd: string;
  spent_month_usd: string;
  remaining_usd: string;
  rpm: number;
  allowlist: string[];
  cache_enabled: boolean;
  cache_threshold?: string | null;
  cache_threshold_effective?: string;
};

export type ProviderHealth = {
  provider: string;
  attempts: number;
  error_rate: number;
  p95_ms: number | null;
  status: "healthy" | "degraded";
};

export type LogRow = {
  id: string;
  key_id: string | null;
  key_fingerprint: string | null;
  requested_model: string | null;
  resolved_provider: string | null;
  resolved_model: string | null;
  status: string;
  prompt_tokens: number | null;
  completion_tokens: number | null;
  cost_usd: string;
  provider_cost_usd: string;
  cache: string | null;
  fallback: boolean;
  retries: number;
  route_reason: string | null;
  escalated?: boolean;
  stream: boolean;
  latency_ms: number | null;
  upstream_ms: number | null;
  error_type: string | null;
  created_at: string;
};
