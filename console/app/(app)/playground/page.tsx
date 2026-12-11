"use client";

import { useEffect, useRef, useState } from "react";
import PageHeader from "@/components/PageHeader";
import { usePlaygroundKey } from "@/components/PlaygroundKey";
import {
  Banner,
  BTN,
  BTN_PRIMARY,
  Card,
  CardHeader,
  CopyButton,
  duration,
  FIELD,
  IconBolt,
  IconChevronDown,
  IconChevronRight,
  IconEye,
  IconEyeOff,
  IconLock,
  IconRepeat,
  IconSend,
  IconStop,
  StatusBadge,
} from "@/components/ui";

const GATEWAY = (process.env.NEXT_PUBLIC_GATEWAY_URL ?? "http://127.0.0.1:8080").replace(/\/$/, "");

const DESCRIPTIONS: Record<string, string> = {
  fast: "quick & low cost",
  smart: "higher quality",
  auto: "routes fast ⇄ smart",
  live: "real-time",
  hermes: "quick answers",
  daedalus: "code",
  thoth: "writing",
  athena: "reasoning",
  argus: "images",
};

type Usage = { prompt_tokens?: number; completion_tokens?: number };
type Result = { status: number; headers: Map<string, string>; ms: number | null; ttft: number | null; usage: Usage | null };
type Failure = { code: string; message: string };
type Recent = { id: number; alias: string; prompt: string; status: string; cache: string; ms: number | null; at: number };

const KEY_ERRORS: Record<string, (alias: string) => string> = {
  budget_exceeded: () => "This key has used its monthly budget.",
  rate_limit_exceeded: () => "This key hit its requests-per-minute limit. Send unlocks when the countdown ends.",
  model_not_allowed: (a) => `${a} isn't on this key's allowed list.`,
  authentication_error: () => "The virtual key is missing or not recognised.",
  upstream_error: () => "The provider failed and no backup could serve it.",
};

function statusFor(http: number, streamErr: boolean, cache: string): string {
  if (streamErr) return "stream_aborted";
  if (http >= 200 && http < 300) return cache === "hit" ? "cache_hit" : "ok";
  if (http === 401) return "rejected_auth";
  if (http === 402) return "rejected_budget";
  if (http === 403) return "rejected_allowlist";
  if (http === 404) return "not_found";
  if (http === 429) return "rejected_rate_limit";
  if (http >= 400 && http < 500) return "rejected_invalid";
  return "upstream_error";
}

function AliasPicker({ aliases, value, onChange }: { aliases: string[]; value: string; onChange: (a: string) => void }) {
  const [open, setOpen] = useState(false);
  const [active, setActive] = useState(0);
  const root = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const h = (e: MouseEvent) => !root.current?.contains(e.target as Node) && setOpen(false);
    window.addEventListener("mousedown", h);
    return () => window.removeEventListener("mousedown", h);
  }, [open]);
  const disabled = aliases.length === 0;

  function onKey(e: React.KeyboardEvent) {
    if (disabled) return;
    if (e.key === "Tab") setOpen(false);
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (!open) {
        setActive(Math.max(0, aliases.indexOf(value)));
        setOpen(true);
      } else {
        setActive((i) => (i + (e.key === "ArrowDown" ? 1 : -1) + aliases.length) % aliases.length);
      }
    } else if (e.key === "Enter" && open) {
      e.preventDefault();
      e.stopPropagation();
      onChange(aliases[active]);
      setOpen(false);
    } else if (e.key === "Escape" && open) {
      e.stopPropagation();
      setOpen(false);
    }
  }

  return (
    <div ref={root} className="relative" onKeyDown={onKey}>
      <button
        type="button"
        role="combobox"
        aria-haspopup="listbox"
        aria-expanded={open}
        aria-controls={open ? "alias-list" : undefined}
        aria-activedescendant={open ? `alias-opt-${active}` : undefined}
        aria-label="Model alias"
        disabled={disabled}
        onClick={() => {
          setActive(Math.max(0, aliases.indexOf(value)));
          setOpen((o) => !o);
        }}
        className={`${FIELD} flex items-center gap-3 text-left disabled:opacity-60`}
      >
        {disabled ? (
          <span className="text-muted">Load models first</span>
        ) : (
          <>
            <span className="font-mono font-medium">{value}</span>
            <span className="text-muted">{DESCRIPTIONS[value] ?? ""}</span>
          </>
        )}
        <IconChevronDown size={16} className="ml-auto text-muted" />
      </button>
      {open && (
        <ul
          id="alias-list"
          role="listbox"
          aria-label="Model aliases"
          className="absolute z-20 mt-1 max-h-72 w-full overflow-y-auto rounded-card border border-border-strong bg-surface p-1 shadow-[var(--shadow)]"
        >
          {aliases.map((a, i) => (
            <li
              key={a}
              id={`alias-opt-${i}`}
              role="option"
              aria-selected={a === value}
              onMouseEnter={() => setActive(i)}
              onClick={() => {
                onChange(a);
                setOpen(false);
              }}
              className={`flex cursor-pointer items-center gap-3 rounded-input px-3 py-2 ${i === active ? "bg-surface-2" : ""}`}
            >
              <span className={`font-mono ${a === value ? "text-accent" : ""}`}>{a}</span>
              <span className="text-[13px] text-muted">{DESCRIPTIONS[a] ?? ""}</span>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// The virtual key lives only in React state: never localStorage, cookies or the URL.
export default function Playground() {
  const handoff = usePlaygroundKey();
  const [now, setNow] = useState(0);
  // Mounts fresh after "Use in Playground", so the handed-over key seeds the state.
  const [apiKey, setApiKey] = useState(() => handoff.key ?? "");
  const [showKey, setShowKey] = useState(false);
  const [aliases, setAliases] = useState<string[]>([]);
  const [alias, setAlias] = useState("");
  const [system, setSystem] = useState("");
  const [showSystem, setShowSystem] = useState(false);
  const [prompt, setPrompt] = useState("");
  const [temperature, setTemperature] = useState<number | null>(null); // not sent until touched
  const [stream, setStream] = useState(true);
  const [output, setOutput] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [failure, setFailure] = useState<Failure | null>(null);
  const [running, setRunning] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const [lockUntil, setLockUntil] = useState(0);
  const [recent, setRecent] = useState<Recent[]>([]);
  const [compare, setCompare] = useState<{ before: number; ago: number } | null>(null);
  const [currentStatus, setCurrentStatus] = useState("");
  const abort = useRef<AbortController | null>(null);
  const seq = useRef(0);

  async function loadModels(k: string = apiKey) {
    setError("");
    try {
      const res = await fetch(`${GATEWAY}/v1/models`, { headers: { Authorization: `Bearer ${k}` } });
      if (!res.ok) throw new Error(`Gateway returned ${res.status}`);
      const body = (await res.json()) as { data: { id: string }[] };
      const ids = body.data.map((m) => m.id);
      setAliases(ids);
      setAlias((a) => (ids.includes(a) ? a : (ids[0] ?? "")));
    } catch (e) {
      setAliases([]);
      setError(e instanceof Error ? e.message : "Could not load models");
    }
  }

  // A key handed over from "Create key": take it once from memory, then clear the handoff.
  useEffect(() => {
    if (!handoff.key) return;
    const k = handoff.key;
    handoff.setKey(null);
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one-shot fetch of the handed-over key
    void loadModels(k);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [handoff.key]);

  // Abort an in-flight request when leaving the page.
  useEffect(() => () => abort.current?.abort(), []);

  // Live elapsed timer while a request is in flight.
  useEffect(() => {
    if (!running) return;
    const t0 = performance.now();
    const id = setInterval(() => setElapsed(Math.round(performance.now() - t0)), 50);
    return () => clearInterval(id);
  }, [running]);

  // Tick only while a rate-limit countdown is running.
  useEffect(() => {
    if (lockUntil <= Date.now()) return;
    const id = setInterval(() => {
      setNow(Date.now());
      if (Date.now() >= lockUntil) clearInterval(id);
    }, 500);
    return () => clearInterval(id);
  }, [lockUntil]);

  const locked = lockUntil > now;
  const canSend = !!apiKey && !!alias && !!prompt.trim() && !running && !locked;

  async function send() {
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    setOutput("");
    setError("");
    setFailure(null);
    setResult(null);
    setCompare(null);
    setCurrentStatus("");
    setElapsed(0);
    setRunning(true);
    const t0 = performance.now();
    let httpStatus = 0;
    let cache = "miss";
    let streamErr = false;
    let ttft: number | null = null;
    let usage: Usage | null = null;
    let headers = new Map<string, string>();
    const record = (status: string) => {
      const ms = Math.round(performance.now() - t0);
      setCurrentStatus(status);
      setRecent((r) => [{ id: ++seq.current, alias, prompt, status, cache, ms, at: Date.now() }, ...r].slice(0, 5));
      return ms;
    };
    try {
      const messages = [...(system.trim() ? [{ role: "system", content: system }] : []), { role: "user", content: prompt }];
      const res = await fetch(`${GATEWAY}/v1/chat/completions`, {
        method: "POST",
        signal: ctl.signal,
        headers: { Authorization: `Bearer ${apiKey}`, "Content-Type": "application/json" },
        body: JSON.stringify({ model: alias, messages, stream, ...(temperature != null ? { temperature } : {}) }),
      });
      httpStatus = res.status;
      headers = new Map([...res.headers.entries()].filter(([k]) => k.startsWith("x-prism-") || k === "retry-after"));
      cache = headers.get("x-prism-cache") ?? "miss";
      setResult({ status: res.status, headers, ms: null, ttft: null, usage: null });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        const code = body?.error?.code ?? body?.error?.type ?? `http_${res.status}`;
        setFailure({ code, message: body?.error?.message ?? `Gateway returned ${res.status}` });
        const retry = Number(res.headers.get("retry-after"));
        if (res.status === 429 && Number.isFinite(retry) && retry > 0) {
          setNow(Date.now());
          setLockUntil(Date.now() + retry * 1000);
        }
      } else if (stream && res.body) {
        const reader = res.body.getReader();
        const dec = new TextDecoder();
        let buf = "";
        for (;;) {
          const { done, value } = await reader.read();
          if (done) break;
          buf += dec.decode(value, { stream: true });
          const lines = buf.split("\n");
          buf = lines.pop() ?? "";
          for (const line of lines) {
            if (!line.startsWith("data:")) continue;
            const data = line.slice(5).trim();
            if (!data || data === "[DONE]") continue;
            try {
              const j = JSON.parse(data);
              if (j.error) {
                streamErr = true;
                setError(j.error.message ?? "Stream aborted");
              }
              if (j.usage) usage = j.usage;
              const piece = j.choices?.[0]?.delta?.content;
              if (piece) {
                if (ttft == null) ttft = Math.round(performance.now() - t0);
                setOutput((o) => o + piece);
              }
            } catch {
              // ignore a malformed line
            }
          }
        }
      } else {
        const j = await res.json();
        ttft = Math.round(performance.now() - t0);
        usage = j.usage ?? null;
        setOutput(j.choices?.[0]?.message?.content ?? "");
      }
      const status = statusFor(httpStatus, streamErr, cache);
      const ms = record(status);
      setResult({ status: httpStatus, headers, ms, ttft, usage });
      if (status === "cache_hit") {
        const prev = recent.find((r) => r.alias === alias && r.prompt === prompt && r.cache !== "hit" && r.status === "ok");
        if (prev && prev.ms != null) setCompare({ before: prev.ms, ago: Date.now() - prev.at });
      }
    } catch (e) {
      if (e instanceof DOMException && e.name === "AbortError") {
        // Stop (or a newer send) aborted this request: partial output stays visible.
        if (abort.current === ctl) {
          const ms = record("client_disconnected");
          setResult((r) => (r ? { ...r, ms } : r));
        }
      } else {
        setError(e instanceof Error ? e.message : "Request failed");
        record("upstream_error");
      }
    } finally {
      if (abort.current === ctl) setRunning(false);
    }
  }

  // Ctrl/⌘+Enter sends, Shift+Ctrl/⌘+Enter sends again (same request). The ref keeps the handler current.
  const sendRef = useRef(send);
  useEffect(() => {
    sendRef.current = send;
  });
  const hasResult = useRef(false);
  const canRef = useRef(canSend);
  useEffect(() => {
    canRef.current = canSend;
    hasResult.current = !!result;
  });
  useEffect(() => {
    const h = (e: KeyboardEvent) => {
      if (e.key === "Enter" && (e.ctrlKey || e.metaKey) && canRef.current && (!e.shiftKey || hasResult.current)) {
        e.preventDefault();
        void sendRef.current();
      }
    };
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, []);

  const hit = result?.headers.get("x-prism-cache") === "hit";
  const rid = result?.headers.get("x-prism-request-id");
  const route = result?.headers.get("x-prism-route");
  const cost = result?.headers.get("x-prism-cost-usd");
  const tokens = result?.usage;
  const retryIn = Math.max(0, Math.ceil((lockUntil - now) / 1000));
  const hdrRow = "grid grid-cols-[110px_1fr] items-center gap-3 border-t border-border px-4 py-2.5 first:border-t-0";

  return (
    <>
      <PageHeader title="Playground" />
      <div className="grid items-start gap-5 p-6 xl:grid-cols-2">
        <div className="space-y-5">
          <Card>
            <CardHeader title="Request" />
            <div className="space-y-4 p-4 pt-2">
              <div>
                <label htmlFor="pg-key" className="mb-1.5 block text-[12.5px] font-medium">
                  Virtual key
                </label>
                <div className="flex gap-2">
                  <input
                    id="pg-key"
                    type={showKey ? "text" : "password"}
                    autoComplete="off"
                    data-1p-ignore
                    data-lpignore="true"
                    className={`${FIELD} font-mono`}
                    value={apiKey}
                    onChange={(e) => setApiKey(e.target.value)}
                    placeholder="prism-..."
                  />
                  <button
                    type="button"
                    onClick={() => setShowKey((v) => !v)}
                    aria-label={showKey ? "Hide key" : "Show key"}
                    className={`${BTN} px-2.5`}
                  >
                    {showKey ? <IconEyeOff /> : <IconEye />}
                  </button>
                  <button type="button" onClick={() => loadModels()} disabled={!apiKey} className={`${BTN} whitespace-nowrap`}>
                    Load models
                  </button>
                </div>
                <p className="mt-1.5 flex items-center gap-1.5 text-[12px] text-muted">
                  <IconLock size={13} /> Kept in this tab only: memory, never storage or the URL. Gone on reload.
                </p>
              </div>

              <div>
                <span className="mb-1.5 block text-[12.5px] font-medium">Model alias</span>
                <AliasPicker aliases={aliases} value={alias} onChange={setAlias} />
              </div>

              <div className="rounded-input border border-dashed border-border-strong">
                <button
                  type="button"
                  aria-expanded={showSystem}
                  onClick={() => setShowSystem((v) => !v)}
                  className="flex w-full items-center gap-2 px-3 py-2 text-left text-[13px] text-muted hover:text-text"
                >
                  {showSystem ? <IconChevronDown size={14} /> : <IconChevronRight size={14} />}
                  System prompt <span className="text-[12px]">· optional</span>
                </button>
                {showSystem && (
                  <textarea
                    aria-label="System prompt"
                    className={`${FIELD} h-20 rounded-t-none border-0 border-t border-dashed`}
                    value={system}
                    onChange={(e) => setSystem(e.target.value)}
                  />
                )}
              </div>

              <div>
                <label htmlFor="pg-msg" className="mb-1.5 block text-[12.5px] font-medium">
                  Message
                </label>
                <textarea id="pg-msg" className={`${FIELD} h-36 resize-y`} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
              </div>

              <div className="flex items-end gap-6">
                <div className="flex-1">
                  <div className="mb-1.5 flex items-baseline justify-between text-[12.5px]">
                    <label htmlFor="pg-temp" className="font-medium">
                      Temperature
                    </label>
                    <span className="font-mono text-muted" title="Not sent until you move the slider">
                      {(temperature ?? 0).toFixed(2)}
                      {temperature == null && " (default)"}
                    </span>
                  </div>
                  <input
                    id="pg-temp"
                    type="range"
                    min={0}
                    max={1}
                    step={0.05}
                    value={temperature ?? 0}
                    onChange={(e) => setTemperature(Number(e.target.value))}
                    className="w-full accent-[var(--accent)]"
                  />
                </div>
                <label className="flex items-center gap-2.5 pb-1 text-[13px] font-medium">
                  <button
                    type="button"
                    role="switch"
                    aria-checked={stream}
                    aria-label="Stream"
                    onClick={() => setStream((v) => !v)}
                    className={`relative h-5 w-9 rounded-full border border-border-strong ${stream ? "bg-accent" : "bg-surface-2"}`}
                  >
                    <span className={`absolute top-0.5 size-3.5 rounded-full ${stream ? "left-[18px] bg-accent-ink" : "left-0.5 bg-muted"}`} />
                  </button>
                  Stream
                </label>
              </div>

              <div className="flex flex-wrap items-center gap-2">
                {running ? (
                  <button type="button" onClick={() => abort.current?.abort()} className={`${BTN} border-danger text-danger`}>
                    <IconStop size={14} /> Stop
                  </button>
                ) : (
                  <button type="button" onClick={send} disabled={!canSend} className={BTN_PRIMARY}>
                    <IconSend size={14} /> {locked ? `Retry in ${retryIn} s` : "Send"}
                  </button>
                )}
                <button type="button" onClick={send} disabled={!canSend || !result} className={BTN}>
                  <IconRepeat size={14} /> Send again
                </button>
                <span className="ml-auto text-[12px] text-muted">
                  <kbd className="font-mono">Ctrl/⌘+↵</kbd> send · <kbd className="font-mono">Shift+Ctrl/⌘+↵</kbd> again
                </span>
              </div>
            </div>
          </Card>

          <Card>
            <CardHeader title="Recent sends">Last 5 · this tab</CardHeader>
            {recent.length === 0 ? (
              <p className="px-4 pt-1 pb-5 text-[13px] text-muted">Nothing sent yet. Sends from this tab show up here (kept in memory only).</p>
            ) : (
              <table className="w-full text-[13px]">
                <thead>
                  <tr className="border-y border-border text-left text-[12.5px] text-muted">
                    <th scope="col" className="px-4 py-2 font-medium">Alias</th>
                    <th scope="col" className="px-2 py-2 font-medium">Status</th>
                    <th scope="col" className="px-2 py-2 font-medium">Cache</th>
                    <th scope="col" className="px-4 py-2 text-right font-medium">Time</th>
                  </tr>
                </thead>
                <tbody>
                  {recent.map((r) => (
                    <tr key={r.id} className="border-b border-border last:border-0">
                      <td className="px-4 py-2 font-mono">{r.alias}</td>
                      <td className="px-2 py-2">
                        <StatusBadge status={r.status} />
                      </td>
                      <td className={`px-2 py-2 font-mono ${r.cache === "hit" ? "text-accent" : "text-muted"}`}>{r.cache}</td>
                      <td className="px-4 py-2 text-right font-mono tabular-nums">{duration(r.ms)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </Card>
        </div>

        <div className="space-y-5">
          <Card>
            <div className="flex items-center justify-between px-4 pt-4 pb-2">
              <h2 className="text-[14px] font-semibold">Response</h2>
              {currentStatus && !running && <StatusBadge status={currentStatus} />}
              {running && <span className="font-mono text-[12.5px] text-muted tabular-nums">{elapsed} ms</span>}
            </div>
            <div className="min-h-40 space-y-3 px-4 pb-4">
              {error && <Banner title="Request failed">{error}</Banner>}
              {failure && (
                <Banner tone={failure.code === "upstream_error" ? "bad" : "warn"} title={failure.code}>
                  {(KEY_ERRORS[failure.code]?.(alias) ?? failure.message)}
                  {failure.code === "rate_limit_exceeded" && locked && (
                    <span className="mt-1 block font-mono text-[12.5px]">Retry in {retryIn} s</span>
                  )}
                </Banner>
              )}
              {running && !output && <p className="text-[13px] text-muted">Waiting for first token…</p>}
              {output && <p className="text-[14px] leading-relaxed whitespace-pre-wrap">{output}</p>}
              {!running && !output && !error && !failure && <p className="text-[13px] text-muted">The response appears here.</p>}
              {hit && (
                <Banner tone="hit" title="Served from cache">
                  {compare ? (
                    <>
                      Same prompt {Math.round(compare.ago / 1000)} s ago took <span className="font-mono">{duration(compare.before)}</span>; this one took{" "}
                      <span className="font-mono">{duration(result?.ms)}</span>.
                    </>
                  ) : (
                    <>
                      No earlier uncached send of this prompt in this tab to compare; this one took <span className="font-mono">{duration(result?.ms)}</span>.
                    </>
                  )}
                </Banner>
              )}
            </div>
            <div className="flex flex-wrap gap-x-6 gap-y-1 border-t border-border px-4 py-3 font-mono text-[12.5px] tabular-nums">
              <span>
                <span className="text-muted">TTFT </span>
                {duration(result?.ttft)}
              </span>
              <span>
                <span className="text-muted">Total </span>
                {running ? `${elapsed} ms` : duration(result?.ms)}
              </span>
              <span>
                <span className="text-muted">Tokens </span>
                {tokens ? `${tokens.prompt_tokens ?? 0} in / ${tokens.completion_tokens ?? 0} out` : "-"}
              </span>
            </div>
          </Card>

          {result && (
            <Card>
              <CardHeader title="Response headers">
                HTTP {result.status} · from the gateway
              </CardHeader>
              <div role="table" aria-label="Response headers" className="text-[13px]">
                <div className={hdrRow} role="row">
                  <span role="rowheader" className="text-muted">Provider</span>
                  <span className="font-mono" role="cell">{result.headers.get("x-prism-provider") ?? "-"}</span>
                </div>
                <div className={hdrRow} role="row">
                  <span role="rowheader" className="text-muted">Cache</span>
                  <span role="cell">
                    {hit ? (
                      <span className="badge badge-hit">
                        <IconBolt size={13} /> hit
                      </span>
                    ) : (
                      <span className="font-mono">{result.headers.get("x-prism-cache") ?? "-"}</span>
                    )}
                  </span>
                </div>
                <div className={hdrRow} role="row">
                  <span role="rowheader" className="text-muted">Fallback</span>
                  <span className="font-mono" role="cell">{result.headers.get("x-prism-fallback") ?? "-"}</span>
                </div>
                <div className={hdrRow} role="row">
                  <span role="rowheader" className="text-muted">Cost</span>
                  <span className={`font-mono ${cost ? "" : "text-muted"}`} role="cell">{cost ? `$${cost}` : "Not sent on streams"}</span>
                </div>
                <div className={hdrRow} role="row">
                  <span role="rowheader" className="text-muted">Route</span>
                  <span className={`font-mono ${route ? "" : "text-muted"}`} role="cell">{route ?? "Only sent for auto"}</span>
                </div>
                {result.headers.get("x-prism-escalated") && (
                  <div className={hdrRow} role="row">
                    <span role="rowheader" className="text-muted">Escalated</span>
                    <span role="cell">
                      <span className="badge badge-warn">escalated to smart</span>
                    </span>
                  </div>
                )}
                {result.headers.get("retry-after") && (
                  <div className={hdrRow} role="row">
                    <span role="rowheader" className="text-muted">Retry-After</span>
                    <span className="font-mono" role="cell">{result.headers.get("retry-after")} s</span>
                  </div>
                )}
                <div className={hdrRow} role="row">
                  <span role="rowheader" className="text-muted">Request id</span>
                  <span className="flex items-center gap-2" role="cell">
                    <code className="min-w-0 font-mono text-[12.5px] break-all">{rid ?? "-"}</code>
                    {rid && <CopyButton value={rid} label="Copy request id" toast="Request id copied" />}
                  </span>
                </div>
              </div>
            </Card>
          )}
        </div>
      </div>
    </>
  );
}
