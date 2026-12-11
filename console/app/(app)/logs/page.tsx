"use client";

import { useInfiniteQuery, useQuery } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useCallback, useEffect, useRef, useState } from "react";
import PageHeader from "@/components/PageHeader";
import {
  Banner,
  BTN,
  Card,
  CopyButton,
  duration,
  IconChevronDown,
  IconClose,
  IconLock,
  RefreshIndicator,
  Age,
  Skeleton,
  StatusBadge,
} from "@/components/ui";
import { toNano, usd, usdNano } from "@/lib/format";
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

const SELECT =
  "w-full appearance-none rounded-input border border-border-strong bg-bg py-2 pr-8 pl-3 text-[13px] text-text";

function Filter({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <label className="block">
      <span className="mb-1.5 block text-[12.5px] text-muted">{label}</span>
      <span className="relative block">
        {children}
        <IconChevronDown size={14} className="pointer-events-none absolute top-1/2 right-2.5 -translate-y-1/2 text-muted" />
      </span>
    </label>
  );
}

function tierOf(r: LogRow): string | null {
  const m = r.route_reason?.match(/^(fast|smart)\b/);
  return m ? m[1] : null;
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="border-t border-border px-5 py-4 first:border-t-0">
      <h3 className="overline mb-3">{title}</h3>
      <dl className="space-y-2.5 text-[13px]">{children}</dl>
    </section>
  );
}
function Row({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="grid grid-cols-[130px_1fr] gap-3">
      <dt className="text-muted">{k}</dt>
      <dd className="min-w-0 font-mono break-words tabular-nums">{children}</dd>
    </div>
  );
}

function Detail({ row, team, onClose }: { row: LogRow; team: string; onClose: () => void }) {
  const ref = useRef<HTMLElement>(null);
  useEffect(() => {
    const prev = document.activeElement as HTMLElement | null;
    ref.current?.focus();
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => {
      window.removeEventListener("keydown", h);
      prev?.focus?.();
    };
  }, [onClose]);

  const total = (row.prompt_tokens ?? 0) + (row.completion_tokens ?? 0);
  const overhead = row.latency_ms != null && row.upstream_ms != null ? Math.max(0, row.latency_ms - row.upstream_ms) : null;
  const upShare = row.latency_ms && row.upstream_ms != null ? Math.min(100, (row.upstream_ms / row.latency_ms) * 100) : 0;
  return (
    <>
      <div className="fixed inset-0 z-30 bg-[var(--scrim)]" onClick={onClose} aria-hidden="true" />
      <aside
        ref={ref}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label="Request details"
        className="fixed inset-y-0 right-0 z-40 flex w-full max-w-[460px] flex-col border-l border-border bg-surface shadow-[var(--shadow)] outline-none"
      >
        <div className="border-b border-border px-5 py-4">
          <div className="flex items-center gap-3">
            <h2 className="text-[16px] font-semibold">Request</h2>
            <StatusBadge status={row.status} />
            <button onClick={onClose} aria-label="Close details" className="ml-auto inline-flex size-8 items-center justify-center rounded-input text-muted hover:bg-surface-2 hover:text-text">
              <IconClose />
            </button>
          </div>
          <div className="mt-2 flex items-center gap-2">
            <code className="min-w-0 font-mono text-[12.5px] break-all">{row.id}</code>
            <CopyButton value={row.id} label="Copy request id" toast="Request id copied" />
          </div>
        </div>
        <div className="flex-1 overflow-y-auto">
          <Section title="Request">
            <Row k="Logged">{new Date(row.created_at).toISOString().replace("T", " ").replace("Z", " UTC")}</Row>
            <Row k="Key">
              {team} <span className="text-muted">({row.key_fingerprint ?? "no key"})</span>
            </Row>
            <Row k="Requested model">{row.requested_model ?? "-"}</Row>
            <Row k="Resolved">
              {row.resolved_provider ?? "-"} / {row.resolved_model ?? "-"}
            </Row>
            <Row k="Stream">{row.stream ? "yes" : "no"}</Row>
          </Section>
          <Section title="Routing">
            <Row k="Route">{tierOf(row) ?? "-"}</Row>
            <Row k="Cache">{row.cache ?? "-"}</Row>
            <Row k="Fallback">{row.fallback ? "true" : "false"}</Row>
            <Row k="Retries">{row.retries}</Row>
            {row.escalated && <Row k="Escalated">true</Row>}
            <div>
              <dt className="mb-1.5 text-muted">Route reason</dt>
              <dd className="rounded-input border border-border-strong bg-bg px-3 py-2 font-mono text-[12.5px] break-words">{row.route_reason ?? "None"}</dd>
            </div>
          </Section>
          <Section title="Usage & cost">
            <Row k="Tokens">
              {(row.prompt_tokens ?? 0).toLocaleString()} in · {(row.completion_tokens ?? 0).toLocaleString()} out ·{" "}
              <span className="text-muted">{total.toLocaleString()} total</span>
            </Row>
            <Row k="Billed">{usd(row.cost_usd)}</Row>
            <Row k="Provider cost">{usd(row.provider_cost_usd)}</Row>
            <Row k="Margin">{usdNano(toNano(row.cost_usd) - toNano(row.provider_cost_usd))}</Row>
          </Section>
          <Section title="Timing">
            <Row k="Latency">{duration(row.latency_ms)}</Row>
            <Row k="Upstream latency">{duration(row.upstream_ms)}</Row>
            <Row k="Gateway overhead">{overhead == null ? "-" : duration(overhead)}</Row>
            {overhead != null && (
              <div>
                <div
                  role="img"
                  aria-label={`Upstream ${duration(row.upstream_ms)}, gateway overhead ${duration(overhead)}`}
                  className="flex h-2 overflow-hidden rounded-full bg-surface-2"
                >
                  <div className="h-full bg-chart" style={{ width: `${upShare}%` }} />
                  <div className="h-full bg-info" style={{ width: `${100 - upShare}%`, minWidth: overhead > 0 ? 3 : 0 }} />
                </div>
                <div className="mt-2 flex gap-4 text-[12px] text-muted">
                  <span className="flex items-center gap-1.5">
                    <span aria-hidden="true" className="size-2 rounded-[2px] bg-chart" /> Upstream
                  </span>
                  <span className="flex items-center gap-1.5">
                    <span aria-hidden="true" className="size-2 rounded-[2px] bg-info" /> Gateway
                  </span>
                </div>
              </div>
            )}
          </Section>
          <Section title="Error">
            <Row k="Type">{row.error_type ?? "None"}</Row>
          </Section>
        </div>
        <div className="flex items-center gap-2 border-t border-border px-5 py-3 text-[12px] text-muted">
          <IconLock size={14} /> Prompt text and full keys are never logged or shown here.
        </div>
      </aside>
    </>
  );
}

export default function Logs() {
  const [keyId, setKeyId] = useState("");
  const [status, setStatus] = useState("");
  const [model, setModel] = useState("");
  const [live, setLive] = useState(true);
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
    refetchInterval: live ? 5000 : false,
  });

  const error = logs.error ?? keys.error;
  const expired = error?.message === "Session expired";
  useEffect(() => {
    if (expired) router.replace("/login");
  }, [expired, router]);

  const loaded = logs.data?.pages.flatMap((p) => p.data) ?? [];
  const models = [...new Set(loaded.map((r) => r.requested_model).filter((m): m is string => !!m))].sort();
  const rows = model ? loaded.filter((r) => r.requested_model === model) : loaded;
  const filtered = !!(keyId || status || model);
  const clear = () => {
    setKeyId("");
    setStatus("");
    setModel("");
  };
  const teamOf = (r: LogRow) => (r.key_id ? (teamById.get(r.key_id) ?? r.key_fingerprint) : (r.key_fingerprint ?? "unknown key"));

  const closeDetail = useCallback(() => setSelected(null), []);

  return (
    <>
      <PageHeader
        title="Logs"
        status={<RefreshIndicator updatedAt={logs.dataUpdatedAt} fetching={logs.isFetching && !logs.isFetchingNextPage} failed={!!error && !expired} paused={!live} />}
      />
      <div className="space-y-4 p-6">
        <Card className="p-4">
          <div className="flex flex-wrap items-end gap-4">
            <div className="w-48">
              <Filter label="Key">
                <select className={SELECT} value={keyId} onChange={(e) => setKeyId(e.target.value)}>
                  <option value="">All teams</option>
                  {(keys.data?.data ?? []).map((k) => (
                    <option key={k.id} value={k.id}>
                      {k.team}
                    </option>
                  ))}
                </select>
              </Filter>
            </div>
            <div className="w-56">
              <Filter label="Status">
                <select className={SELECT} value={status} onChange={(e) => setStatus(e.target.value)}>
                  <option value="">All statuses</option>
                  {STATUSES.map((s) => (
                    <option key={s} value={s}>
                      {s}
                    </option>
                  ))}
                </select>
              </Filter>
            </div>
            <div className="w-48">
              <Filter label="Model / alias (loaded rows)">
                <select className={SELECT} value={model} onChange={(e) => setModel(e.target.value)}>
                  <option value="">All models</option>
                  {models.map((m) => (
                    <option key={m} value={m}>
                      {m}
                    </option>
                  ))}
                </select>
              </Filter>
            </div>
            <label className="flex items-center gap-2.5 pb-2 text-[13px]">
              <button
                type="button"
                role="switch"
                aria-checked={live}
                aria-label="Live"
                onClick={() => setLive((v) => !v)}
                className={`relative h-5 w-9 rounded-full border border-border-strong ${live ? "bg-accent" : "bg-surface-2"}`}
              >
                <span className={`absolute top-0.5 size-3.5 rounded-full ${live ? "left-[18px] bg-accent-ink" : "left-0.5 bg-muted"}`} />
              </button>
              <span className="font-medium">Live</span>
              <span className="text-muted">polls every 5 s</span>
            </label>
            {filtered && (
              <button className={`${BTN} ml-auto`} onClick={clear}>
                Clear filters
              </button>
            )}
          </div>
        </Card>

        {error && !expired && (
          <Banner
            title="Couldn't load logs"
            action={
              <button className={BTN} onClick={() => logs.refetch()}>
                Retry
              </button>
            }
          >
            {error.message}. {live ? "Live polling keeps retrying; " : ""}rows already loaded stay visible below.
          </Banner>
        )}

        <Card className="overflow-hidden">
          <div className="overflow-x-auto">
            <table className="w-full text-[12.5px]">
              <thead>
                <tr className="border-b border-border bg-surface-2 text-left text-muted">
                  {["Time", "Team", "Requested → served by", "Status", "Tokens in / out", "Billed", "Cache", "Fallback", "Retries", "Latency", "Route"].map((h, i) => (
                    <th key={h} scope="col" className={`px-2.5 py-2 font-medium whitespace-nowrap ${[4, 5, 8, 9].includes(i) ? "text-right" : ""}`}>
                      {h}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {logs.isLoading &&
                  Array.from({ length: 8 }, (_, i) => (
                    <tr key={i} className="border-b border-border">
                      <td colSpan={11} className="px-2.5 py-2">
                        <Skeleton className="h-5 w-full" />
                      </td>
                    </tr>
                  ))}
                {rows.map((r) => (
                  <tr
                    key={r.id}
                    onClick={() => setSelected(r)}
                    className="cursor-pointer border-b border-border last:border-0 hover:bg-surface-2"
                  >
                    <td className="px-2.5 py-[7px] whitespace-nowrap text-muted">
                      <button
                        className="font-mono underline-offset-2 hover:underline"
                        onClick={(e) => {
                          e.stopPropagation();
                          setSelected(r);
                        }}
                        title={new Date(r.created_at).toLocaleString()}
                        aria-label={`Details for request at ${new Date(r.created_at).toLocaleTimeString()}`}
                      >
                        <Age at={r.created_at} />
                      </button>
                    </td>
                    <td className={`px-2.5 py-[7px] ${r.key_id ? "" : "text-muted"}`}>{teamOf(r)}</td>
                    <td className="px-2.5 py-[7px] font-mono whitespace-nowrap">
                      {r.requested_model ?? "-"} <span className="text-muted">→ {r.resolved_provider ? `${r.resolved_provider}/${r.resolved_model ?? "-"}` : "—"}</span>
                    </td>
                    <td className="px-2.5 py-[7px]">
                      <StatusBadge status={r.status} />
                    </td>
                    <td className="px-2.5 py-[7px] text-right font-mono tabular-nums">
                      {r.prompt_tokens == null && r.completion_tokens == null ? "—" : `${(r.prompt_tokens ?? 0).toLocaleString()} / ${r.completion_tokens == null ? "—" : r.completion_tokens.toLocaleString()}`}
                    </td>
                    <td className="px-2.5 py-[7px] text-right font-mono tabular-nums">{usd(r.cost_usd)}</td>
                    <td className={`px-2.5 py-[7px] font-mono ${r.cache === "hit" ? "text-accent" : "text-muted"}`}>{r.cache ?? "-"}</td>
                    <td className="px-2.5 py-[7px] font-mono">{r.fallback ? "yes" : "no"}</td>
                    <td className="px-2.5 py-[7px] text-right font-mono tabular-nums">{r.retries}</td>
                    <td className="px-2.5 py-[7px] text-right font-mono whitespace-nowrap tabular-nums">{duration(r.latency_ms)}</td>
                    <td className="px-2.5 py-[7px] font-mono whitespace-nowrap">
                      {tierOf(r) ?? "—"}
                      {r.escalated && <span className="badge badge-warn ml-1.5">escalated</span>}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          {!logs.isLoading && !error && rows.length === 0 && (
            <div className="flex flex-col items-center gap-2 px-4 py-14 text-center">
              <p className="text-[14px] font-semibold">{filtered ? "No requests match these filters" : "No requests yet"}</p>
              <p className="text-[13px] text-muted">
                {filtered ? "Try another team or status, or clear the filters." : "Requests appear here as soon as the gateway serves them."}
              </p>
              {filtered && (
                <button className={`${BTN} mt-2`} onClick={clear}>
                  Clear filters
                </button>
              )}
            </div>
          )}
          {loaded.length > 0 && (
            <div className="flex items-center justify-center gap-4 border-t border-border px-4 py-3">
              {logs.hasNextPage && (
                <button onClick={() => logs.fetchNextPage()} disabled={logs.isFetchingNextPage} className={BTN}>
                  {logs.isFetchingNextPage ? "Loading..." : "Load more"}
                </button>
              )}
              <span className="text-[12.5px] text-muted">
                Showing {rows.length} {model ? `of ${loaded.length} loaded ` : ""}newest
              </span>
            </div>
          )}
        </Card>
      </div>

      {selected && <Detail row={selected} team={selected.key_id ? (teamById.get(selected.key_id) ?? "unknown key") : "no key"} onClose={closeDetail} />}
    </>
  );
}
