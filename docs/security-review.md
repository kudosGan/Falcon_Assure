# Security review (self-review, 2026-12-23)

## Fixed during the review
- A role with user management could grant or manage more permissions than it held.
- MFA guesses did not count toward lockout.
- A required password reset was not enforced.
- Demo mode was on by default.
- Audit entries without an organization failed to insert (failed sign-ins for unknown emails).

## Covered by tests
Cross-tenant read, change and linking; database-level isolation; unprivileged app role; append-only audit;
CSRF; lockout; MFA; attribute limits; upload validation; CSV formula injection.

## Open before real customers
- Independent penetration test; this review was done by the author of the code.
- MFA secrets are stored unencrypted in the database.
- Rate limits are per process and reset on restart.
- No antivirus scan of uploads.
- No self-service password reset by email.
- No Content-Security-Policy header yet.
- SMTP without authentication or TLS.
- A slow AI call holds a database connection for its duration.

## Added later the same day
- The Stripe webhook has no session; it trusts only an HMAC signature with a 300 second window (tested).
- CORS allows one origin (`APP_ORIGIN`) with credentials; CSRF tokens are still required.
