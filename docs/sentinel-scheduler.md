# Sentinel hourly scheduler

This workflow calls the existing authenticated, read-only `POST /api/sentinel/run` endpoint every hour at approximately minute 17 UTC. GitHub Actions scheduled runs can be delayed or skipped under load and are not a strict real-time scheduler.

## One-time setup

1. Deploy the backend commit containing `sentinel_history.py` and ensure its PostgreSQL startup migration succeeds.
2. In the GitHub repository **Settings → Secrets and variables → Actions**, configure repository secrets:
   - `SENTINEL_API_URL`: public HTTPS base URL of the Render API (no trailing slash), e.g. `https://your-service.onrender.com`. Do not put a token in the URL.
   - `SENTINEL_EDGE_TOKEN`: the exact value of the Render `EDGE_APPROVAL_TOKEN` environment variable.
3. In GitHub **Actions → Sentinel hourly research scan**, choose **Run workflow** once to verify the endpoint is reachable and the scan is stored.
4. Check `GET /api/sentinel/history` using your authenticated app/API client to confirm snapshots are accumulating.

The scheduler never places trades or sends alerts. A failed scan reports a workflow failure; no fake market observation is stored. Keep the Render service awake and the database reachable or runs may fail. The workflow runs from the repository default branch only. Changing the token on Render requires updating the GitHub secret too.

**Security:** Do not commit credentials, expose tokens in screenshots, or add a public unauthenticated scan trigger. The workflow uses GitHub Actions secrets and an HTTPS request header. This is research automation, not trading automation.
