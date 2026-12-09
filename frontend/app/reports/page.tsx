import { Placeholder } from "@/components/Placeholder";

export default function Page() {
  return (
    <Placeholder
      title="Reports"
      status="next"
      purpose="Downloadable reports built from the same data as the dashboards, as PDF and CSV."
      plan={[
        "Individual investigation report",
        "Daily summary, weekly operational and monthly platform health reports",
        "Recurring failure and root cause analysis reports",
        "SLA performance and remediation effectiveness reports (these depend on data that is not recorded yet, and will say so)",
      ]}
    />
  );
}
