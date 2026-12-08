# SafarHub operational alerts

Serve this page at `/runbooks/safarhub-operations` in the internal alert UI. Search by service and correlation ID. Keep source text, phone numbers, Telegram IDs, headers, and exception payloads out of logs and traces.

<a id="service-unready"></a>
## Service unready

Check owner database access, schema revision, and broker connection. Restore dependency readiness and verify a synthetic transaction before reopening traffic.

<a id="consumer-lag"></a>
## Consumer lag

Compare ready and unacknowledged deliveries. Confirm worker concurrency and heartbeat, then watch the oldest unhandled event age while the queue drains.

<a id="outbox-delayed"></a>
## Delayed outbox

Check publisher confirms, exchange bindings, and broker credentials. Resume dispatch from the durable outbox and verify the resulting owner state.

<a id="dead-letters"></a>
## Dead letters

Investigate the event type and correlation ID. Verify source authorization before audited replay and confirm the owner handled the original event ID once.

<a id="expiry-delayed"></a>
## Delayed expiry

Compare scheduler time and owner listing revisions. Check overdue requests and search suppression. Redrive overdue expiry commands by listing revision.

<a id="webhook-rejections"></a>
## Webhook rejections

Confirm deployment routing, trust configuration, and Telegram delivery status by checking sanitized error codes. Exercise the webhook using a synthetic fixture.

<a id="erasure-failures"></a>
## Erasure failures

Confirm current authorization suppresses the subject's listings while the erasure job is pending. Check owner purge checkpoints and reconcile the durable erasure journal.

<a id="release-failures"></a>
## Release failures

Review the release ledger for the approved candidate, run ID, digest, previous digest, and outcome. Verify the live digest and readiness before opening traffic. A production recovery uses an explicit operator dispatch for a previously approved candidate.
