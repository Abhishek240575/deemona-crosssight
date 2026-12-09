import { Placeholder } from "@/components/Placeholder";

export default function Page() {
  return (
    <Placeholder
      title="Remediation"
      status="later"
      purpose="Acting on an investigation: tracking the recommended fix steps, approvals for risky steps, and whether the fix worked."
      plan={[
        "Remediation tasks created from an investigation's recommended steps, with owners and approval for high-risk steps",
        "Effectiveness: whether the same failure came back after the fix",
        "Optional re-run of the failed job through the IICS API, only after explicit approval",
      ]}
      needs={["Remediation tasks, owners and outcomes are not recorded yet; only free-text resolution notes are"]}
    />
  );
}
