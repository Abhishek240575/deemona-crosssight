"use client";

// The same rules the server enforces (backend/app/security/password_policy.py). The server's
// check is the one that counts; this list only shows progress while the password is typed.
export function passwordRules(password: string, minLength = 12) {
  return [
    { label: `At least ${minLength} characters`, ok: password.length >= minLength },
    { label: "At least one letter (a–z or A–Z)", ok: /\p{L}/u.test(password) },
    { label: "At least one number (0–9)", ok: /\p{Nd}/u.test(password) },
    { label: "At least one symbol, such as ! @ # $ %", ok: /[^\p{L}\p{N}\s]/u.test(password) },
  ];
}

export const passwordOk = (password: string, minLength = 12) => passwordRules(password, minLength).every((r) => r.ok);

export function PasswordRules({ password, minLength = 12, confirm }: { password: string; minLength?: number; confirm?: string }) {
  const rules = passwordRules(password, minLength);
  if (confirm !== undefined) rules.push({ label: "Both passwords match", ok: password.length > 0 && password === confirm });
  return (
    <ul className="pw-rules" aria-live="polite" aria-label="Password requirements">
      {rules.map((r) => (
        <li key={r.label} className={r.ok ? "ok" : ""}>
          <span aria-hidden="true">{r.ok ? "✓" : "○"}</span> {r.label}
          <span className="sr-only">{r.ok ? " (met)" : " (not met yet)"}</span>
        </li>
      ))}
    </ul>
  );
}
