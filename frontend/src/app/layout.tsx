import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "AI Multi-Agent Personal Trading Fund",
  description: "Auditable multi-agent quantitative research, backtesting, paper trading, and risk-controlled execution terminal.",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" className="dark">
      <body className="min-h-screen antialiased selection:bg-sky-500/30">{children}</body>
    </html>
  );
}
