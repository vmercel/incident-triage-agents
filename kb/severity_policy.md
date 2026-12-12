# Severity policy

## Definitions
SEV-1: customer facing outage or data loss in production. Page the on-call engineer immediately and open a bridge.
SEV-2: degraded production service or imminent risk, for example a certificate expiring within 24 hours.
SEV-3: non production environment, minor or cosmetic issue, or a known low impact error.

## Environment rules
Anything in dev, sandbox, staging, or QA is SEV-3 unless it blocks a release. Production errors with customer impact are SEV-1. If customer impact is unknown, choose SEV-2 and state the uncertainty.

## Report quality
Root cause must cite evidence from the log. If evidence is missing write unknown. Recommended fix must come from a runbook when one exists, otherwise escalate to the on-call engineer.
