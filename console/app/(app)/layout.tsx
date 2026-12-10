import { PlaygroundKeyProvider } from "@/components/PlaygroundKey";
import Providers from "@/components/Providers";
import Sidebar from "@/components/Sidebar";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <Providers>
      <PlaygroundKeyProvider>
        <div className="flex min-h-screen">
          <Sidebar />
          <main className="min-w-0 flex-1 p-6">{children}</main>
        </div>
      </PlaygroundKeyProvider>
    </Providers>
  );
}
