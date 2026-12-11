"use client";

import { useEffect, useRef, useState } from "react";
import { usePlaygroundKey } from "@/components/PlaygroundKey";

const GATEWAY = (process.env.NEXT_PUBLIC_GATEWAY_URL ?? "http://127.0.0.1:8080").replace(/\/$/, "");

type Result = { status: number; headers: [string, string][]; ms: number | null };

// The virtual key lives only in React state: never localStorage, cookies or the URL.
export default function Playground() {
  const handoff = usePlaygroundKey();
  // Mounts fresh after "Use in Playground", so the handed-over key seeds the state.
  const [apiKey, setApiKey] = useState(() => handoff.key ?? "");
  const [aliases, setAliases] = useState<string[]>([]);
  const [alias, setAlias] = useState("");
  const [prompt, setPrompt] = useState("");
  const [stream, setStream] = useState(true);
  const [output, setOutput] = useState("");
  const [result, setResult] = useState<Result | null>(null);
  const [error, setError] = useState("");
  const [running, setRunning] = useState(false);
  const [elapsed, setElapsed] = useState(0);
  const abort = useRef<AbortController | null>(null);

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

  async function send() {
    abort.current?.abort();
    const ctl = new AbortController();
    abort.current = ctl;
    setOutput("");
    setError("");
    setResult(null);
    setElapsed(0);
    setRunning(true);
    const t0 = performance.now();
    try {
      const res = await fetch(`${GATEWAY}/v1/chat/completions`, {
        method: "POST",
        signal: ctl.signal,
        headers: { Authorization: `Bearer ${apiKey}`, "Content-Type": "application/json" },
        body: JSON.stringify({ model: alias, messages: [{ role: "user", content: prompt }], stream }),
      });
      const headers = [...res.headers.entries()].filter(([k]) => k.startsWith("x-prism-") || k === "retry-after");
      setResult({ status: res.status, headers, ms: null });
      if (!res.ok) {
        const body = await res.json().catch(() => null);
        setError(body?.error?.message ?? `Gateway returned ${res.status}`);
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
              if (j.error) setError(j.error.message ?? "Stream aborted");
              const piece = j.choices?.[0]?.delta?.content;
              if (piece) setOutput((o) => o + piece);
            } catch {
              // ignore a malformed line
            }
          }
        }
      } else {
        const j = await res.json();
        setOutput(j.choices?.[0]?.message?.content ?? "");
      }
      setResult((r) => (r ? { ...r, ms: Math.round(performance.now() - t0) } : r));
    } catch (e) {
      if (!(e instanceof DOMException && e.name === "AbortError")) setError(e instanceof Error ? e.message : "Request failed");
    } finally {
      if (abort.current === ctl) setRunning(false);
    }
  }

  const field = "w-full rounded-md border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700";
  const canSend = !!apiKey && !!alias && !!prompt.trim() && !running;

  return (
    <div className="max-w-3xl space-y-5">
      <h1 className="text-2xl font-semibold">Playground</h1>
      <p className="text-sm text-zinc-500">
        Calls the gateway directly from your browser. The key is kept in memory only and is gone on reload.
      </p>

      <div className="flex gap-2">
        <label className="flex-1 text-sm">
          <span className="mb-1 block text-zinc-500">Virtual key</span>
          <input
            type="password"
            autoComplete="off"
            data-1p-ignore
            data-lpignore="true"
            className={field}
            value={apiKey}
            onChange={(e) => setApiKey(e.target.value)}
            placeholder="prism-..."
          />
        </label>
        <button
          onClick={() => loadModels()}
          disabled={!apiKey}
          className="self-end rounded-md border border-zinc-300 px-4 py-2 text-sm hover:bg-zinc-50 disabled:opacity-50 dark:border-zinc-700 dark:hover:bg-zinc-900"
        >
          Load models
        </button>
      </div>

      <div className="flex flex-wrap items-end gap-4">
        <label className="text-sm">
          <span className="mb-1 block text-zinc-500">Model alias</span>
          <select className={field} value={alias} onChange={(e) => setAlias(e.target.value)} disabled={aliases.length === 0}>
            {aliases.length === 0 && <option value="">Load models first</option>}
            {aliases.map((a) => (
              <option key={a} value={a}>
                {a}
              </option>
            ))}
          </select>
        </label>
        <label className="flex items-center gap-2 pb-2 text-sm">
          <input type="checkbox" checked={stream} onChange={(e) => setStream(e.target.checked)} /> Stream
        </label>
      </div>

      <label className="block text-sm">
        <span className="mb-1 block text-zinc-500">Prompt</span>
        <textarea className={`${field} h-28`} value={prompt} onChange={(e) => setPrompt(e.target.value)} />
      </label>

      <button
        onClick={send}
        disabled={!canSend}
        className="rounded-md bg-zinc-900 px-4 py-2 text-sm text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900"
      >
        {running ? "Running..." : "Send"}
      </button>

      {error && (
        <p role="alert" className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">
          {error}
        </p>
      )}

      <section aria-label="Response" className="space-y-2">
        <div className="flex items-baseline justify-between">
          <h2 className="text-lg font-medium">Response</h2>
          <span className="text-sm tabular-nums text-zinc-500">
            {running ? `${elapsed} ms` : result?.ms != null ? `${result.ms} ms` : ""}
          </span>
        </div>
        <pre className="min-h-24 whitespace-pre-wrap rounded-xl border border-zinc-200 p-3 text-sm dark:border-zinc-800">{output}</pre>
      </section>

      {result && (
        <section aria-label="Response headers">
          <h2 className="mb-2 text-lg font-medium">Headers (HTTP {result.status})</h2>
          <table className="w-full text-sm">
            <tbody>
              {result.headers.length === 0 && (
                <tr>
                  <td className="text-zinc-500">No x-prism headers visible</td>
                </tr>
              )}
              {result.headers.map(([k, v]) => (
                <tr key={k} className="border-t border-zinc-200 dark:border-zinc-800">
                  <th scope="row" className="py-1.5 pr-4 text-left font-mono font-normal text-zinc-500">
                    {k}
                  </th>
                  <td className="break-all font-mono">{v}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </section>
      )}
    </div>
  );
}
