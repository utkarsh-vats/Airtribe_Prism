"use client";

import { createContext, useContext, useState } from "react";

// A freshly created key is handed to the Playground through this in-memory context only:
// never localStorage, sessionStorage, cookies or the URL. A reload clears it.
type Handoff = { key: string | null; setKey: (k: string | null) => void };

const Ctx = createContext<Handoff>({ key: null, setKey: () => {} });

export function PlaygroundKeyProvider({ children }: { children: React.ReactNode }) {
  const [key, setKey] = useState<string | null>(null);
  return <Ctx.Provider value={{ key, setKey }}>{children}</Ctx.Provider>;
}

export const usePlaygroundKey = () => useContext(Ctx);
