"use client";

export const PERIODS = [7, 30, 90];

export function PeriodPicker({ days, onChange }: { days: number; onChange: (d: number) => void }) {
  return (
    <div className="seg" role="group" aria-label="Period">
      {PERIODS.map((d) => (
        <button key={d} className={d === days ? "on" : ""} onClick={() => onChange(d)}>
          {d} days
        </button>
      ))}
    </div>
  );
}

export const fmtHours = (h: number | null) =>
  h === null ? "—" : h < 1 ? `${Math.round(h * 60)} min` : h < 48 ? `${h.toFixed(1)} h` : `${(h / 24).toFixed(1)} days`;

export const usd = (n: number | null | undefined, digits = 2) =>
  n === null || n === undefined ? "—" : `$${n.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;

export const int = (n: number) => n.toLocaleString();

export const fmtMinutes = (m: number | null | undefined) => (m === null || m === undefined ? "—" : fmtHours(m / 60));
