"use client";

import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, Cell, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import CreateKeyDialog from "@/components/CreateKeyDialog";
import PageHeader from "@/components/PageHeader";
import {
  Banner,
  BTN,
  BTN_PRIMARY,
  Card,
  CardHeader,
  IconCheck,
  IconWarn,
  IconXCircle,
  RefreshIndicator,
  Skeleton,
  useToast,
} from "@/components/ui";
import { pct, toNano, usd, usdNano } from "@/lib/format";
import type { DailyRow, KeyInfo, ProviderHealth, Usage } from "@/lib/types";

async function getJson<T>(path: string): Promise<T> {
  const res = await fetch(`/api/admin/${path}`);
  if (res.status === 401) throw new Error("Session expired");
  if (!res.ok) throw new Error(`Backend returned ${res.status}`);
  return res.json();
}

const iso = (d: Date) => d.toISOString().slice(0, 10);
// Evaluated per call so a tab left open across a UTC month boundary rolls over.
const monthStart = () => {
  const n = new Date();
  return iso(new Date(Date.UTC(n.getUTCFullYear(), n.getUTCMonth(), 1)));
};
const daysAgo30 = () => iso(new Date(Date.now() - 29 * 86_400_000));
const windowDay = (i: number) => iso(new Date(Date.now() - (29 - i) * 86_400_000));
const fmtDay = (d: string) => new Date(`${d}T00:00:00Z`).toLocaleDateString("en-US", { month: "short", day: "numeric", timeZone: "UTC" });
const fmtLong = (d: string) =>
  new Date(`${d}T00:00:00Z`).toLocaleDateString("en-US", { weekday: "short", month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });

type Range = "month" | "30d";

function Stat({ label, value, hint, loading }: { label: string; value: string; hint?: string; loading: boolean }) {
  return (
    <Card className="p-4">
      <div className="text-[12.5px] font-medium text-muted">{label}</div>
      {loading ? (
        <>
          <Skeleton className="mt-3 h-7 w-28" />
          <Skeleton className="mt-3 h-3.5 w-36" />
        </>
      ) : (
        <>
          <div className="mt-1.5 font-mono text-[24px] font-medium tabular-nums">{value}</div>
          {hint && <div className="mt-1 text-[12px] text-muted">{hint}</div>}
        </>
      )}
    </Card>
  );
}

function Gauge({ k, spent }: { k: KeyInfo; spent: number }) {
  const budget = Number(k.monthly_budget_usd);
  const raw = budget > 0 ? (spent / budget) * 100 : 0;
  const used = pct(spent, budget);
  const over = raw >= 100;
  const near = !over && raw >= 80;
  const bar = over ? "bg-danger" : near ? "bg-warning" : "bg-accent";
  const text = over ? "text-danger" : near ? "text-warning" : "text-muted";
  return (
    <div className="min-w-[190px]">
      <div className="flex items-baseline justify-between gap-3 font-mono text-[12.5px] tabular-nums">
        <span>
          {usd(spent)} <span className="text-muted">/ {usd(budget)}</span>
        </span>
        <span className={text}>{raw.toFixed(raw < 10 ? 1 : 0)}%</span>
      </div>
      <div
        role="progressbar"
        aria-label={`${k.team} budget used`}
        aria-valuenow={Math.round(used)}
        aria-valuetext={`${raw.toFixed(1)}% of monthly budget used`}
        aria-valuemin={0}
        aria-valuemax={100}
        className="mt-1.5 h-1.5 overflow-hidden rounded-full bg-surface-2"
      >
        <div className={`h-full rounded-full ${bar}`} style={{ width: `${used}%` }} />
      </div>
      {near && (
        <div className="mt-1 flex items-center gap-1 text-[12px] text-warning">
          <IconWarn size={13} /> Near limit
        </div>
      )}
      {over && (
        <div className="mt-1 flex items-center gap-1 text-[12px] text-danger">
          <IconXCircle size={13} /> Over budget · requests rejected
        </div>
      )}
    </div>
  );
}

function Models({ list }: { list: string[] }) {
  const shown = list.slice(0, 3);
  return (
    <div className="flex flex-wrap items-center gap-1">
      {shown.map((m) => (
        <span key={m} className="rounded-chip border border-border-strong px-1.5 py-0.5 font-mono text-[12px]">
          {m}
        </span>
      ))}
      {list.length > shown.length && (
        <span title={list.slice(3).join(", ")} className="rounded-chip border border-dashed border-border-strong px-1.5 py-0.5 font-mono text-[12px] text-muted">
          +{list.length - shown.length}
        </span>
      )}
    </div>
  );
}

type Tip = { active?: boolean; payload?: { payload: { day: string; billed: bigint; provider: bigint; requests: number } }[] };
function ChartTip({ active, payload }: Tip) {
  const d = active ? payload?.[0]?.payload : null;
  if (!d) return null;
  return (
    <div className="rounded-card border border-border-strong bg-surface px-3 py-2 text-[12px] shadow-[var(--shadow)]">
      <div className="mb-1 text-[13px] font-semibold">{fmtLong(d.day)}</div>
      {(
        [
          ["Billed", usdNano(d.billed)],
          ["Provider", usdNano(d.provider)],
          ["Margin", usdNano(d.billed - d.provider)],
          ["Requests", d.requests.toLocaleString()],
        ] as const
      ).map(([l, v]) => (
        <div key={l} className="flex justify-between gap-6 font-mono tabular-nums">
          <span className="text-muted">{l}</span>
          <span>{v}</span>
        </div>
      ))}
    </div>
  );
}

export default function Overview() {
  const qc = useQueryClient();
  const toast = useToast();
  const [creating, setCreating] = useState(false);
  const [range, setRange] = useState<Range>("month");
  async function toggle(k: KeyInfo) {
    const res = await fetch(`/api/admin/keys/${k.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: k.status === "active" ? "disabled" : "active" }),
    }).catch(() => null);
    if (res?.ok) toast(`${k.team} ${k.status === "active" ? "disabled" : "enabled"}`);
    else toast(`Could not update ${k.team}`, "bad");
    qc.invalidateQueries({ queryKey: ["keys"] });
  }
  const totals = useQuery({ queryKey: ["usage", monthStart()], queryFn: () => getJson<Usage>(`usage?from=${monthStart()}`) });
  const daily = useQuery({
    queryKey: ["daily"],
    queryFn: () => getJson<{ data: DailyRow[] }>(`usage/daily?from=${daysAgo30()}`),
  });
  const health = useQuery({
    queryKey: ["provider-health"],
    queryFn: () => getJson<{ window_s: number | null; data: ProviderHealth[] }>("providers/health"),
    refetchInterval: 15_000,
  });
  const keys = useQuery({ queryKey: ["keys"], queryFn: () => getJson<{ data: KeyInfo[] }>("keys") });
  const perKey = useQueries({
    queries: (keys.data?.data ?? []).map((k) => ({
      queryKey: ["usage", k.id, monthStart()],
      queryFn: () => getJson<Usage>(`usage?key_id=${k.id}&from=${monthStart()}`),
    })),
  });

  const error = totals.error ?? daily.error ?? keys.error ?? perKey.find((q) => q.error)?.error;
  const router = useRouter();
  const expired = error?.message === "Session expired";
  useEffect(() => {
    if (expired) router.replace("/login");
  }, [expired, router]);

  // Per-day rows are grouped client-side (display only; the backend values are decimal strings).
  const byDay = new Map<string, { billed: bigint; provider: bigint; requests: number }>();
  for (const d of daily.data?.data ?? []) {
    const cur = byDay.get(d.day) ?? { billed: BigInt("0"), provider: BigInt("0"), requests: 0 };
    cur.billed += toNano(d.billed_usd);
    cur.provider += toNano(d.provider_cost_usd);
    cur.requests += d.requests;
    byDay.set(d.day, cur);
  }
  // Zero-fill: every day in the window, 0 when there was no traffic.
  const chart = Array.from({ length: 30 }, (_, i) => {
    const day = windowDay(i);
    const v = byDay.get(day) ?? { billed: BigInt("0"), provider: BigInt("0"), requests: 0 };
    // `plot` only sets bar height; the tooltip and totals use the exact BigInt values.
    return { day, label: fmtDay(day), billed: v.billed, provider: v.provider, plot: Number(v.billed) / 1e9, requests: v.requests };
  });
  const total30 = chart.reduce((s, d) => s + d.billed, BigInt("0"));

  // Stat cards: this month (the existing totals query) or the last 30 days (sum of the daily query).
  let u: { requests: number; billed: bigint; provider: bigint; hits: number; rejections: number } | null = null;
  if (range === "month" && totals.data) {
    const t = totals.data;
    u = { requests: t.requests, billed: toNano(t.billed_usd), provider: toNano(t.provider_cost_usd), hits: t.cache_hits, rejections: t.rejections };
  } else if (range === "30d" && daily.data) {
    u = { requests: 0, billed: BigInt("0"), provider: BigInt("0"), hits: 0, rejections: 0 };
    for (const d of daily.data.data) {
      u.requests += d.requests;
      u.billed += toNano(d.billed_usd);
      u.provider += toNano(d.provider_cost_usd);
      u.hits += d.cache_hits;
      u.rejections += d.rejections;
    }
  }
  const loadingStats = range === "month" ? totals.isLoading : daily.isLoading;
  const hitRate = u && u.requests > 0 ? (u.hits / u.requests) * 100 : 0;
  const rejRate = u && u.requests > 0 ? (u.rejections / u.requests) * 100 : 0;
  const scope = range === "month" ? "this month (UTC)" : "last 30 days";
  const windowLabel =
    range === "month"
      ? `${fmtDay(monthStart())} – today · UTC`
      : `${fmtDay(daysAgo30())} – ${fmtDay(iso(new Date()))}, ${new Date().getUTCFullYear()} · UTC`;

  const fetching = totals.isFetching || daily.isFetching || keys.isFetching;
  const updatedAt = Math.max(totals.dataUpdatedAt, daily.dataUpdatedAt, keys.dataUpdatedAt);
  const keyList = keys.data?.data ?? [];

  return (
    <>
      <PageHeader title="Overview" status={<RefreshIndicator updatedAt={updatedAt} fetching={fetching} failed={!!error && !expired} />} />
      <div className="space-y-5 p-6">
        {error && !expired && (
          <Banner
            title="Couldn't load some data"
            action={
              <button
                className={BTN}
                onClick={() => {
                  totals.refetch();
                  daily.refetch();
                  keys.refetch();
                }}
              >
                Retry
              </button>
            }
          >
            {error.message}. Values already loaded stay visible.
          </Banner>
        )}

        <div className="flex flex-wrap items-center justify-between gap-3">
          <p className="text-[14px] text-muted">{windowLabel}</p>
          <div role="group" aria-label="Time range" className="flex rounded-input border border-border bg-surface p-0.5 text-[13px]">
            {(
              [
                ["month", "This month (UTC)"],
                ["30d", "Last 30 days"],
              ] as const
            ).map(([v, label]) => (
              <button
                key={v}
                type="button"
                aria-pressed={range === v}
                onClick={() => setRange(v)}
                className={`rounded-[5px] px-3 py-1 ${range === v ? "bg-surface-2 font-medium text-text" : "text-muted hover:text-text"}`}
              >
                {label}
              </button>
            ))}
          </div>
        </div>

        <section aria-label="Totals" className="grid grid-cols-2 gap-3 lg:grid-cols-3 xl:grid-cols-5">
          <Stat loading={loadingStats} label="Requests" value={u ? u.requests.toLocaleString() : "-"} hint={`All keys, ${scope}`} />
          <Stat loading={loadingStats} label="Billed spend (USD)" value={u ? usdNano(u.billed) : "-"} hint="Provider cost + margin" />
          <Stat loading={loadingStats} label="Margin earned (USD)" value={u ? usdNano(u.billed - u.provider) : "-"} hint={u ? `Provider cost ${usdNano(u.provider)}` : undefined} />
          <Stat loading={loadingStats} label="Cache hit rate" value={u ? `${hitRate.toFixed(1)}%` : "-"} hint={u ? `${u.hits.toLocaleString()} hits of all requests` : undefined} />
          <Stat loading={loadingStats} label="Rejections" value={u ? u.rejections.toLocaleString() : "-"} hint={u ? `${rejRate.toFixed(1)}% of requests` : undefined} />
        </section>

        <Card>
          <CardHeader title="Spend by day">
            Billed USD per day · <span className="font-mono text-text">{usdNano(total30)}</span> total
          </CardHeader>
          <div
            role="img"
            aria-label="Bar chart of billed spend per day over the last 30 days"
            className="h-64 px-2 pb-3"
          >
            {daily.isLoading ? (
              <div className="flex h-full items-end gap-1.5 px-4 pb-6">
                {Array.from({ length: 30 }, (_, i) => (
                  <Skeleton key={i} className="flex-1" />
                ))}
              </div>
            ) : (
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={chart} margin={{ top: 8, right: 8, left: 0, bottom: 0 }}>
                  <CartesianGrid vertical={false} strokeDasharray="3 3" stroke="var(--border)" />
                  <XAxis
                    dataKey="label"
                    interval={4}
                    tickLine={false}
                    axisLine={false}
                    tick={{ fontSize: 11.5, fill: "var(--muted)", fontFamily: "var(--font-mono)" }}
                  />
                  <YAxis
                    width={56}
                    tickLine={false}
                    axisLine={false}
                    tick={{ fontSize: 11.5, fill: "var(--muted)", fontFamily: "var(--font-mono)" }}
                    tickFormatter={(v) => usd(v)}
                  />
                  <Tooltip content={<ChartTip />} cursor={{ fill: "var(--surface-2)" }} />
                  <Bar dataKey="plot" radius={[3, 3, 0, 0]} isAnimationActive={false}>
                    {chart.map((d) => (
                      <Cell key={d.day} fill="var(--chart)" />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="Provider health">last {health.data?.window_s ?? 60} s · display only</CardHeader>
          <div className="p-4 pt-2">
            {health.isLoading ? (
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {[0, 1, 2, 3].map((i) => (
                  <Skeleton key={i} className="h-20" />
                ))}
              </div>
            ) : health.error ? (
              <Banner tone="warn" title="Health data unavailable" action={<button className={BTN} onClick={() => health.refetch()}>Retry</button>}>
                {health.error.message}
              </Banner>
            ) : (health.data?.data ?? []).length === 0 ? (
              <p className="py-4 text-center text-[13px] text-muted">No provider attempts recorded in this window.</p>
            ) : (
              <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
                {(health.data?.data ?? []).map((p) => (
                  <div key={p.provider} className="rounded-card border border-border bg-surface-2 p-3">
                    <div className="flex items-center justify-between">
                      <span className="font-mono text-[13px] font-medium">{p.provider}</span>
                      <span className={`badge ${p.status === "degraded" ? "badge-bad" : "badge-ok"}`}>
                        {p.status === "degraded" ? <IconXCircle size={13} /> : <IconCheck size={13} />}
                        {p.status}
                      </span>
                    </div>
                    <dl className="mt-2 grid grid-cols-3 gap-2 text-[12px] text-muted">
                      {(
                        [
                          ["Attempts", String(p.attempts)],
                          ["Errors", `${(p.error_rate * 100).toFixed(0)}%`],
                          ["p95", p.p95_ms == null ? "-" : `${p.p95_ms} ms`],
                        ] as const
                      ).map(([l, v]) => (
                        <div key={l}>
                          <dt>{l}</dt>
                          <dd className="font-mono text-[13px] tabular-nums text-text">{v}</dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                ))}
              </div>
            )}
          </div>
        </Card>

        <Card>
          <CardHeader title="Keys">
            <span className="flex items-center gap-3">
              {keys.data ? `${keyList.length} virtual keys · budgets reset monthly (UTC)` : ""}
              <button onClick={() => setCreating(true)} className={BTN_PRIMARY}>
                Create key
              </button>
            </span>
          </CardHeader>
          <div className="overflow-x-auto">
            <table className="w-full text-[13px]">
              <thead>
                <tr className="border-y border-border text-left text-[12.5px] text-muted">
                  {["Team", "Key prefix", "Allowed models", "RPM", "Cache", "Requests", "Billed", "Budget (this month)", "Cache hits", ""].map((h, i) => (
                    <th key={h || "actions"} scope="col" className={`px-3 py-2.5 font-medium whitespace-nowrap ${[3, 5, 6, 8].includes(i) ? "text-right" : ""}`}>
                      {h || <span className="sr-only">Actions</span>}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {keys.isLoading &&
                  [0, 1, 2, 3].map((i) => (
                    <tr key={i} className="border-b border-border">
                      <td colSpan={10} className="px-3 py-3">
                        <Skeleton className="h-8 w-full" />
                      </td>
                    </tr>
                  ))}
                {!keys.isLoading && keyList.length === 0 && (
                  <tr>
                    <td colSpan={10} className="px-3 py-10 text-center text-muted">
                      No virtual keys yet. Create one to get started.
                    </td>
                  </tr>
                )}
                {keyList.map((k, i) => {
                  const row = perKey[i]?.data;
                  const disabled = k.status !== "active";
                  return (
                    <tr key={k.id} className="border-b border-border last:border-0">
                      <td className="px-3 py-3 font-medium">
                        {k.team}
                        {disabled && <span className="badge badge-neutral ml-2">disabled</span>}
                      </td>
                      <td className="px-3 py-3 font-mono text-[12.5px] text-muted">{k.key_prefix}…</td>
                      <td className="px-3 py-3">
                        <Models list={k.allowlist} />
                      </td>
                      <td className="px-3 py-3 text-right font-mono tabular-nums">{k.rpm}</td>
                      <td className="px-3 py-3 font-mono text-[12.5px] whitespace-nowrap">
                        {k.cache_enabled ? (
                          <span
                            title={
                              k.cache_threshold_effective != null &&
                              Number(k.cache_threshold_effective) !== Number(k.cache_threshold ?? 0.92)
                                ? `global override (key's own: ${Number(k.cache_threshold ?? 0.92).toFixed(2)})`
                                : undefined
                            }
                          >
                            <span aria-hidden="true" className="mr-1.5 inline-block size-2 rounded-full bg-success" />
                            on
                            {k.cache_threshold_effective != null
                              ? ` · ${Number(k.cache_threshold_effective).toFixed(2)}`
                              : k.cache_threshold
                                ? ` · ${Number(k.cache_threshold).toFixed(2)}`
                                : ""}
                            {k.cache_threshold_effective != null &&
                              Number(k.cache_threshold_effective) !== Number(k.cache_threshold ?? 0.92) && (
                                <span className="ml-1 text-muted">
                                  <span aria-hidden="true">*</span>
                                  <span className="sr-only">(global override)</span>
                                </span>
                              )}
                          </span>
                        ) : (
                          <span className="text-muted">
                            <span aria-hidden="true" className="mr-1.5 inline-block size-2 rounded-full border border-muted" />
                            off
                          </span>
                        )}
                      </td>
                      <td className="px-3 py-3 text-right font-mono tabular-nums">{row ? row.requests.toLocaleString() : "-"}</td>
                      <td className="px-3 py-3 text-right font-mono tabular-nums">{row ? usd(row.billed_usd) : "-"}</td>
                      <td className="px-3 py-3">
                        <Gauge k={k} spent={Number(k.spent_month_usd)} />
                      </td>
                      <td className="px-3 py-3 text-right font-mono tabular-nums">{row && row.cache_hits > 0 ? row.cache_hits.toLocaleString() : "–"}</td>
                      <td className="px-3 py-3 text-right">
                        <button
                          onClick={() => toggle(k)}
                          aria-label={`${k.status === "active" ? "Disable" : "Enable"} key for ${k.team}`}
                          className={BTN}
                        >
                          {k.status === "active" ? "Disable" : "Enable"}
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        </Card>
      </div>
      {creating && <CreateKeyDialog onClose={() => setCreating(false)} />}
    </>
  );
}
