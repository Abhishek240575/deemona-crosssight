import type { Metadata } from "next";
import Link from "next/link";
import "./globals.css";

export const metadata: Metadata = {
  title: "CrossSight",
  description: "ETL incident investigator for Informatica PowerCenter and IICS",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <header className="top">
          <Link href="/" className="brand">CrossSight</Link>
          <Link href="/">Incidents</Link>
          <Link href="/new">Investigate a log</Link>
          <Link href="/connectors">IICS connectors</Link>
        </header>
        <main>{children}</main>
      </body>
    </html>
  );
}
