"use client";

import { useState } from "react";
import { DeploymentTable } from "@/components/Deployment";

export default function DeploymentsPage() {
  const [status, setStatus] = useState("");
  return (
    <>
      <h1>Deployment History</h1>
      <p className="muted">An import is done by hand in PowerCenter. It counts as confirmed only when an export made afterwards holds the approved mapping.</p>
      <div className="panel" style={{ overflowX: "auto" }}>
        <label className="row" style={{ marginBottom: 10 }}>Show
          <select value={status} onChange={(e) => setStatus(e.target.value)}>
            <option value="">all deployments</option><option value="awaiting_approval">waiting for approval</option><option value="approved">approved, not started</option>
            <option value="released">started, not confirmed</option><option value="succeeded">import confirmed</option><option value="failed">failed</option>
            <option value="rejected">rejected</option><option value="cancelled">cancelled</option><option value="invalidated">withdrawn</option>
          </select>
        </label>
        <DeploymentTable key={status} status={status} empty={status ? "None with this status." : "No deployment yet. Ask for one from a repair."} />
      </div>
    </>
  );
}
