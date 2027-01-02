import { LevelStatus, ValidationState } from "@/lib/api";

const LEVEL: Record<LevelStatus, [string, string]> = {
  passed: ["passed", "st-resolved"], failed: ["failed", "sev-high"], incomplete: ["not everything checked", "sev-medium"], not_run: ["not run", ""],
};
const STATE: Record<ValidationState, [string, string]> = {
  not_run: ["not validated", ""], failed: ["failed", "sev-high"], static: ["checked, not tested", "sev-medium"], imported: ["imported, not run", "sev-medium"],
  incomplete: ["tested, with gaps", "sev-medium"], validated: ["validated", "st-resolved"],
};
export const LEVELS: [string, string][] = [["V1", "Structure"], ["V2", "Expressions"], ["V3", "Metadata"], ["R", "Regression"], ["V4", "PowerCenter import"], ["V5", "Test run"]];

export function LevelBadge({ status }: { status: LevelStatus }) {
  return <span className={`badge ${LEVEL[status][1]}`}>{LEVEL[status][0]}</span>;
}

export function StateBadge({ state }: { state: ValidationState }) {
  return <span className={`badge ${STATE[state][1]}`}>{STATE[state][0]}</span>;
}
