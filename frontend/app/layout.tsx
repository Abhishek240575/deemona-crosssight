import type { Metadata } from "next";
import { SessionProvider, TopNav } from "@/components/Session";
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
          <TopNav />
          <main>{children}</main>
        </SessionProvider>
      </body>
    </html>
  );
}
