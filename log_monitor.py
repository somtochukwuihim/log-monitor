import json
import logging
import os
import sys
from typing import Literal, Optional
import requests
from dotenv import load_dotenv

logging.basicConfig(
    filename="monitor.log",
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)

load_dotenv()

Status = Literal["ONLINE", "WARNING", "CRITICAL"]

SLACK_WEBHOOK_URL: Optional[str] = os.getenv("SLACK_WEBHOOK_URL")
STATUS_URL: str = os.getenv("STATUS_URL", "https://httpbin.org/status/200")
TIMEOUT_THRESHOLD: int = int(os.getenv("TIMEOUT_THRESHOLD", "10"))

# Exit codes, so cron/CI can react to the result
EXIT_OK: int = 0              # nothing to alert on
EXIT_BAD_INPUT: int = 1       # usage error, missing file, unreadable path
EXIT_ALERT_SENT: int = 2      # alert condition found and Slack alert delivered
EXIT_ALERT_FAILED: int = 3    # alert condition found but Slack alert failed


def count_db_timeouts(file_path: str) -> int:
    """Return the number of 'Database timeout' errors in a JSON-lines log file."""
    error_count: int = 0

    try:
        with open(file_path, "r") as file:
            for line_number, line in enumerate(file, 1):
                line = line.strip()
                if not line:
                    continue

                try:
                    log_data = json.loads(line)
                except json.JSONDecodeError:
                    print(f"[WARNING] Skipping unparseable JSON line at {line_number}")
                    continue

                if not isinstance(log_data, dict):
                    print(f"[WARNING] Skipping unexpected log format at line {line_number}")
                    continue

                message: str = str(log_data.get("message", ""))
                if log_data.get("level") == "error" and "Database timeout" in message:
                    error_count += 1
                    timestamp = log_data.get("timestamp", "unknown")
                    print(
                        f"[ERROR #{error_count}] Line {line_number} "
                        f"| Time: {timestamp} | Details: {message}"
                    )

    except FileNotFoundError:
        print("Error: File does not exist. Check the file name and path.")
        sys.exit(EXIT_BAD_INPUT)
    except (IsADirectoryError, PermissionError):
        print("Error: Cannot read this path. It may be a directory, or you may lack permission.")
        sys.exit(EXIT_BAD_INPUT)

    return error_count


def check_system_status() -> Status:
    """Ping the status endpoint and return ONLINE, WARNING or CRITICAL."""
    try:
        response = requests.get(STATUS_URL, timeout=5)

        if response.status_code == 200:
            print("System Status: ONLINE. All services are operating normally.")
            return "ONLINE"

        print(f"System Status: WARNING. API returned status code {response.status_code}")
        return "WARNING"

    except requests.exceptions.RequestException as e:
        logging.error(f"Status check failed for {STATUS_URL}: {e}")
        print(
            f"System Status: CRITICAL. Could not reach status API "
            f"({type(e).__name__}). Details in monitor.log."
        )
        return "CRITICAL"


def slack_alert(message: str) -> bool:
    """Send a message to Slack. Returns True on success, False on failure."""
    if not SLACK_WEBHOOK_URL:
        logging.error("Slack alert FAILED: SLACK_WEBHOOK_URL is not set.")
        print("Slack alert FAILED: SLACK_WEBHOOK_URL is not set. See monitor.log.")
        return False

    payload = {"text": message}
    try:
        response = requests.post(SLACK_WEBHOOK_URL, json=payload, timeout=5)
        response.raise_for_status()
        logging.info("Slack alert sent successfully.")
        print("Slack alert sent.")
        return True

    except requests.exceptions.ConnectTimeout:
        logging.error("Slack alert FAILED: Could not connect to Slack (network/DNS issues).")
    except requests.exceptions.ReadTimeout:
        logging.error("Slack alert FAILED: Connected, but Slack did not respond in time.")
    except requests.exceptions.ConnectionError:
        logging.error("Slack alert FAILED: Could not connect (no internet, bad URL, or DNS failure).")
    except requests.exceptions.HTTPError as e:
        logging.error(f"Slack alert FAILED: Slack rejected the request: {e}")
    except requests.exceptions.RequestException as e:
        logging.error(f"Slack alert FAILED: Unexpected request error: {e}")

    print("Slack alert FAILED. See monitor.log for details.")
    return False


def main() -> int:
    """Run the check. Returns an exit code (see EXIT_* constants)."""
    log_file_path: str = sys.argv[1]

    print(f"\n=== Analyzing Logs from: {log_file_path} ===")
    count: int = count_db_timeouts(log_file_path)
    print(f"\nAnalysis complete. Total database timeout errors found: {count}")

    if count == 0:
        print("No database timeouts found. Nothing to alert on.")
        return EXIT_OK

    print("\n=== Checking Current System Status API ===")
    status: Status = check_system_status()

    if status != "ONLINE":
        message = (
            f"{status}: {count} database timeouts found in logs, "
            f"and the status check returned {status}."
        )
    elif count >= TIMEOUT_THRESHOLD:
        message = (
            f"WARNING: {count} database timeouts found in logs "
            f"(threshold: {TIMEOUT_THRESHOLD}). Status API is ONLINE, "
            f"so this may be intermittent. Worth investigating."
        )
    else:
        print(
            f"{count} timeouts is below the threshold of {TIMEOUT_THRESHOLD} "
            f"and the status API is ONLINE. No alert sent."
        )
        return EXIT_OK

    delivered: bool = slack_alert(message)
    return EXIT_ALERT_SENT if delivered else EXIT_ALERT_FAILED


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("Error: Missing input")
        print(f"Usage: python {os.path.basename(sys.argv[0])} <path/to/logfile>")
        sys.exit(EXIT_BAD_INPUT)
    sys.exit(main())
