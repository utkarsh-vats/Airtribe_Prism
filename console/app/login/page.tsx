"use client";

import { useRouter } from "next/navigation";
import { useState } from "react";
import { ThemeToggle } from "@/components/PageHeader";
import { BTN_PRIMARY, FIELD, IconLogo, IconXCircle } from "@/components/ui";

export default function LoginPage() {
  const router = useRouter();
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  async function onSubmit(e: React.FormEvent<HTMLFormElement>) {
    e.preventDefault();
    setBusy(true);
    setError(null);
    const form = new FormData(e.currentTarget);
    const res = await fetch("/api/auth/login", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username: form.get("username"), password: form.get("password") }),
    });
    if (res.ok) {
      router.replace("/");
      router.refresh();
      return;
    }
    setError((await res.json().catch(() => null))?.error ?? "Login failed");
    setBusy(false);
  }

  return (
    <main className="relative flex min-h-screen flex-col items-center justify-center px-4">
      <div className="absolute top-4 right-6">
        <ThemeToggle />
      </div>
      <form
        onSubmit={onSubmit}
        className="w-full max-w-[380px] rounded-dialog border border-border bg-surface p-8 shadow-[var(--shadow)]"
      >
        <div className="mb-6 flex flex-col items-center gap-2 text-center">
          <span className="text-accent">
            <IconLogo size={32} />
          </span>
          <h1 className="text-[20px] font-semibold">Prism</h1>
          <p className="text-[14px] text-muted">LLM gateway console</p>
        </div>
        <label className="mb-4 block text-[12.5px] font-medium">
          Username
          <input name="username" autoComplete="username" required className={`${FIELD} mt-1.5`} />
        </label>
        <label className="mb-4 block text-[12.5px] font-medium">
          Password
          <input name="password" type="password" autoComplete="current-password" required className={`${FIELD} mt-1.5`} />
        </label>
        {error && (
          <p role="alert" className="banner-bad mb-4 flex items-start gap-2 rounded-input px-3 py-2 text-[13px]">
            <IconXCircle size={15} className="mt-0.5 shrink-0" />
            {error}
          </p>
        )}
        <button disabled={busy} className={`${BTN_PRIMARY} w-full py-2.5`}>
          {busy ? "Signing in..." : "Sign in"}
        </button>
      </form>
      <p className="mt-6 text-[12px] text-muted">Kulya by Obtuse Labs · Admin console</p>
    </main>
  );
}
