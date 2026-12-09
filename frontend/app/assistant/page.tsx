import { Placeholder } from "@/components/Placeholder";

export default function Page() {
  return (
    <Placeholder
      title="AI Assistant"
      status="later"
      purpose="Ask questions about your incidents in plain language, answered from your tenant's incident history with links to the evidence."
      plan={[
        "Questions such as \"why did the customer load fail three times this week?\", answered with cited incidents",
        "Every answer limited to your own tenant's data, with its AI cost shown in the AI usage dashboard",
      ]}
    />
  );
}
