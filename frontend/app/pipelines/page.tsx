import { Placeholder } from "@/components/Placeholder";

export default function Page() {
  return (
    <Placeholder
      title="Pipelines"
      status="next"
      purpose="A view per workflow, session or IICS task: how often it fails, why, and whether those failures are resolved."
      plan={[
        "Pipelines as they appear in incidents (workflow, session, task names), with failure counts and top causes",
        "Drill-down to the incidents of one pipeline",
      ]}
      needs={[
        "A pipeline inventory: CrossSight only knows pipelines that have failed and been logged",
        "Successful runs and schedules, so success rate and run duration cannot be shown yet",
      ]}
    />
  );
}
