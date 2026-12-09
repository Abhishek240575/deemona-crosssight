from app.analysis.schema import RootCauseAnalysis


def fake_analysis(primary_ids=("E11",), support=("E11",), bad=(), status="confirmed") -> RootCauseAnalysis:
    return RootCauseAnalysis.model_validate(
        {
            "summary": "Insert into DIM_CUSTOMER violated PK_DIM_CUSTOMER, so session s_m_LOAD_DIM_CUSTOMER failed.",
            "severity": "high",
            "severity_rationale": "Production daily load failed.",
            "category": "database_constraint",
            "primary_error": {"code": "ORA-00001", "message": "ORA-00001: unique constraint (DW.PK_DIM_CUSTOMER) violated", "evidence_ids": list(primary_ids)},
            "consequences": [
                {"evidence_ids": ["E12", "E13"], "explanation": "The writer stopped because of the database error."},
                {"evidence_ids": ["E15"], "explanation": "Session status reflects the writer failure."},
            ],
            "root_cause": {
                "statement": "Rows inserted into DIM_CUSTOMER duplicate an existing CUSTOMER_KEY, violating primary key DW.PK_DIM_CUSTOMER.",
                "evidence_status": status,
                "evidence_ids": list(support) + list(bad),
                "reasoning": [
                    {"statement": "Oracle rejected the insert with ORA-00001 on DW.PK_DIM_CUSTOMER.", "basis": "log", "evidence_ids": ["E11"]},
                    {"statement": "ORA-00001 means a row with the same key already exists or the batch contains it twice.", "basis": "general_knowledge", "evidence_ids": []},
                ],
            },
            "alternatives": [
                {
                    "title": "Rows left by an earlier partial run",
                    "explanation": "A previous run may have committed some rows before failing.",
                    "evidence_strength": "weak",
                    "supporting_evidence_ids": ["E14"],
                    "contradicting_evidence_ids": [],
                },
            ],
            "verification_checks": [
                {"applies_to": -1, "check": "Duplicates in source", "how": "SELECT customer_id, count(*) ...", "expected_if_confirmed": "rows > 1"},
                {"applies_to": 7, "check": "bad index", "how": "x", "expected_if_confirmed": "x"},
            ],
            "remediation": [{"step": "Deduplicate in the mapping", "risk": "medium", "requires_approval": True}],
            "prevention": ["Add a duplicate check before the target"],
            "missing_information": ["Reject file"],
            "similar_incident_notes": "",
            "human_review": {"required": False, "reasons": []},
        }
    )
