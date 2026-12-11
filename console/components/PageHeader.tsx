"use client";

import { useRouter } from "next/navigation";
import { useSyncExternalStore } from "react";
import { BTN, IconLogout, IconMoon, IconSun } from "@/components/ui";

const THEME_EVENT = "prism-theme";

function subscribe(cb: () => void) {
  window.addEventListener(THEME_EVENT, cb);
  return () => window.removeEventListener(THEME_EVENT, cb);
}
const isLight = () => document.documentElement.classList.contains("light");

export function ThemeToggle() {
  const light = useSyncExternalStore(subscribe, isLight, () => false);
  function toggle() {
    document.documentElement.classList.toggle("light", !light);
    try {
      localStorage.setItem("prism-theme", light ? "dark" : "light");
    } catch {
      // storage blocked: the choice just lasts for this page view
    }
    window.dispatchEvent(new Event(THEME_EVENT));
  }
  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={light ? "Switch to dark theme" : "Switch to light theme"}
      className="inline-flex size-8 items-center justify-center rounded-input border border-border-strong text-muted hover:bg-surface-2 hover:text-text"
    >
      {light ? <IconMoon /> : <IconSun />}
    </button>
  );
}

export default function PageHeader({ title, status }: { title: string; status?: React.ReactNode }) {
  const router = useRouter();
  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    router.replace("/login");
    router.refresh();
  }
  return (
    <header className="sticky top-0 z-20 flex h-14 items-center gap-4 border-b border-border bg-bg/95 px-6 backdrop-blur">
      <h1 className="text-[16px] font-semibold">{title}</h1>
      <div className="ml-auto flex items-center gap-4">
        {status}
        {status && <span aria-hidden="true" className="h-5 w-px bg-border-strong" />}
        <ThemeToggle />
        <span className="flex items-center gap-2 text-[14px]">
          <span
            aria-hidden="true"
            className="flex size-7 items-center justify-center rounded-full border border-border-strong bg-surface-2 text-[12px] font-semibold"
          >
            A
          </span>
          admin
        </span>
        <button type="button" onClick={logout} className={BTN}>
          <IconLogout />
          Log out
        </button>
      </div>
    </header>
  );
}
