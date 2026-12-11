"use client";

import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Bar, BarChart, CartesianGrid, ResponsiveContainer, Tooltip, XAxis, YAxis } from "recharts";
import CreateKeyDialog from "@/components/CreateKeyDialog";
import { pct, usd } from "@/lib/format";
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

function Card({ label, value, hint }: { label: string; value: string; hint?: string }) {
  return (
    <div className="rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
      <div className="text-sm text-zinc-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold tabular-nums">{value}</div>
      {hint && <div className="mt-1 text-xs text-zinc-500">{hint}</div>}
    </div>
  );
}

function Gauge({ k }: { k: KeyInfo }) {
  const spent = Number(k.spent_month_usd);
  const budget = Number(k.monthly_budget_usd);
  const used = pct(spent, budget);
  const tone = used >= 90 ? "bg-red-600" : used >= 70 ? "bg-amber-500" : "bg-emerald-600";
  return (
    <div className="rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
      <div className="flex items-baseline justify-between">
        <span className="font-medium">{k.team}</span>
        <span className="text-sm tabular-nums">{used.toFixed(used < 10 ? 1 : 0)}% used</span>
      </div>
      <div
        role="progressbar"
        aria-label={`${k.team} budget used`}
        aria-valuenow={Math.round(used)}
        aria-valuetext={`${used.toFixed(1)}% of monthly budget used`}
        aria-valuemin={0}
        aria-valuemax={100}
        className="mt-2 h-2 overflow-hidden rounded-full bg-zinc-200 dark:bg-zinc-800"
      >
        <div className={`h-full ${tone}`} style={{ width: `${used}%` }} />
      </div>
      <div className="mt-2 text-xs text-zinc-500 tabular-nums">
        {usd(spent)} of {usd(budget)} · {usd(k.remaining_usd)} left
      </div>
    </div>
  );
}

export default function Overview() {
  const qc = useQueryClient();
  const [creating, setCreating] = useState(false);
  const [toggleError, setToggleError] = useState("");
  async function toggle(k: KeyInfo) {
    setToggleError("");
    const res = await fetch(`/api/admin/keys/${k.id}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ status: k.status === "active" ? "disabled" : "active" }),
    }).catch(() => null);
    if (!res?.ok) setToggleError(`Could not update ${k.team}`);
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
  const u = totals.data;
  const hitRate = u && u.requests > 0 ? (u.cache_hits / u.requests) * 100 : 0;
  const spendByDay = new Map<string, number>();
  for (const d of daily.data?.data ?? []) spendByDay.set(d.day, (spendByDay.get(d.day) ?? 0) + Number(d.billed_usd));
  // Zero-fill: every day in the window, 0 when there was no traffic.
  const chart = Array.from({ length: 30 }, (_, i) => {
    const day = windowDay(i);
    return { day: day.slice(5), spend: spendByDay.get(day) ?? 0 };
  });

  return (
    <div className="space-y-8">
      <h1 className="text-2xl font-semibold">Overview</h1>
      {error && (
        <p role="alert" className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">
          Could not load data: {error.message}
        </p>
      )}

      <section aria-label="Totals this month" className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Card label="Requests" value={u ? u.requests.toLocaleString() : "-"} hint="this month (UTC)" />
        <Card label="Spend" value={u ? usd(u.billed_usd) : "-"} hint="billed to tenants" />
        <Card label="Cache hit rate" value={u ? `${hitRate.toFixed(1)}%` : "-"} hint={u ? `${u.cache_hits} hits of all requests` : undefined} />
        <Card label="Rejections" value={u ? u.rejections.toLocaleString() : "-"} hint="rate limit, budget, invalid" />
      </section>

      <section aria-label="Budgets">
        <h2 className="mb-3 text-lg font-medium">Monthly budgets</h2>
        {keys.isLoading ? (
          <p className="text-sm text-zinc-500">Loading...</p>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
            {(keys.data?.data ?? []).map((k) => (
              <Gauge key={k.id} k={k} />
            ))}
          </div>
        )}
      </section>

      <section aria-label="Provider health">
        <h2 className="mb-3 text-lg font-medium">
          Provider health <span className="text-sm font-normal text-zinc-500">(last {health.data?.window_s ?? 60} s)</span>
        </h2>
        {health.error ? (
          <p className="text-sm text-zinc-500">Health data unavailable.</p>
        ) : (
          <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {(health.data?.data ?? []).map((p) => (
              <div key={p.provider} className="rounded-xl border border-zinc-200 p-4 dark:border-zinc-800">
                <div className="flex items-center justify-between">
                  <span className="font-medium">{p.provider}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-xs ${
                      p.status === "degraded"
                        ? "bg-red-100 text-red-800 dark:bg-red-950 dark:text-red-300"
                        : "bg-emerald-100 text-emerald-800 dark:bg-emerald-950 dark:text-emerald-300"
                    }`}
                  >
                    {p.status}
                  </span>
                </div>
                <dl className="mt-2 grid grid-cols-3 gap-2 text-xs text-zinc-500 tabular-nums">
                  <div>
                    <dt>Attempts</dt>
                    <dd className="text-sm text-zinc-900 dark:text-zinc-100">{p.attempts}</dd>
                  </div>
                  <div>
                    <dt>Errors</dt>
                    <dd className="text-sm text-zinc-900 dark:text-zinc-100">{(p.error_rate * 100).toFixed(0)}%</dd>
                  </div>
                  <div>
                    <dt>p95</dt>
                    <dd className="text-sm text-zinc-900 dark:text-zinc-100">{p.p95_ms == null ? "-" : `${p.p95_ms} ms`}</dd>
                  </div>
                </dl>
              </div>
            ))}
          </div>
        )}
      </section>

      <section aria-label="Spend by day">
        <h2 className="mb-3 text-lg font-medium">Spend by day (last 30 days)</h2>
        <div role="img" aria-label="Bar chart of billed spend per day over the last 30 days" className="h-64 rounded-xl border border-zinc-200 p-3 dark:border-zinc-800">
          {daily.isLoading ? (
            <p className="p-4 text-sm text-zinc-500">Loading...</p>
          ) : (
            <ResponsiveContainer width="100%" height="100%">
              <BarChart data={chart}>
                <CartesianGrid strokeDasharray="3 3" strokeOpacity={0.3} />
                <XAxis dataKey="day" tick={{ fontSize: 12 }} />
                <YAxis tick={{ fontSize: 12 }} width={64} tickFormatter={(v) => usd(v)} />
                <Tooltip formatter={(v) => [usd(Number(v)), "Spend"]} />
                <Bar dataKey="spend" fill="#2563eb" radius={[3, 3, 0, 0]} />
              </BarChart>
            </ResponsiveContainer>
          )}
        </div>
      </section>

      <section aria-label="Usage by key">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-lg font-medium">Usage by key (this month)</h2>
          <button
            onClick={() => setCreating(true)}
            className="rounded-md bg-zinc-900 px-3 py-1.5 text-sm text-white dark:bg-zinc-100 dark:text-zinc-900"
          >
            Create key
          </button>
        </div>
        {toggleError && (
          <p role="alert" className="mb-2 text-sm text-red-600">
            {toggleError}
          </p>
        )}
        <div className="overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-800">
          <table className="w-full text-sm">
            <thead className="text-left text-zinc-500">
              <tr>
                {["Team", "Status", "Requests", "Tokens in / out", "Spend", "Cache hits", "Rejections", ""].map((h, i) => (
                  <th key={h} scope="col" className={`px-3 py-2 font-medium ${i >= 2 ? "text-right" : ""}`}>
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {(keys.data?.data ?? []).map((k, i) => {
                const row = perKey[i]?.data;
                return (
                  <tr key={k.id} className="border-t border-zinc-200 dark:border-zinc-800">
                    <td className="px-3 py-2 font-medium">{k.team}</td>
                    <td className="px-3 py-2">{k.status}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{row ? row.requests.toLocaleString() : "-"}</td>
                    <td className="px-3 py-2 text-right tabular-nums">
                      {row ? `${row.prompt_tokens.toLocaleString()} / ${row.completion_tokens.toLocaleString()}` : "-"}
                    </td>
                    <td className="px-3 py-2 text-right tabular-nums">{row ? usd(row.billed_usd) : "-"}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{row ? row.cache_hits : "-"}</td>
                    <td className="px-3 py-2 text-right tabular-nums">{row ? row.rejections : "-"}</td>
                    <td className="px-3 py-2 text-right">
                      <button
                        onClick={() => toggle(k)}
                        aria-label={`${k.status === "active" ? "Disable" : "Enable"} key for ${k.team}`}
                        className="rounded-md border border-zinc-300 px-2 py-1 text-xs hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-900"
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
      </section>
      {creating && <CreateKeyDialog onClose={() => setCreating(false)} />}
    </div>
  );
}
