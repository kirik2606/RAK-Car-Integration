# RAK Car Integration 2.0.1-rc.6

Correct the resource hub URL to https://services.tecel.ru/prod/das/Control. Owner confirmed the same browser behavior as old SignalR hub (Connection ID required and GET negotiate HTTP 405); RC4/RC5 404s were on the incomplete DAS base. Restore normal negotiate then WebSocket with Authorization header and connection token as id. Default TLS trust roots load off the event loop, with verification unchanged. Preserve Passport, assigned HA identity, keep_offline, safe logs and command policy. Synthetic tests only; authenticated live owner test required.
