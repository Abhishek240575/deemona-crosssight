import { Placeholder } from "@/components/Placeholder";

export default function Page() {
  return (
    <Placeholder
      title="Investigations"
      status="next"
      purpose="Every Claude investigation run across all incidents: when it ran, on which model, its evidence status, and how re-runs changed the conclusion."
      plan={[
        "A list of all analyses with evidence status (confirmed, probable, possible, insufficient evidence) and model",
        "Filters by status, category and date; links to the incident page where each investigation is shown in full",
        "Comparison of a re-run with the previous run of the same incident",
      ]}
    />
  );
}
