"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";
import { IconGrid, IconList, IconLogo, IconTerminal } from "@/components/ui";

const LINKS = [
  { href: "/", label: "Overview", Icon: IconGrid },
  { href: "/logs", label: "Logs", Icon: IconList },
  { href: "/playground", label: "Playground", Icon: IconTerminal },
];

export default function Sidebar() {
  const pathname = usePathname();
  return (
    <aside className="sticky top-0 flex h-screen w-[220px] shrink-0 flex-col border-r border-border bg-surface">
      <div className="flex items-center gap-3 px-4 py-4 text-accent">
        <IconLogo />
        <div className="text-text">
          <div className="text-[15px] leading-tight font-semibold">Prism</div>
          <div className="text-[12px] text-muted">LLM gateway</div>
        </div>
      </div>
      <nav aria-label="Main" className="flex flex-1 flex-col gap-1 px-2 pt-2">
        {LINKS.map(({ href, label, Icon }) => {
          const active = pathname === href;
          return (
            <Link
              key={href}
              href={href}
              aria-current={active ? "page" : undefined}
              className={`flex items-center gap-3 rounded-input px-3 py-2 text-[14px] ${
                active ? "bg-surface-2 font-medium text-text" : "text-muted hover:bg-surface-2 hover:text-text"
              }`}
            >
              <Icon className={active ? "text-accent" : ""} />
              {label}
            </Link>
          );
        })}
      </nav>
      <div className="px-4 py-4 text-[12px] text-muted">Kulya by Obtuse Labs</div>
    </aside>
  );
}
