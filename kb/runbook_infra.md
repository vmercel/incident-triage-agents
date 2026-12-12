# Infrastructure runbook

## ERR_OOM_KILLED
Symptoms: container restarts with exit code 137, memory limit reached, latency spikes before the kill.
Resolution: raise the container memory limit, inspect heap growth with a profiler, and restart the pod. If the restarts repeat, roll back the last deploy.
Verify: no OOM events for 30 minutes and memory under 80 percent of the limit.

## ERR_DISK_FULL
Symptoms: write failures, database refuses inserts, log shipper stalls.
Resolution: free space by rotating and compressing logs, expand the volume, and check inode usage with df -i. Never delete database WAL files by hand.
Verify: disk usage under 75 percent and writes succeed.
