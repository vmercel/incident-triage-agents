# Database runbook

## ERR_DB_TIMEOUT
Symptoms: queries exceed 5000 ms, services reading from the replica return HTTP 503, connection pool usage above 90 percent.
Resolution: check connection pool max_connections and restart the read-replica. Look for long-running transactions in pg_stat_activity and terminate the blocking session. If replica lag is above 30 seconds, fail reads over to the primary.
Verify: p95 query latency under 200 ms and pool usage under 70 percent for 15 minutes.

## Connection pool exhaustion
Cause: leaked connections or a traffic spike. Raise max_connections only after confirming memory headroom on the database host. Add pool timeouts and idle connection reaping in the client.

## Replica lag
Cause: heavy writes or a long running analytics query on the replica. Pause analytics jobs, check replication slots, and consider promoting a fresh replica.
