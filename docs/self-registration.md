# Self-registration

People can ask for a CrossSight account from **Create an account** on the sign-in page.

## What happens

1. The person enters name, work e-mail, organisation (optional), password and confirm password.
   The page shows a live checklist of the password rule: at least 12 characters, at least one
   letter, one number and one symbol. The API enforces the same rule (it is the one that counts),
   and the same rule now applies to password changes and to passwords set by administrators.
2. The request is stored in `registration_requests`. It is **not** a user: no tenant, no role,
   no sign-in. Signing in with that e-mail and password says the request is waiting for approval.
3. A Super Administrator opens **Administration → Registration requests**, chooses the tenant
   (an existing one, or a new empty tenant created for the person) and a role, and approves.
   Super Administrator can never be granted this way. The person can then sign in with the
   password they chose. Rejected requests stay on record; the person may ask again.

## Abuse controls

- Same reply whether or not the e-mail is already known (no account enumeration). The password is
  hashed before any lookup so timing does not tell either.
- Every attempt is written to the audit log as `auth.register` (with the reason when refused);
  approvals add `registration.approve` and `user.create` (via `self_registration`) in the new
  user's tenant; rejections add `registration.reject`.
- Limits, counted from the audit log so they survive restarts on Render's free plan:
  `CROSSSIGHT_REGISTRATION_PER_IP_PER_HOUR` (default 5), `CROSSSIGHT_REGISTRATION_PER_HOUR`
  (default 30, all addresses together) and `CROSSSIGHT_REGISTRATION_MAX_PENDING` (default 100).
- Turn the feature off with `CROSSSIGHT_SELF_REGISTRATION_ENABLED=false` (also off when password
  sign-in is off).

## Not included

- **E-mail verification.** CrossSight has no e-mail service, and the Render free plan has none.
  The administrator's approval is the check instead, so look at the address before approving.
- No CAPTCHA. The per-address limit uses the first `X-Forwarded-For` address, which a client can
  forge; the overall hourly cap and the pending cap still hold.
