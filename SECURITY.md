# Security Policy

## Reporting a Vulnerability

Please do **not** open a public GitHub issue for security vulnerabilities. Report vulnerabilities privately via email so they can be verified and patched before public disclosure:

- **Contact**: johnrobertdestiny@gmail.com
- **Expected response**: initial acknowledgement within 48 hours and a remediation update within 7 days.

Please include the affected endpoint or file path, reproduction steps, potential impact, and any suggested mitigation.

## Security Controls

- **Authentication**: SMS login routes (`/api/auth/send_code`, `/api/auth/verify_code`) are disabled by default (`ENABLE_SMS_AUTH=false`) and fail closed unless both `ENABLE_SMS_AUTH=true` and `JWT_SECRET_KEY` are explicitly configured.
- **API Keys & Map Proxy**: Server-side keys (`AMAP_API_KEY`, `AMAP_SECURITY_JS_CODE`, `LLM_API_KEY`, `GEMINI_API_KEY`) are never exposed to browsers. AMap JS security verification routes through the allowlisted server-side `/_AMapService/*` proxy.
- **Rate Limiting & Abuse Protection**: API routes enforce per-IP rate limiting via `slowapi` (keyed on trusted edge headers rather than caller-spoofable leftmost `X-Forwarded-For`), daily quotas, prompt-injection role filtering on `/api/ai_chat`, and concurrency limits.
- **Surface Hardening**: Interactive OpenAPI docs (`/docs`, `/redoc`, `/openapi.json`) are disabled by default (`ENABLE_API_DOCS=false`), internal docs/workspace directories are not broadly mounted, CORS origins are explicitly allowlisted, and baseline HTTP security headers are attached to responses.
