import type { Metadata } from "next";
import { SessionProvider } from "@/components/Session";
import { AppShell } from "@/components/Shell";
import "./globals.css";

export const metadata: Metadata = {
  title: "CrossSight",
  description: "ETL incident investigator for Informatica PowerCenter and IICS",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <SessionProvider>
          <AppShell>{children}</AppShell>
        </SessionProvider>
      </body>
    </html>
  );
}
