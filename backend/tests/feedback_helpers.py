"""Shared analysis builders for tests."""

from app.analysis.schema import RootCauseAnalysis


def tablespace_analysis(statement: str, fix: str, feedback_review: str = "", basis: str = "log") -> RootCauseAnalysis:
    return RootCauseAnalysis.model_validate({
        "summary": "Session s_m_LOAD_FACT_SHIPMENT failed writing DW.FACT_SHIPMENT.",
        "severity": "high",
        "severity_rationale": "Production load failed.",
        "category": "resource_exhaustion",
        "primary_error": {"code": "ORA-01653", "message": "ORA-01653: unable to extend table DW.FACT_SHIPMENT by 8192 in tablespace DW_DATA_TS", "evidence_ids": ["E8"]},
        "consequences": [{"evidence_ids": ["E9", "E12"], "explanation": "Writer and session failed because of the insert error."}],
        "root_cause": {
            "statement": statement,
            "evidence_status": "confirmed",
            "evidence_ids": ["E8"],
            "reasoning": [
                {"statement": "Oracle could not extend DW.FACT_SHIPMENT in DW_DATA_TS.", "basis": "log", "evidence_ids": ["E8"]},
                {"statement": "The DBA reports the tablespace already has free space.", "basis": basis, "evidence_ids": []},
            ],
        },
        "alternatives": [],
        "verification_checks": [{"applies_to": -1, "check": "Free space", "how": "SELECT * FROM dba_free_space WHERE tablespace_name='DW_DATA_TS'", "expected_if_confirmed": "no free extents"}],
        "remediation": [{"step": fix, "risk": "medium", "requires_approval": True}],
        "prevention": [],
        "missing_information": [],
        "similar_incident_notes": "",
        "human_review": {"required": False, "reasons": []},
        "feedback_review": feedback_review,
    })


def tablespace_like() -> RootCauseAnalysis:
    return tablespace_analysis("DW_DATA_TS is full.", "Add a datafile.", basis="general_knowledge")
