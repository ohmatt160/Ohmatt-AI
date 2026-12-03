# Mono Live Bank Connection

Mono Connect is enabled only when the backend has both Mono application keys and `MONO_ENABLED=true`. The secret key must remain server-side. The public key is returned by the authenticated `/api/v1/bank/connect` endpoint for the browser widget; it is not a substitute for the secret.

## Hugging Face Space secrets

Configure these as Space variables/secrets in the backend deployment, then restart or redeploy the Space:

- `MONO_ENABLED=true`
- `MONO_SECRET_KEY`: the live app secret key; store as a secret.
- `MONO_PUBLIC_KEY`: the matching live app public key. This is not secret, but keep it configured server-side so the backend controls which app the widget initializes.
- `MONO_WEBHOOK_SECRET`: the webhook secret generated when the webhook URL is registered in Mono.
- `MONO_APP_ID`: the Mono Connect app ID, used to reject events for another app.
- `MONO_BASE_URL=https://api.withmono.com` unless Mono has instructed otherwise.
- `MONO_AUTO_SYNC_INTERVAL_MINUTES=60` (minimum 5 minutes; current default is hourly).
- `MONO_SYNC_WORKER_INTERVAL_SECONDS=15`.
- `BANK_TOKEN_ENCRYPTION_KEY`: a stable Fernet key generated for this environment. Keep it backed up and unchanged; losing or rotating it without a migration makes linked accounts unreadable and requires reconnecting them.

Generate the Fernet key once in a trusted environment with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`, then save it directly as a Hugging Face Space secret. Do not commit the generated value.

Register this webhook URL in the Mono dashboard: `https://<backend-host>/api/v1/webhooks/mono`. Copy the webhook secret Mono generates into `MONO_WEBHOOK_SECRET`, set the app ID, and redeploy/restart the backend. The dashboard's webhook delivery test should receive HTTP 200. The backend worker only starts when Mono is enabled and the secret key and webhook secret are present.

Never put the Mono secret key in Vercel variables, `VITE_*` frontend variables, source files, logs, screenshots, or chat. Do not send it to collaborators through source control. Keep the live and test keys distinct.

## Verify before inviting users

1. Confirm the Mono dashboard app is in live mode, has the intended account types/scopes enabled, and has sufficient wallet balance for live API calls.
2. Sign in to Ohmatt AI, choose Nigeria, and confirm Mono appears in the available providers.
3. Connect only an account you control and have explicitly consented to use for production verification.
4. Confirm the connection appears once, the bank/institution and masked account are correct, balances use the bank-reported currency, and transactions sync without duplicates or missing pages.
5. Test manual sync, disconnect, reconnect, and the user's data deletion/privacy flows. Review backend logs to ensure credentials, authorization codes, and full account identifiers are not logged.
6. If Mono reports data as still processing, wait and retry sync; do not treat an unavailable balance or incomplete transaction history as a successful full sync.

Do not claim every bank, balance, or historical transaction is available until verified for the connected institution/account. Live access alone does not prove successful product operation.

## Current integration boundary

The browser widget returns a short-lived authorization code; the web app sends it to the authenticated backend exchange route, where it is exchanged using the server-side secret. The backend then fetches account data and the paginated transaction history. The generated reference is opaque and must not contain user identifiers.

Mono's real-time flow is refresh-then-notify: our backend requests a refresh using the documented `x-realtime: true` header; Mono then reports job/account status by webhook. The webhook durably queues only allowlisted metadata, not the PII-rich raw payload. A worker fetches the latest account/transactions from Mono and upserts them into our database. It does not assume each bank transaction arrives as a complete webhook payload.

The backend verifies `mono-webhook-secret` using constant-time comparison, validates the app when an app ID is present, deduplicates events, acknowledges after durable persistence, and retries processing failures. Account IDs are encrypted at rest using `BANK_TOKEN_ENCRYPTION_KEY`; a keyed lookup digest supports webhook-to-connection matching without decrypting database search columns. Local disconnect is immediate, and Mono unlinking is queued/retried.

The periodic reconciliation cadence defaults to hourly, not instantaneous. Mono enforces a five-minute per-account real-time refresh interval; actual transaction freshness depends on bank and Mono availability. A user's manual sync starts a refresh and the UI shows a syncing state while the webhook-driven worker retrieves the new data.
