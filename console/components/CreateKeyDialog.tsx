"use client";

import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useEffect, useRef, useState } from "react";
import { usePlaygroundKey } from "@/components/PlaygroundKey";

type Created = { id: string; team: string; key_prefix: string; key: string };

const field = "w-full rounded-md border border-zinc-300 bg-transparent px-3 py-2 text-sm dark:border-zinc-700";
const btn = "rounded-md border border-zinc-300 px-4 py-2 text-sm hover:bg-zinc-50 dark:border-zinc-700 dark:hover:bg-zinc-900";
const primary = "rounded-md bg-zinc-900 px-4 py-2 text-sm text-white disabled:opacity-50 dark:bg-zinc-100 dark:text-zinc-900";

function Modal({ title, onClose, children }: { title: string; onClose?: () => void; children: React.ReactNode }) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => {
    ref.current?.focus();
    if (!onClose) return;
    const h = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", h);
    return () => window.removeEventListener("keydown", h);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4">
      <div
        ref={ref}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        className="max-h-full w-full max-w-lg overflow-y-auto rounded-xl bg-white p-5 shadow-xl outline-none dark:bg-zinc-900"
      >
        <h2 className="mb-4 text-lg font-semibold">{title}</h2>
        {children}
      </div>
    </div>
  );
}

function RevealKey({ created, onDone }: { created: Created; onDone: () => void }) {
  const router = useRouter();
  const { setKey } = usePlaygroundKey();
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(created.key);
      setCopied(true);
    } catch {
      setCopied(false); // clipboard blocked: the key is selectable below
    }
  }
  return (
    <Modal title={`Key created for ${created.team}`}>
      <p role="alert" className="mb-3 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-800 dark:bg-amber-950 dark:text-amber-200">
        You won&apos;t see this again. Copy it now and store it somewhere safe.
      </p>
      <code className="block break-all rounded-md border border-zinc-200 p-3 text-sm select-all dark:border-zinc-800">{created.key}</code>
      <div className="mt-4 flex flex-wrap gap-2">
        <button className={btn} onClick={copy}>
          {copied ? "Copied" : "Copy"}
        </button>
        <button
          className={btn}
          onClick={() => {
            setKey(created.key);
            onDone();
            router.push("/playground");
          }}
        >
          Use in Playground
        </button>
        <button className={`${primary} ml-auto`} onClick={onDone}>
          Done
        </button>
      </div>
    </Modal>
  );
}

export default function CreateKeyDialog({ onClose }: { onClose: () => void }) {
  const qc = useQueryClient();
  const aliases = useQuery({
    queryKey: ["aliases"],
    queryFn: async () => {
      const res = await fetch("/api/admin/aliases");
      if (!res.ok) throw new Error(`Backend returned ${res.status}`);
      return ((await res.json()) as { data: string[] }).data;
    },
    refetchInterval: false,
  });
  const [team, setTeam] = useState("");
  const [allow, setAllow] = useState<string[]>([]);
  const [rpm, setRpm] = useState("60");
  const [budget, setBudget] = useState("5.00");
  const [cache, setCache] = useState(true);
  const [threshold, setThreshold] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [created, setCreated] = useState<Created | null>(null);

  async function submit(e: React.FormEvent) {
    e.preventDefault();
    setError("");
    setBusy(true);
    try {
      const res = await fetch("/api/admin/keys", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          team: team.trim(),
          allowlist: allow,
          rpm: Number(rpm),
          monthly_budget_usd: budget.trim(), // decimal string, never a float
          cache_enabled: cache,
          ...(cache && threshold.trim() ? { cache_threshold: threshold.trim() } : {}),
        }),
      });
      const body = await res.json().catch(() => null);
      if (!res.ok) {
        setError(body?.error?.message ?? (typeof body?.error === "string" ? body.error : `Backend returned ${res.status}`));
        return;
      }
      setCreated(body as Created);
      qc.invalidateQueries({ queryKey: ["keys"] });
    } catch {
      setError("Could not reach the backend");
    } finally {
      setBusy(false);
    }
  }

  if (created) return <RevealKey created={created} onDone={onClose} />;

  const valid = team.trim() && allow.length > 0 && Number(rpm) > 0 && /^\d+(\.\d+)?$/.test(budget.trim());
  return (
    <Modal title="Create key" onClose={onClose}>
      <form onSubmit={submit} className="space-y-4">
        <label className="block text-sm">
          <span className="mb-1 block text-zinc-500">Team</span>
          <input className={field} value={team} onChange={(e) => setTeam(e.target.value)} autoComplete="off" required />
        </label>
        <fieldset className="text-sm">
          <legend className="mb-1 text-zinc-500">Allowed model aliases</legend>
          {aliases.isLoading && <p className="text-zinc-500">Loading...</p>}
          {aliases.error && <p className="text-red-600">Could not load aliases: {aliases.error.message}</p>}
          <div className="grid grid-cols-2 gap-1">
            {(aliases.data ?? []).map((a) => (
              <label key={a} className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={allow.includes(a)}
                  onChange={(e) => setAllow((s) => (e.target.checked ? [...s, a] : s.filter((x) => x !== a)))}
                />
                {a}
              </label>
            ))}
          </div>
        </fieldset>
        <div className="grid grid-cols-2 gap-4">
          <label className="block text-sm">
            <span className="mb-1 block text-zinc-500">Requests / minute</span>
            <input className={field} type="number" min={1} value={rpm} onChange={(e) => setRpm(e.target.value)} />
          </label>
          <label className="block text-sm">
            <span className="mb-1 block text-zinc-500">Monthly budget (USD)</span>
            <input className={field} inputMode="decimal" value={budget} onChange={(e) => setBudget(e.target.value)} />
          </label>
        </div>
        <label className="flex items-center gap-2 text-sm">
          <input type="checkbox" checked={cache} onChange={(e) => setCache(e.target.checked)} /> Semantic cache enabled
        </label>
        {cache && (
          <label className="block text-sm">
            <span className="mb-1 block text-zinc-500">Cache threshold (optional, 0 to 1)</span>
            <input className={field} inputMode="decimal" value={threshold} onChange={(e) => setThreshold(e.target.value)} placeholder="e.g. 0.92" />
          </label>
        )}
        {error && (
          <p role="alert" className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-700 dark:bg-red-950 dark:text-red-300">
            {error}
          </p>
        )}
        <div className="flex justify-end gap-2">
          <button type="button" className={btn} onClick={onClose}>
            Cancel
          </button>
          <button type="submit" className={primary} disabled={!valid || busy}>
            {busy ? "Creating..." : "Create key"}
          </button>
        </div>
      </form>
    </Modal>
  );
}
