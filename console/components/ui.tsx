"use client";

import { createContext, useCallback, useContext, useEffect, useState } from "react";

/* ---------- icons (inline, 16px, currentColor) ---------- */

type IconProps = { className?: string; size?: number };
function Svg({ children, className, size = 16 }: IconProps & { children: React.ReactNode }) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth={2}
      strokeLinecap="round"
      strokeLinejoin="round"
      aria-hidden="true"
      className={className}
    >
      {children}
    </svg>
  );
}

export const IconLogo = (p: IconProps) => (
  <Svg {...p} size={p.size ?? 24}>
    <path d="M12 3 3 19h18L12 3Z" />
    <path d="M2 12h7M14 9l7-3M14 12l7 0M14 15l7 3" strokeWidth={1.5} />
  </Svg>
);
export const IconGrid = (p: IconProps) => (
  <Svg {...p}>
    <rect x="3" y="3" width="7" height="7" rx="1" />
    <rect x="14" y="3" width="7" height="7" rx="1" />
    <rect x="3" y="14" width="7" height="7" rx="1" />
    <rect x="14" y="14" width="7" height="7" rx="1" />
  </Svg>
);
export const IconList = (p: IconProps) => (
  <Svg {...p}>
    <path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01" />
  </Svg>
);
export const IconTerminal = (p: IconProps) => (
  <Svg {...p}>
    <path d="m4 17 6-5-6-5M12 19h8" />
  </Svg>
);
export const IconCheck = (p: IconProps) => (
  <Svg {...p}>
    <path d="m5 12 5 5L20 7" />
  </Svg>
);
export const IconBolt = (p: IconProps) => (
  <Svg {...p}>
    <path d="M13 2 4 14h7l-1 8 9-12h-7l1-8Z" />
  </Svg>
);
export const IconWarn = (p: IconProps) => (
  <Svg {...p}>
    <path d="M12 3 2 20h20L12 3ZM12 10v4M12 17.5h.01" />
  </Svg>
);
export const IconXCircle = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="m9 9 6 6M15 9l-6 6" />
  </Svg>
);
export const IconInfo = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="9" />
    <path d="M12 11v5M12 8h.01" />
  </Svg>
);
export const IconCopy = (p: IconProps) => (
  <Svg {...p}>
    <rect x="9" y="9" width="11" height="11" rx="2" />
    <path d="M5 15V6a2 2 0 0 1 2-2h9" />
  </Svg>
);
export const IconEye = (p: IconProps) => (
  <Svg {...p}>
    <path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12Z" />
    <circle cx="12" cy="12" r="3" />
  </Svg>
);
export const IconEyeOff = (p: IconProps) => (
  <Svg {...p}>
    <path d="M3 3l18 18M10.6 6.1A9.5 9.5 0 0 1 12 5c6 0 10 7 10 7a17 17 0 0 1-3.2 3.9M6.6 6.6A17 17 0 0 0 2 12s4 7 10 7a9.6 9.6 0 0 0 4-.9M9.9 9.9a3 3 0 0 0 4.2 4.2" />
  </Svg>
);
export const IconLock = (p: IconProps) => (
  <Svg {...p}>
    <rect x="4" y="11" width="16" height="10" rx="2" />
    <path d="M8 11V7a4 4 0 0 1 8 0v4" />
  </Svg>
);
export const IconChevronDown = (p: IconProps) => (
  <Svg {...p}>
    <path d="m6 9 6 6 6-6" />
  </Svg>
);
export const IconChevronRight = (p: IconProps) => (
  <Svg {...p}>
    <path d="m9 6 6 6-6 6" />
  </Svg>
);
export const IconSend = (p: IconProps) => (
  <Svg {...p}>
    <path d="M22 2 11 13M22 2l-7 20-4-9-9-4 20-7Z" />
  </Svg>
);
export const IconRepeat = (p: IconProps) => (
  <Svg {...p}>
    <path d="m17 2 4 4-4 4M3 11V9a3 3 0 0 1 3-3h15M7 22l-4-4 4-4M21 13v2a3 3 0 0 1-3 3H3" />
  </Svg>
);
export const IconStop = (p: IconProps) => (
  <Svg {...p}>
    <rect x="6" y="6" width="12" height="12" rx="2" />
  </Svg>
);
export const IconSun = (p: IconProps) => (
  <Svg {...p}>
    <circle cx="12" cy="12" r="4" />
    <path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4" />
  </Svg>
);
export const IconMoon = (p: IconProps) => (
  <Svg {...p}>
    <path d="M21 13A9 9 0 1 1 11 3a7 7 0 0 0 10 10Z" />
  </Svg>
);
export const IconLogout = (p: IconProps) => (
  <Svg {...p}>
    <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9" />
  </Svg>
);
export const IconClose = (p: IconProps) => (
  <Svg {...p}>
    <path d="M18 6 6 18M6 6l12 12" />
  </Svg>
);

/* ---------- status badges: icon + label, never colour alone ---------- */

const STATUS: Record<string, { cls: string; icon: React.ComponentType<IconProps> }> = {
  ok: { cls: "badge-ok", icon: IconCheck },
  cache_hit: { cls: "badge-hit", icon: IconBolt },
  rejected_auth: { cls: "badge-warn", icon: IconWarn },
  rejected_allowlist: { cls: "badge-warn", icon: IconWarn },
  rejected_rate_limit: { cls: "badge-warn", icon: IconWarn },
  rejected_budget: { cls: "badge-warn", icon: IconWarn },
  rejected_invalid: { cls: "badge-warn", icon: IconWarn },
  not_found: { cls: "badge-warn", icon: IconWarn },
  upstream_error: { cls: "badge-bad", icon: IconXCircle },
  stream_aborted: { cls: "badge-bad", icon: IconXCircle },
  client_disconnected: { cls: "badge-neutral", icon: IconInfo },
};

export function StatusBadge({ status }: { status: string }) {
  const s = STATUS[status] ?? { cls: "badge-neutral", icon: IconInfo };
  const Icon = s.icon;
  return (
    <span className={`badge ${s.cls}`}>
      <Icon size={13} />
      {status}
    </span>
  );
}

/* ---------- small building blocks ---------- */

export function Card({ className = "", children }: { className?: string; children: React.ReactNode }) {
  return <section className={`rounded-card border border-border bg-surface ${className}`}>{children}</section>;
}

export function CardHeader({ title, children }: { title: string; children?: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-2 px-4 pt-4 pb-2">
      <h2 className="text-[14px] font-semibold">{title}</h2>
      {children && <div className="text-[12px] text-muted">{children}</div>}
    </div>
  );
}

export function Skeleton({ className = "" }: { className?: string }) {
  return <div aria-hidden="true" className={`skeleton ${className}`} />;
}

type Tone = "bad" | "warn" | "hit";
export function Banner({
  tone = "bad",
  title,
  children,
  action,
}: {
  tone?: Tone;
  title: string;
  children?: React.ReactNode;
  action?: React.ReactNode;
}) {
  const Icon = tone === "hit" ? IconBolt : tone === "warn" ? IconWarn : IconXCircle;
  return (
    <div role={tone === "hit" ? "status" : "alert"} className={`banner-${tone} flex items-start gap-3 rounded-card px-4 py-3`}>
      <Icon size={16} className="mt-0.5 shrink-0" />
      <div className="min-w-0 flex-1">
        <div className="font-semibold">{title}</div>
        {children && <div className="text-[13px] text-text opacity-90">{children}</div>}
      </div>
      {action}
    </div>
  );
}

export const BTN =
  "inline-flex items-center justify-center gap-2 rounded-input border border-border-strong bg-transparent px-3 py-1.5 text-[13px] font-medium text-text hover:bg-surface-2 disabled:cursor-not-allowed disabled:opacity-50";
export const BTN_PRIMARY =
  "inline-flex items-center justify-center gap-2 rounded-input bg-accent px-3.5 py-1.5 text-[13px] font-semibold text-accent-ink hover:brightness-110 disabled:cursor-not-allowed disabled:opacity-50";
export const FIELD =
  "w-full rounded-input border border-border-strong bg-bg px-3 py-2 text-[14px] text-text placeholder:text-muted";

/* ---------- toasts ---------- */

type ToastFn = (message: string, tone?: "ok" | "bad") => void;
const ToastCtx = createContext<ToastFn>(() => {});
export const useToast = () => useContext(ToastCtx);

export function ToastProvider({ children }: { children: React.ReactNode }) {
  const [items, setItems] = useState<{ id: number; message: string; tone: "ok" | "bad" }[]>([]);
  const push = useCallback<ToastFn>((message, tone = "ok") => {
    const id = Date.now() + Math.random();
    setItems((s) => [...s.slice(-2), { id, message, tone }]);
    setTimeout(() => setItems((s) => s.filter((t) => t.id !== id)), 3500);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div aria-live="polite" className="pointer-events-none fixed right-6 bottom-6 z-[60] flex flex-col gap-2">
        {items.map((t) => (
          <div
            key={t.id}
            className="toast pointer-events-auto flex items-center gap-2 rounded-card border border-border-strong bg-surface px-4 py-2.5 text-[14px] shadow-[var(--shadow)]"
          >
            {t.tone === "ok" ? <IconCheck size={16} className="text-success" /> : <IconXCircle size={16} className="text-danger" />}
            {t.message}
          </div>
        ))}
      </div>
    </ToastCtx.Provider>
  );
}

export function CopyButton({ value, label, toast }: { value: string; label: string; toast: string }) {
  const push = useToast();
  const [done, setDone] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setDone(true);
      push(toast);
      setTimeout(() => setDone(false), 1500);
    } catch {
      push("Copy blocked by the browser", "bad");
    }
  }
  return (
    <button
      type="button"
      onClick={copy}
      aria-label={label}
      className="inline-flex size-7 shrink-0 items-center justify-center rounded-input border border-border-strong text-muted hover:bg-surface-2 hover:text-text"
    >
      {done ? <IconCheck size={14} className="text-accent" /> : <IconCopy size={14} />}
    </button>
  );
}

/* ---------- time helpers ---------- */

export function useNow(intervalMs = 1000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(id);
  }, [intervalMs]);
  return now;
}

/** Table cell age that ticks on its own so the page does not re-render every second. */
export function Age({ at }: { at: string }) {
  const now = useNow(5000);
  return <>{shortAge(now - new Date(at).getTime())}</>;
}

export function ago(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s ago`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} min ago`;
  return `${Math.floor(m / 60)} h ago`;
}

/** Relative age without "ago", for dense tables (4 s, 1 m, 3 h, 2 d). */
export function shortAge(ms: number): string {
  const s = Math.max(0, Math.round(ms / 1000));
  if (s < 60) return `${s} s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m} m`;
  const h = Math.floor(m / 60);
  return h < 48 ? `${h} h` : `${Math.floor(h / 24)} d`;
}

export function duration(ms: number | null | undefined): string {
  if (ms == null) return "-";
  return ms >= 1000 ? `${(ms / 1000).toFixed(1)} s` : `${Math.round(ms)} ms`;
}

/** Refresh indicator in the top bar: auto-refresh, refreshing, live off, or failed. */
export function RefreshIndicator({
  updatedAt,
  fetching,
  failed,
  paused,
}: {
  updatedAt: number;
  fetching: boolean;
  failed: boolean;
  paused?: boolean;
}) {
  const now = useNow();
  const age = updatedAt ? ago(now - updatedAt) : "never";
  let text = `Auto-refresh · Updated ${age}`;
  let dot = "bg-success";
  if (failed) {
    text = `Refresh failed · showing data from ${age.replace(" ago", "")} ago`;
    dot = "bg-danger";
  } else if (paused) {
    text = `Live off · Updated ${age}`;
    dot = "bg-neutral";
  } else if (fetching && updatedAt) {
    text = `Refreshing… · last update ${age}`;
    dot = "bg-accent";
  }
  return (
    <span className="flex items-center gap-2 text-[13px] text-muted">
      <span aria-hidden="true" className={`size-2 rounded-full ${dot}`} />
      {text}
    </span>
  );
}
