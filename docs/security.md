# Security

What protects CrossSight, how each part is tested, and what isn't covered. Gaps are also in [known-limitations.md](known-limitations.md).
These are the project's own tests. No outside party has tested CrossSight.

## Controls

| Requirement | How | Tested in |
|---|---|---|
| Sign-in | Passwords (scrypt) or OpenID Connect per tenant. Signed 8-hour tokens that end when a user, role or password changes | `test_security.py`, `test_sso.py` |
| Roles | Six roles. Every route checks a permission, and refusals are audited | `test_tenant_separation.py` |
| Tenant separation | The tenant comes from the signed-in user. Every query filters by it, and mapping tables also have foreign keys with the tenant in them | `test_tenant_separation.py` |
| Secrets | Passwords, webhook addresses, SSO secrets and mapping files encrypted (Fernet). Ingestion and reset tokens stored as hashes | `test_security.py`, `test_mapping_store.py`, `test_ingestion.py` |
| Transport | HTTPS at the host, HSTS, TLS to Neon | Settings, not a test |
| Uploads | Size, type, archive depth and unpacked size limited. XML entities refused. Nothing written to disk | `test_extract.py`, `test_mapping_store.py` |
| Redaction | Credentials removed from every request to Claude | `test_redact.py` |
| Request limits | Per person or address, with stricter ones for sign-in, registration, reset and ingestion | `test_throttle.py` |
| Audit | Append-only audit log and deployment history, enforced by the database | `test_deployments.py`, `test_security.py` |
| Deployment approval | Bound to one SHA-256, environment and folder. Second person for production, two approvers for high risk | `test_deployments.py`, `test_benchmark.py` |
| Outgoing calls | Webhooks only over HTTPS to public addresses | `test_remediation.py` |

### Tenant separation test

`test_tenant_separation.py` reads the list of routes from the application, so a new route can't be forgotten. For every route that names
a record, a user of another tenant must get 403 or 404 and no row may change. Ids in request bodies and filters, lists and reports are tried
too. Eight routes work without a sign-in, all for signing in, registering, resetting a password or health.

## Prompt injection

Logs, mapping names, expressions and comments can hold text written to steer Claude. The defence doesn't depend on Claude noticing it:

1. Customer text stands in named blocks, and can't close a block or open another.
2. The system prompt says that those blocks are data.
3. Claude has no tools that act. The worst it can return is a wrong answer in a fixed schema.
4. Code checks the answer: citations, scope, exact old values, faults removed, nothing else changed.
5. A person approves the exact file.

The website shows such text as text and never as HTML.

### Found and fixed while testing

| Finding | Effect | Fix |
|---|---|---|
| Log text went into the prompt without escaping | A log line could end the evidence block and pose as an engineer's finding, which the analysis trusts more | `analysis/untrusted.py`, used by every prompt |
| A repair could include a second, unrelated change in the same transformation | The change was listed for the reviewer but nothing refused it | `_unneeded` in `mapping/repair/verify.py` |
| No general request limit | One account could keep the API busy | `security/throttle.py` |

These tests script Claude's answers. Whether the real model resists such text has not been measured.

## Data that leaves CrossSight

| To | What |
|---|---|
| Claude API | Selected log lines, run facts, similar incidents of the same tenant, and the affected part of a mapping, after redaction. Host names, user names and data values in log lines **are** sent |
| Informatica | Sign-in and read requests, and a task start after approval |
| Your webhooks, Resend | Notification texts, e-mail addresses for password resets |

## What to settle before customer data goes in

1. A data processing agreement that names Anthropic, Render and Neon, with their regions.
2. Whether logs may hold personal data, and how long they are kept. CrossSight has no automatic deletion.
3. Who holds the encryption key.
4. An independent penetration test.

## When something happens

Suspend the user or tenant under **Administration**, which ends their sessions. Revoke ingestion tokens under **Ingestion**. Change
`CROSSSIGHT_SECRET_KEY` to sign everyone out. Read the **Audit log**, which shows who did what from which address. The address comes from a
header that a caller can influence, so treat it as a hint.
