import { PlaygroundKeyProvider } from "@/components/PlaygroundKey";
import Providers from "@/components/Providers";
import Sidebar from "@/components/Sidebar";
import { ToastProvider } from "@/components/ui";

export default function AppLayout({ children }: { children: React.ReactNode }) {
  return (
    <Providers>
      <ToastProvider>
        <PlaygroundKeyProvider>
          <div className="flex min-h-screen">
            <Sidebar />
            <main className="min-w-0 flex-1">{children}</main>
          </div>
        </PlaygroundKeyProvider>
      </ToastProvider>
    </Providers>
  );
}
