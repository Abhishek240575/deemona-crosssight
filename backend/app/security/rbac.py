"""Roles and what each may do. The API checks permissions, never role names, so the matrix
below is the single place to change who can do what."""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    SUPER_ADMIN = "super_admin"
    TENANT_ADMIN = "tenant_admin"
    ANALYST = "data_engineering_analyst"
    OPERATOR = "etl_operations_operator"
    AUDITOR = "read_only_auditor"


ROLE_LABELS = {
    Role.SUPER_ADMIN: "Super Administrator",
    Role.TENANT_ADMIN: "Tenant Administrator",
    Role.ANALYST: "Data Engineering Analyst",
    Role.OPERATOR: "ETL Operations Operator",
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
    SLA_MANAGE = "sla:manage"  # configure pipeline SLAs, owners and escalation rules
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
        }
    ),
    Role.OPERATOR: frozenset(
        {
            Perm.INCIDENTS_READ, Perm.INCIDENTS_CREATE, Perm.INCIDENTS_ANALYZE, Perm.INCIDENTS_RESOLVE,
            Perm.CONNECTORS_READ, Perm.CONNECTORS_USE,
        }
    ),
    Role.AUDITOR: frozenset(
        {Perm.INCIDENTS_READ, Perm.CONNECTORS_READ, Perm.USERS_READ, Perm.AUDIT_READ, Perm.USAGE_READ}
    ),
}


def has_perm(role: str, perm: Perm) -> bool:
    try:
        return perm in PERMISSIONS[Role(role)]
    except ValueError:
        return False
