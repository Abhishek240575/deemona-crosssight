"use client";

import { DeploymentTable } from "@/components/Deployment";

export default function ApprovalsPage() {
  return (
    <>
      <h1>Approval Centre</h1>
      <p className="muted">Repaired mappings that wait for a decision. An approval counts for exactly one file and one PowerCenter folder.</p>
      <div className="panel" style={{ overflowX: "auto" }}><DeploymentTable status="awaiting_approval" empty="Nothing is waiting for approval." /></div>
    </>
  );
}
