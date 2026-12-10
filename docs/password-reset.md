# Forgot password (e-mailed reset links)

**Forgot password?** on the sign-in page lets a person choose a new password through a link sent to
their e-mail address. It needs an e-mail service; until one is set, the page tells people to ask an
administrator (who can set a new password under **Administration → Users**).

## What happens

1. The person enters their e-mail on **/forgot-password**. The reply is always the same ("if an
   account with this e-mail can use a password, we have sent it a link"), whether or not the
   address exists, so the page cannot be used to find out who has an account. The e-mail is sent
   after the reply, so timing does not tell either.
2. A link is sent only to an **active user who signs in with a password**. Unknown addresses,
   deactivated users, SSO-only users, users of an SSO-only organisation and registrations still
   waiting for approval get nothing (the audit log records why).
3. The link is `https://<website>/reset-password#token=…`. The token is 32 random bytes; the
   database keeps only its SHA-256, so a database copy cannot reset anyone's password. It is in the
   URL fragment, which browsers never send to a server, and the page removes it from the address
   bar after reading it.
4. The link **works once** and **expires after 30 minutes** (`CROSSSIGHT_PASSWORD_RESET_MINUTES`).
   Asking again replaces the previous link.
5. The new password must meet the usual rule (12+ characters with a letter, a number and a symbol),
   with confirm password and the live checklist. A rejected password does not use up the link.
6. After the reset, **every existing session is signed out**, the old password stops working, a
   lock from failed sign-ins is cleared, and the person is **not** signed in: they go to the
   sign-in page and sign in with the new password.

Reset links are never shown on screen, returned by the API or written to logs or the audit log.

## Rate limits (per hour, counted from the audit log so they survive restarts)

| Setting | Default | Limits |
|---|---|---|
| `CROSSSIGHT_PASSWORD_RESET_PER_IP_PER_HOUR` | 5 | link requests from one IP address |
| `CROSSSIGHT_PASSWORD_RESET_PER_EMAIL_PER_HOUR` | 3 | link requests for one e-mail address |
| `CROSSSIGHT_PASSWORD_RESET_PER_HOUR` | 60 | all link requests together |
| `CROSSSIGHT_PASSWORD_RESET_ATTEMPTS_PER_IP_PER_HOUR` | 10 | tries at setting the new password from one IP |
| `CROSSSIGHT_PASSWORD_RESET_ATTEMPTS_PER_EMAIL_PER_HOUR` | 5 | tries at setting the new password for one account |

As with self-registration, the IP address is the first `X-Forwarded-For` entry, which a client can
forge; the per-e-mail and overall limits hold regardless.

## Audit log

| Action | When |
|---|---|
| `auth.password_reset_request` | every request, with the reason when no link was sent (`unknown_email`, `inactive`, `sso_only_user`, `sso_only_tenant`, `rate_limited`, `email_not_configured`) |
| `auth.password_reset_email` | the e-mail was handed to the provider (`email_sent`) or failed (`send_failed` with the provider's error) |
| `auth.password_reset` | every attempt to set the new password: success, or `unknown_token`, `used_token`, `expired_token`, `weak_password`, `password_mismatch`, `rate_limited` |
| `email.test` | a Super Administrator sent a test e-mail |

## Choosing an e-mail service

**Render's free web services block outbound SMTP ports (25, 465, 587)**, so on the free plan the
e-mail has to go out over an HTTPS API. CrossSight supports:

| `CROSSSIGHT_EMAIL_PROVIDER` | How | Free plan | Works on Render free |
|---|---|---|---|
| `brevo` (recommended) | HTTPS API | 300 e-mails a day; a single verified sender address is enough to start | Yes |
| `resend` | HTTPS API | 100 a day, 3,000 a month; you must own a domain and verify it (DNS records) | Yes |
| `smtp` | any SMTP server | depends on the server | **No** (paid Render instances, Docker, your own server) |

Free-plan figures are the providers' own, checked December 2026; they can change.

### Set up Brevo (about 10 minutes)

1. Create a free account at brevo.com.
2. Add and verify a sender: **Settings → Senders, domains & dedicated IPs → Senders → Add sender**.
   Brevo e-mails that address a code to confirm it. An address on your own domain (for example
   `no-reply@yourcompany.com`, with the domain authenticated in Brevo) is delivered best. A Gmail or
   other free-mail sender works for a trial but is more likely to land in spam.
3. Create an API key: **Settings → SMTP & API → API keys → Generate a new API key**. Copy it.
4. In the Render Dashboard open **crosssight-api → Environment** and add:

   | Key | Value |
   |---|---|
   | `CROSSSIGHT_EMAIL_PROVIDER` | `brevo` |
   | `CROSSSIGHT_EMAIL_API_KEY` | the API key from step 3 |
   | `CROSSSIGHT_EMAIL_FROM` | the verified sender address from step 2 |
   | `CROSSSIGHT_EMAIL_FROM_NAME` | optional, default `CrossSight` |

   Save; Render restarts the API. `CROSSSIGHT_FRONTEND_URL` is already set by the Blueprint and
   is the address the links point to.
5. Sign in as a Super Administrator, open **Administration → E-mail for password resets** and press
   **Send me a test e-mail**. If the provider refuses (wrong key, unverified sender), the error is
   shown there.

For Resend use `CROSSSIGHT_EMAIL_PROVIDER=resend`, a Resend API key, and a sender on the domain you
verified in Resend. For SMTP set `CROSSSIGHT_EMAIL_PROVIDER=smtp`, `CROSSSIGHT_EMAIL_FROM`,
`CROSSSIGHT_SMTP_HOST`, `CROSSSIGHT_SMTP_PORT` (587), `CROSSSIGHT_SMTP_USERNAME`,
`CROSSSIGHT_SMTP_PASSWORD` and `CROSSSIGHT_SMTP_SECURITY` (`starttls`, `ssl` for port 465).

## When e-mail is not set up

- The API logs a warning at start-up naming what is missing.
- **Administration** shows administrators a red notice with the missing setting.
- **/forgot-password** tells people that reset by e-mail is not available and to ask an
  administrator; the API answers `503` and sends nothing. Nothing about any account is revealed.
