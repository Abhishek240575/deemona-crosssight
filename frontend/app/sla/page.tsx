import { Placeholder } from "@/components/Placeholder";

export default function Page() {
  return (
    <Placeholder
      title="SLA & Business Impact"
      status="later"
      purpose="Whether data arrived on time for the people who depend on it, and what late or failed loads cost the business."
      plan={[
        "SLA targets per pipeline (deadline, maximum delay)",
        "Breach tracking and SLA compliance over time",
        "Business services and reports linked to pipelines, to show who is affected",
      ]}
      needs={[
        "SLA targets: none are configured anywhere yet",
        "The time a job failed and the time its data was recovered (CrossSight records when an incident was logged and marked resolved)",
        "A mapping from pipelines to business services, reports or consumers",
      ]}
    />
  );
}
