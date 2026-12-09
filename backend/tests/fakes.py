from app.analysis.schema import RootCauseAnalysis


def fake_analysis(primary_ids=("E11",), support=("E11",), bad=()) -> RootCauseAnalysis:
    return RootCauseAnalysis.model_validate(
        {
            "summary": "Insert into DIM_CUSTOMER violated PK_DIM_CUSTOMER.",
            "severity": "high",
            "severity_rationale": "Production daily load failed.",
            "category": "database_constraint",
            "primary_error": {"code": "ORA-00001", "message": "unique constraint violated", "evidence_ids": list(primary_ids)},
            "hypotheses": [
                {
                    "title": "Duplicate customer keys in source",
                    "explanation": "Source extract contains the same key twice.",
                    "likelihood": "probable",
                    "confidence": 0.8,
                    "supporting_evidence_ids": list(support) + list(bad),
                    "contradicting_evidence_ids": [],
                },
                {
                    "title": "Rerun after partial load",
                    "explanation": "Rows from an earlier partial run are already in the target.",
                    "likelihood": "possible",
                    "confidence": 0.4,
                    "supporting_evidence_ids": ["E14"],
                    "contradicting_evidence_ids": [],
                },
            ],
            "verification_checks": [
                {"hypothesis_index": 0, "check": "Duplicates in source", "how": "SELECT customer_id, count(*) ...", "expected_if_confirmed": "rows > 1"},
                {"hypothesis_index": 7, "check": "bad index", "how": "x", "expected_if_confirmed": "x"},
            ],
            "remediation": [{"step": "Deduplicate in the mapping", "risk": "medium", "requires_approval": True}],
            "prevention": ["Add a duplicate check before the target"],
            "missing_information": ["Reject file"],
            "similar_incident_notes": "",
            "human_review": {"required": False, "reasons": []},
        }
    )
