SYNTHETIC_INCIDENTS = [
    {
        "demo_key": "demo-checkout-null-pointer-v2.14.0",
        "title": "Checkout API returning 500 after deployment",
        "description": "After deploying checkout-service v2.14.0, customers could not complete purchases. Requests to /api/checkout returned HTTP 500. The issue started immediately after deployment and affected all regions.",
        "affected_service": "checkout-service",
        "severity": "critical",
        "error_logs": "2026-04-01T10:12:03Z ERROR checkout-service NullPointerException at PaymentMapper.toDto(PaymentMapper.java:42)\n2026-04-01T10:12:03Z ERROR checkout-service Failed to process checkout request id=chk_19302 user=8821\nCaused by: java.lang.NullPointerException: paymentMethod is null",
    },
    {
        "demo_key": "demo-checkout-missing-payment-method",
        "title": "Checkout API 500 due to missing payment method field",
        "description": "Checkout requests intermittently failed with 500 errors when users selected a saved card. Error traces pointed to null payment method mapping in checkout-service.",
        "affected_service": "checkout-service",
        "severity": "high",
        "error_logs": "ERROR checkout-service NullPointerException paymentMethod is null at PaymentMapper.toDto\nHTTP 500 POST /api/checkout\nObserved after config change to payment provider response schema",
    },
    {
        "demo_key": "demo-auth-pool-exhaustion",
        "title": "Auth service login latency spike and timeouts",
        "description": "Users reported slow logins and occasional 504 gateway timeouts. Auth-service p95 latency increased from 200ms to 8s. Database CPU was normal but connection pool exhaustion was observed.",
        "affected_service": "auth-service",
        "severity": "high",
        "error_logs": "WARN auth-service HikariPool-1 - Connection is not available, request timed out after 30000ms\nERROR auth-service Timeout acquiring DB connection\nINFO  gateway 504 POST /login upstream timeout",
    },
    {
        "demo_key": "demo-email-worker-template-payload",
        "title": "Email worker stuck processing backlog",
        "description": "Transactional emails were delayed by 45 minutes. The email-worker queue depth kept growing. Worker logs showed repeated retries on malformed template payloads.",
        "affected_service": "email-worker",
        "severity": "medium",
        "error_logs": "ERROR email-worker template render failed: missing variable 'order_total'\nERROR email-worker job retry 5/5 exceeded for message_id=em_9921\nWARN  queue depth=18422 growing",
    },
]

SYNTHETIC_FEEDBACK = {
    "Checkout API returning 500 after deployment": {
        "outcome": "worked",
        "root_cause": "Null pointer in PaymentMapper when payment provider response omitted paymentMethod; deployment v2.14.0 assumed field was always present.",
        "fix_applied": "Rolled back to v2.13.9, added null-safe mapping and schema validation for payment provider response, then redeployed hotfix v2.14.1.",
        "investigation_steps": "Checked deploy timeline, inspected 500 stack traces, compared provider response schema before/after deploy, reproduced with saved-card checkout.",
        "notes": "Verified in production after canary. Error rate returned to baseline.",
    },
    "Checkout API 500 due to missing payment method field": {
        "outcome": "worked",
        "root_cause": "Payment provider schema change removed paymentMethod in some saved-card responses; mapper did not handle null.",
        "fix_applied": "Added defensive null handling and contract test for provider payload; backfilled missing mapping defaults.",
        "investigation_steps": "Reviewed traces, captured sample payloads, added failing unit test, deployed patch.",
        "notes": "Synthetic but realistic resolution record.",
    },
    "Auth service login latency spike and timeouts": {
        "outcome": "failed",
        "root_cause": "Suspected database slowness (incorrect).",
        "fix_applied": "Scaled database instance size.",
        "investigation_steps": "Checked DB CPU and slow query log.",
        "notes": "Scaling DB did not help because the real issue was connection pool leak in app code. Keep as negative signal.",
    },
    "Email worker stuck processing backlog": {
        "outcome": "worked",
        "root_cause": "Malformed template payload missing order_total caused endless retries and blocked queue workers.",
        "fix_applied": "Added payload validation, dead-lettered malformed jobs, patched template producer to always include order_total.",
        "investigation_steps": "Inspected queue depth, sampled failed jobs, reproduced template render with missing field.",
        "notes": "Backlog drained after DLQ and fix.",
    },
}
