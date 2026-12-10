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
};
