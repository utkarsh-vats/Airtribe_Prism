"use client";

import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";

const LINKS = [
  { href: "/", label: "Overview" },
  { href: "/logs", label: "Logs" },
  { href: "/playground", label: "Playground" },
];

export default function Sidebar() {
  const pathname = usePathname();
  const router = useRouter();

  async function logout() {
    await fetch("/api/auth/logout", { method: "POST" });
    router.replace("/login");
    router.refresh();
  }

  return (
    <aside className="flex w-48 shrink-0 flex-col border-r border-zinc-200 p-4 dark:border-zinc-800">
      <div className="mb-6 text-lg font-semibold">Prism</div>
      <nav aria-label="Main" className="flex flex-1 flex-col gap-1 text-sm">
        {LINKS.map((l) => (
          <Link
            key={l.href}
            href={l.href}
            aria-current={pathname === l.href ? "page" : undefined}
            className={`rounded-md px-3 py-2 ${pathname === l.href ? "bg-zinc-100 font-medium dark:bg-zinc-800" : "hover:bg-zinc-50 dark:hover:bg-zinc-900"}`}
          >
            {l.label}
          </Link>
        ))}
      </nav>
      <button
        onClick={logout}
        className="rounded-md px-3 py-2 text-left text-sm text-zinc-500 hover:bg-zinc-50 dark:hover:bg-zinc-900"
      >
        Sign out
      </button>
    </aside>
  );
}
