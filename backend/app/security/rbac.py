"""Roles and what each may do. The API checks permissions, never role names, so the matrix
below is the single place to change who can do what."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    SUPER_ADMIN = "super_admin"
    TENANT_ADMIN = "tenant_admin"
    ANALYST = "data_engineering_analyst"
    OPERATOR = "etl_operations_operator"
    APPROVER = "change_approver"
    AUDITOR = "read_only_auditor"


ROLE_LABELS = {
    Role.SUPER_ADMIN: "Super Administrator",
    Role.TENANT_ADMIN: "Tenant Administrator",
    Role.ANALYST: "Data Engineering Analyst",
    Role.OPERATOR: "ETL Operations Operator",
    Role.APPROVER: "Change Approver",
    Role.AUDITOR: "Read-only Auditor",
}


class Perm(StrEnum):
    INCIDENTS_READ = "incidents:read"
    INCIDENTS_CREATE = "incidents:create"  # upload, paste, import from a connector
    INCIDENTS_ANALYZE = "incidents:analyze"  # run or re-run the Claude analysis (costs money)
    INCIDENTS_RESOLVE = "incidents:resolve"
    INCIDENTS_DELETE = "incidents:delete"
    CONNECTORS_READ = "connectors:read"
    CONNECTORS_USE = "connectors:use"  # test, list failed jobs
    CONNECTORS_MANAGE = "connectors:manage"  # create, delete, set credentials
    USERS_READ = "users:read"
    USERS_MANAGE = "users:manage"
    SSO_MANAGE = "sso:manage"  # configure the tenant's identity provider and group-to-role mapping
    REMEDIATION_PROPOSE = "remediation:propose"  # propose actions, record verification outcomes
    REMEDIATION_APPROVE = "remediation:approve"  # approve (and thereby execute) or reject actions
    REMEDIATION_SETTINGS = "remediation:settings"  # notification / ticket webhooks
    MAPPINGS_READ = "mappings:read"  # browse mappings and download the stored exports
    MAPPINGS_UPLOAD = "mappings:upload"  # store a mapping export as a new version
    MAPPINGS_REPAIR = "mappings:repair"  # have a repair proposed (costs money); never deploys anything
    MAPPINGS_DEPLOY = "mappings:deploy"  # request a deployment, take the approved file, record what PowerCenter gave back
    MAPPINGS_APPROVE = "mappings:approve"  # approve or reject a deployment that someone else asked for
    ASSISTANT_USE = "assistant:use"  # ask the AI Assistant about the tenant's incidents (costs money)
    SLA_MANAGE = "sla:manage"  # configure pipeline SLAs, owners and escalation rules
    INGESTION_MANAGE = "ingestion:manage"  # create and revoke ETL ingestion tokens, retry ingestion jobs
    AUDIT_READ = "audit:read"
    USAGE_READ = "usage:read"  # AI usage and cost dashboard
    TENANTS_MANAGE = "tenants:manage"  # create tenants, act across tenants


_ALL = frozenset(Perm)
_ADMIN = _ALL - {Perm.TENANTS_MANAGE}

PERMISSIONS: dict[Role, frozenset[Perm]] = {
    Role.SUPER_ADMIN: _ALL,
    Role.TENANT_ADMIN: _ADMIN,
    Role.ANALYST: frozenset(
        {
            Perm.INCIDENTS_READ, Perm.INCIDENTS_CREATE, Perm.INCIDENTS_ANALYZE, Perm.INCIDENTS_RESOLVE,
            Perm.CONNECTORS_READ, Perm.CONNECTORS_USE, Perm.CONNECTORS_MANAGE, Perm.SLA_MANAGE,
            Perm.MAPPINGS_READ, Perm.MAPPINGS_UPLOAD, Perm.MAPPINGS_REPAIR, Perm.MAPPINGS_DEPLOY, Perm.MAPPINGS_APPROVE,
            Perm.REMEDIATION_PROPOSE, Perm.REMEDIATION_APPROVE, Perm.ASSISTANT_USE,
        }
    ),
    Role.OPERATOR: frozenset(
        {
            Perm.INCIDENTS_READ, Perm.INCIDENTS_CREATE, Perm.INCIDENTS_ANALYZE, Perm.INCIDENTS_RESOLVE,
            Perm.CONNECTORS_READ, Perm.CONNECTORS_USE, Perm.REMEDIATION_PROPOSE, Perm.ASSISTANT_USE,
            Perm.MAPPINGS_READ, Perm.MAPPINGS_UPLOAD, Perm.MAPPINGS_REPAIR, Perm.MAPPINGS_DEPLOY,
        }
    ),
    # Decides on changes other people propose; cannot propose, create or configure anything.
    Role.APPROVER: frozenset(
        {Perm.INCIDENTS_READ, Perm.CONNECTORS_READ, Perm.REMEDIATION_APPROVE, Perm.AUDIT_READ, Perm.ASSISTANT_USE,
         Perm.MAPPINGS_READ, Perm.MAPPINGS_APPROVE}
    ),
    Role.AUDITOR: frozenset(
        {Perm.INCIDENTS_READ, Perm.CONNECTORS_READ, Perm.USERS_READ, Perm.AUDIT_READ, Perm.USAGE_READ,
         Perm.ASSISTANT_USE, Perm.MAPPINGS_READ}
    ),
}


def has_perm(role: str, perm: Perm) -> bool:
    try:
        return perm in PERMISSIONS[Role(role)]
    except ValueError:
        return False
