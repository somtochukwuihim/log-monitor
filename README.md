# Log Monitor

A small Python tool that scans an application log for database timeout errors, checks whether the service's status endpoint is healthy, and sends a Slack alert when something needs attention.

It mirrors a triage loop a Product Support Engineer runs often: **find the error pattern in the logs, check whether the system is actually down, then tell the team.**

## How it works

```
JSON-lines log ──> count "Database timeout" errors ──> 0 found? ──> exit 0 (nothing to do)
                                  │
                                  ▼
                      check the status API
                                  │
        ┌─────────────────────────┼─────────────────────────┐
        ▼                         ▼                         ▼
  API not healthy          API healthy, count          API healthy, count
  (WARNING/CRITICAL)       >= threshold                < threshold
        │                         │                         │
  Slack alert               Slack alert                 no alert
  (exit 2 or 3)             (exit 2 or 3)               (exit 0)
```

Why two alert conditions? A status endpoint says the service is reachable *right now*. Timeouts in the logs say users were failing *recently*. A service can be up at the moment you check and still be flapping, so a high timeout count is worth flagging even when the API looks healthy.

## Setup

Requires Python 3.9+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone <your-repo-url>
cd log-monitor
uv sync
cp .env.example .env     # then edit .env
```

## Configuration

Settings come from environment variables, or from a `.env` file (never commit `.env`).

| Variable | Default | Meaning |
|---|---|---|
| `SLACK_WEBHOOK_URL` | *(none)* | Slack incoming-webhook URL. If missing, alerts fail with exit code 3. |
| `STATUS_URL` | `https://httpbin.org/status/200` | Endpoint to check. The default is a placeholder; point it at a real status endpoint. |
| `TIMEOUT_THRESHOLD` | `10` | Alert when the timeout count reaches this number, even if the API is healthy. |

The default threshold of 10 is a placeholder. In a real team it should come from a baseline (for example, "we normally see 0-2 per hour") and be tuned to avoid alert fatigue: too low and people ignore the alerts, too high and real problems slip through.

## Usage

```bash
uv run python log_monitor.py <path/to/logfile>
```

The log file must be JSON lines, one object per line:

```json
{"level": "error", "message": "Database timeout for user_id 4502", "timestamp": "2026-08-08T12:00:05Z"}
```

A sample file, `app.log`, is included. It deliberately contains a blank line, truncated JSON, plain text, an error that is not a timeout, a `warning` that mentions timeouts, and a timeout with no timestamp, to show how the tool handles messy input.

## Sample output

**Healthy API, count below threshold** (exit code 0):

```
=== Analyzing Logs from: app.log ===
[ERROR #1] Line 3 | Time: 2026-08-08T12:00:05Z | Details: Database timeout for user_id 4502
[ERROR #2] Line 8 | Time: 2026-08-08T12:01:22Z | Details: Database timeout for user_id 9912
[WARNING] Skipping unparseable JSON line at 10
[WARNING] Skipping unparseable JSON line at 11
[ERROR #3] Line 12 | Time: unknown | Details: Database timeout for user_id 1104
[ERROR #4] Line 13 | Time: 2026-08-08T12:03:10Z | Details: Database timeout for user_id 7730

Analysis complete. Total database timeout errors found: 4

=== Checking Current System Status API ===
System Status: ONLINE. All services are operating normally.
4 timeouts is below the threshold of 10 and the status API is ONLINE. No alert sent.
```

**Status API returning 503** (exit code 2):

```
=== Checking Current System Status API ===
System Status: WARNING. API returned status code 503
Slack alert sent.
```

Slack message: `WARNING: 4 database timeouts found in logs, and the status check returned WARNING.`

**Healthy API, count reaches threshold** (`TIMEOUT_THRESHOLD=4`, exit code 2):

Slack message: `WARNING: 4 database timeouts found in logs (threshold: 4). Status API is ONLINE, so this may be intermittent. Worth investigating.`

**Status API unreachable** (exit code 2 if the alert is delivered):

```
System Status: CRITICAL. Could not reach status API (ConnectionError). Details in monitor.log.
Slack alert sent.
```

### Slack alerts as received

![Slack alerts from test runs](docs/slack-alerts.png)

*Alerts from test runs: `WARNING` (status API returned a non-200 response) and `CRITICAL` (status API unreachable).*

## Exit codes

The exit code lets cron jobs or CI pipelines react to the result.

| Code | Meaning |
|---|---|
| `0` | Nothing to alert on |
| `1` | Bad input: missing argument, file not found, unreadable path |
| `2` | Alert condition found and the Slack alert was delivered |
| `3` | Alert condition found but the Slack alert **failed** |

Check it with `echo $?` (macOS/Linux) or `echo %ERRORLEVEL%` (Windows cmd).

## Logging

Slack delivery failures, status-check errors and successful alerts are written to `monitor.log` with timestamps. A short notice is also printed to the terminal, so a failed alert is never silent.

## Tests

```bash
uv run pytest -v
```

The suite (40 tests) covers log parsing edge cases, the status check, Slack error handling, the alert decision logic and the exit codes. All network calls are mocked, so the tests never contact Slack or a real status endpoint, and they ignore any real `.env` values.

If you rename `log_monitor.py`, update `MODULE_NAME` at the top of `tests/test_log_monitor.py`.

## Known limitations and next improvements

- **No memory between runs.** Running the tool twice on the same log alerts twice. A next step is to track already-alerted timestamps.
- **Offline monitor.** If the machine running the tool has no network, it cannot reach Slack. It logs the failure and exits with code 3, so a scheduler should watch for that code.
- **One error pattern.** Only `Database timeout` is detected. The pattern could be made configurable.
- **Batch, not live.** It analyzes a file once. A live-tail version would need log-rotation handling and alert rate limiting.
- **Placeholder status endpoint and threshold.** See Configuration.

## Project layout

```
log-monitor/
├── log_monitor.py          # the tool
├── app.log                 # sample log with deliberately messy lines
├── tests/
│   └── test_log_monitor.py # pytest suite
├── docs/
│   └── slack-alerts.png    # screenshot of real Slack alerts
├── .env.example            # template for local configuration
├── .gitignore
└── README.md
```

## How this was built

I wrote the first version of this tool (log parsing, Slack alerting with specific error handling, and the status check) as part of my self-study toward a Product Support Engineer role. I then used Claude, an AI assistant, to review it. Claude wrote or rewrote several parts: the restructured alert logic, the threshold alert, the exit codes, the type hints, the pytest suite, the sample log, and this README. I decided which suggestions to adopt, and I ran the pytest suite and the manual tests on my own machine. I can explain every part of the code.
