import { MappingVersion } from "@/lib/api";

const many = (n: number, word: string) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** What the structural checks of a version found, in a few words. */
export function Checks({ v }: { v: MappingVersion }) {
  if (v.status === "failed") return <span className="badge sev-high">could not be read</span>;
  if (v.errors === null || v.warnings === null) return <span className="muted">not read yet</span>;
  if (!v.errors && !v.warnings) return <span className="muted">nothing found</span>;
  return (
    <>
      {v.errors > 0 && <span className="badge sev-high">{many(v.errors, "error")}</span>}{" "}
      {v.warnings > 0 && <span className="badge sev-medium">{many(v.warnings, "warning")}</span>}
    </>
  );
}
