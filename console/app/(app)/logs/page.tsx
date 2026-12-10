"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { usd } from "@/lib/format";
import type { KeyInfo, LogRow } from "@/lib/types";

const STATUSES = [
  "ok",
  "cache_hit",
  "upstream_error",
  "client_disconnected",
  "stream_aborted",
  "rejected_auth",
  "rejected_allowlist",
  "rejected_rate_limit",
  "rejected_budget",
  "rejected_invalid",
  "not_found",
];

async function getJson<T>(path: string): Promise<T> {
  const res = await fetch(`/api/admin/${path}`);
  if (res.status === 401) throw new Error("Session expired");
  if (!res.ok) throw new Error(`Backend returned ${res.status}`);
  return res.json();
}

type Page = { data: LogRow[]; next_cursor: string | null };

function Detail({ row, team, onClose }: { row: LogRow; team: string; onClose: () => void }) {
  const fields: [string, string][] = [
    ["Request id", row.id],
    ["Time", new Date(row.created_at).toLocaleString()],
    ["Key", `${team} (${row.key_fingerprint ?? "no key"})`],
    ["Requested model", row.requested_model ?? "-"],
    ["Served by", `${row.resolved_provider ?? "-"} / ${row.resolved_model ?? "-"}`],
    ["Status", row.status],
    ["Error type", row.error_type ?? "-"],
    ["Tokens in / out", `${row.prompt_tokens ?? 0} / ${row.completion_tokens ?? 0}`],
    ["Billed", `$${row.cost_usd}`],
    ["Provider cost", `$${row.provider_cost_usd}`],
    ["Cache", row.cache ?? "-"],
    ["Fallback", `${row.fallback ? "yes" : "no"} (${row.retries} retries)`],
    ["Route reason", row.route_reason ?? "-"],
    ["Stream", row.stream ? "yes" : "no"],
    ["Latency", row.latency_ms == null ? "-" : `${row.latency_ms} ms`],
    ["Upstream", row.upstream_ms == null ? "-" : `${row.upstream_ms} ms`],
  ];
  return (
    <aside
      role="dialog"
      aria-label="Request details"
      className="fixed inset-y-0 right-0 z-10 w-full max-w-md overflow-y-auto border-l border-zinc-200 bg-white p-5 shadow-xl dark:border-zinc-800 dark:bg-zinc-950"
    >
      <div className="mb-4 flex items-center justify-between">
        <h2 className="text-lg font-medium">Request details</h2>
        <button onClick={onClose} className="rounded-md px-2 py-1 text-sm hover:bg-zinc-100 dark:hover:bg-zinc-800">
          Close
        </button>
      </div>
      <dl className="space-y-3 text-sm">
        {fields.map(([k, v]) => (
          <div key={k}>
            <dt className="text-zinc-500">{k}</dt>
            <dd className="break-all tabular-nums">{v}</dd>
          </div>
        ))}
      </dl>
    </aside>
  );
}

export default function Logs() {
  const [keyId, setKeyId] = useState("");
  const [status, setStatus] = useState("");
  const [selected, setSelected] = useState<LogRow | null>(null);
  const router = useRouter();

  const keys = useQuery({ queryKey: ["keys"], queryFn: () => getJson<{ data: KeyInfo[] }>("keys") });
  const teamById = new Map((keys.data?.data ?? []).map((k) => [k.id, k.team]));

  const logs = useInfiniteQuery({
    queryKey: ["logs", keyId, status],
    initialPageParam: "",
    queryFn: ({ pageParam }) => {
      const q = new URLSearchParams({ limit: "50" });
      if (keyId) q.set("key_id", keyId);
      if (status) q.set("status", status);
      if (pageParam) q.set("cursor", pageParam);
      return getJson<Page>(`logs?${q}`);
    },
    getNextPageParam: (last) => last.next_cursor ?? undefined,
    refetchInterval: 5000,
  });

  const error = logs.error ?? keys.error;
  const expired = error?.message === "Session expired";
  useEffect(() => {
    if (expired) router.replace("/login");
  }, [expired, router]);

  const rows = logs.data?.pages.flatMap((p) => p.data) ?? [];
  const sel = "rounded-md border border-zinc-300 bg-transparent px-2 py-1.5 text-sm dark:border-zinc-700";

  return (
    <div className="space-y-4">
      <h1 className="text-2xl font-semibold">Logs</h1>
      <div className="flex flex-wrap gap-3">
        <label className="text-sm">
          <span className="mr-2 text-zinc-500">Key</span>
          <select className={sel} value={keyId} onChange={(e) => setKeyId(e.target.value)}>
            <option value="">All keys</option>
            {(keys.data?.data ?? []).map((k) => (
              <option key={k.id} value={k.id}>
                {k.team}
              </option>
            ))}
          </select>
        </label>
        <label className="text-sm">
          <span className="mr-2 text-zinc-500">Status</span>
          <select className={sel} value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">All statuses</option>
            {STATUSES.map((s) => (
              <option key={s} value={s}>
                {s}
              </option>
            ))}
          </select>
        </label>
      </div>

      {error && !expired && (
        <p role="alert" className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">
          Could not load logs: {error.message}
        </p>
      )}

      <div className="overflow-x-auto rounded-xl border border-zinc-200 dark:border-zinc-800">
        <table className="w-full text-sm">
          <thead className="text-left text-zinc-500">
            <tr>
              {["Time", "Key", "Model → provider", "Status", "Tokens", "Cost", "Cache", "Fallback", "Latency", "Route"].map((h) => (
                <th key={h} scope="col" className="whitespace-nowrap px-3 py-2 font-medium">
                  {h}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {rows.map((r) => (
              <tr key={r.id} className="border-t border-zinc-200 dark:border-zinc-800">
                <td className="whitespace-nowrap px-3 py-2">
                  <button
                    className="underline-offset-2 hover:underline"
                    onClick={() => setSelected(r)}
                    aria-label={`Details for request at ${new Date(r.created_at).toLocaleTimeString()}`}
                  >
                    {new Date(r.created_at).toLocaleString()}
                  </button>
                </td>
                <td className="px-3 py-2">{r.key_id ? (teamById.get(r.key_id) ?? r.key_fingerprint) : (r.key_fingerprint ?? "-")}</td>
                <td className="whitespace-nowrap px-3 py-2">
                  {r.requested_model ?? "-"} → {r.resolved_provider ?? "-"}
                </td>
                <td className="px-3 py-2">{r.status}</td>
                <td className="px-3 py-2 tabular-nums">
                  {r.prompt_tokens ?? 0} / {r.completion_tokens ?? 0}
                </td>
                <td className="px-3 py-2 tabular-nums">{usd(r.cost_usd)}</td>
                <td className="px-3 py-2">{r.cache ?? "-"}</td>
                <td className="px-3 py-2">{r.fallback ? "yes" : "no"}</td>
                <td className="px-3 py-2 tabular-nums">{r.latency_ms == null ? "-" : `${r.latency_ms} ms`}</td>
                <td className="px-3 py-2">{r.route_reason ?? "-"}</td>
              </tr>
            ))}
            {rows.length === 0 && (
              <tr>
                <td colSpan={10} className="px-3 py-6 text-center text-zinc-500">
                  {logs.isLoading ? "Loading..." : "No requests match."}
                </td>
              </tr>
            )}
          </tbody>
        </table>
      </div>

      {logs.hasNextPage && (
        <button
          onClick={() => logs.fetchNextPage()}
          disabled={logs.isFetchingNextPage}
          className="rounded-md border border-zinc-300 px-4 py-2 text-sm hover:bg-zinc-50 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-900"
        >
          {logs.isFetchingNextPage ? "Loading..." : "Load more"}
        </button>
      )}

      {selected && (
        <Detail
          row={selected}
          team={selected.key_id ? (teamById.get(selected.key_id) ?? "unknown key") : "no key"}
          onClose={() => setSelected(null)}
        />
      )}
    </div>
  );
}
