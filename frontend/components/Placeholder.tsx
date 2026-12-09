// A section that is not built yet. It says so plainly, says when, and says what it will need.
export function Placeholder({
  title,
  status,
  purpose,
  plan,
  needs,
}: {
  title: string;
  status: "next" | "later";
  purpose: string;
  plan: string[];
  needs?: string[];
}) {
  return (
    <>
      <h1>{title}</h1>
      <div className="banner warn">
        <strong>Not built yet.</strong>{" "}
        {status === "next"
          ? "This section is planned for an upcoming update of the enterprise layers."
          : "This section belongs to a later phase. Nothing on this page is live, and no numbers are shown until real data exists."}
      </div>
      <div className="panel">
        <h2>What it is for</h2>
        <p>{purpose}</p>
        <h3>Planned</h3>
        <ul>{plan.map((p) => <li key={p}>{p}</li>)}</ul>
        {needs && needs.length > 0 && (
          <>
            <h3>What CrossSight does not record yet</h3>
            <ul>{needs.map((n) => <li key={n}>{n}</li>)}</ul>
          </>
        )}
      </div>
    </>
  );
}
