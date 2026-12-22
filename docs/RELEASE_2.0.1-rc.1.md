# RAK Car Integration 2.0.1-rc.1

Status: review candidate; not a stable release and not a production-readiness claim.

## Included
- Tecel Passport and resource hub base URLs from the provider's written guidance.
- Home Assistant-assigned Tecel client Type.
- Own application identity and installation-scoped random identifier; metadata gathered from the installed integration and runtime OS.
- Persistent identifier shared by config validation and entry setup.
- Synthetic regression coverage for endpoint selection and client metadata.

## Review limitations
- Passport suffixes, legacy token fields, hub authorization details, method payloads and field semantics remain provisional pending provider confirmation.
- No live vehicle commands or live account validation were performed.
- The candidate keeps the existing Python WebSocket transport; provider's recommended Python SignalR approach is still to be confirmed.
- No increased polling, automatic command replay, or changes to other providers are included.

## Test evidence
The candidate is built and exercised by the offline core regression, repository validation, exact Home Assistant Core import, entry/registry lifecycle and synthetic provider-flow checks. The SHA-256 checksum accompanies the package artifact.

Install only in a test Home Assistant instance after reviewing the limitations above. Do not treat this candidate as a stable update.
