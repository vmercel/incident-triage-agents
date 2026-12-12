# Past postmortems

## 2026-09 checkout database timeouts
Root cause: connection pool capped at 100 while a new batch job opened 60 long lived connections. Fix: raised max_connections to 200, capped the batch job, restarted the read-replica. Severity SEV-1 because checkout failed for customers.

## 2026-10 payments worker OOM
Root cause: unbounded in memory queue after a downstream slowdown. Fix: bounded the queue, raised the memory limit to 1Gi, added a backpressure alert. Severity SEV-2.

## 2026-11 expired internal certificate
Root cause: manual renewal missed. Fix: automated renewal with cert-manager and a 21 day expiry alert. Severity SEV-2 because only internal services were affected.
