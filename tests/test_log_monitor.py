"""Tests for the log monitor script.

Put this file in a `tests/` folder next to the script and run:

    uv run pytest -v

No test touches the real network or Slack. In every test, requests.get and
requests.post are replaced with a recorder (see the `net` fixture below).
"""

import importlib
import json
import subprocess
import sys
from pathlib import Path

import pytest
import requests

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

# The script's filename WITHOUT ".py". Change this if you rename the script.
MODULE_NAME = "log_monitor"  # script filename WITHOUT ".py"; change if you rename the script
lm = importlib.import_module(MODULE_NAME)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

class FakeResponse:
    """Stands in for requests.Response."""

    def __init__(self, status_code: int = 200) -> None:
        self.status_code = status_code

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise requests.exceptions.HTTPError(f"{self.status_code} error")


class NetworkRecorder:
    """Replaces requests.get / requests.post and records every call.

    Set get_result / post_result to a FakeResponse to return it,
    or to an exception instance to have the call raise it.
    """

    def __init__(self) -> None:
        self.get_calls: list[dict] = []
        self.post_calls: list[dict] = []
        self.get_result = FakeResponse(200)
        self.post_result = FakeResponse(200)

    @staticmethod
    def _resolve(result):
        if isinstance(result, BaseException):
            raise result
        return result

    def get(self, url, **kwargs):
        self.get_calls.append({"url": url, **kwargs})
        return self._resolve(self.get_result)

    def post(self, url, **kwargs):
        self.post_calls.append({"url": url, **kwargs})
        return self._resolve(self.post_result)

    @property
    def slack_text(self) -> str:
        return self.post_calls[0]["json"]["text"]


def timeout_line(user_id: int = 1) -> str:
    return json.dumps(
        {
            "level": "error",
            "message": f"Database timeout for user_id {user_id}",
            "timestamp": "2026-08-08T12:00:00Z",
        }
    )


def write_log(tmp_path: Path, lines: list[str], name: str = "app.log") -> Path:
    path = tmp_path / name
    path.write_text("\n".join(lines) + "\n")
    return path


def run_main(monkeypatch: pytest.MonkeyPatch, log_path: Path) -> int:
    monkeypatch.setattr(sys, "argv", [f"{MODULE_NAME}.py", str(log_path)])
    return lm.main()


@pytest.fixture(autouse=True)
def net(monkeypatch: pytest.MonkeyPatch) -> NetworkRecorder:
    """Runs for every test: blocks real HTTP and pins the config values."""
    recorder = NetworkRecorder()
    monkeypatch.setattr(requests, "get", recorder.get)
    monkeypatch.setattr(requests, "post", recorder.post)
    monkeypatch.setattr(lm, "SLACK_WEBHOOK_URL", "https://hooks.slack.test/fake")
    monkeypatch.setattr(lm, "STATUS_URL", "https://status.test/health")
    monkeypatch.setattr(lm, "TIMEOUT_THRESHOLD", 10)
    return recorder


# ---------------------------------------------------------------------------
# count_db_timeouts: parsing the log
# ---------------------------------------------------------------------------

def test_counts_only_error_level_database_timeouts(tmp_path, capsys):
    log = write_log(
        tmp_path,
        [
            json.dumps({"level": "info", "message": "User logged in", "timestamp": "t"}),
            timeout_line(1),
            # error, but not a timeout
            json.dumps({"level": "error", "message": "Payment gateway 502", "timestamp": "t"}),
            # mentions timeouts, but is not an error
            json.dumps({"level": "warning", "message": "Database timeout risk", "timestamp": "t"}),
            timeout_line(2),
        ],
    )

    assert lm.count_db_timeouts(str(log)) == 2

    out = capsys.readouterr().out
    assert "user_id 1" in out
    assert "user_id 2" in out
    assert "Payment gateway" not in out


def test_skips_blank_and_malformed_lines_without_crashing(tmp_path, capsys):
    log = write_log(
        tmp_path,
        [
            timeout_line(1),
            "",
            '{"level": "error", "message": "Database timeout"',  # truncated JSON
            "this is not json at all",
            timeout_line(2),
        ],
    )

    assert lm.count_db_timeouts(str(log)) == 2

    out = capsys.readouterr().out
    assert out.count("unparseable") == 2  # blank line is skipped silently


def test_skips_json_lines_that_are_not_objects(tmp_path):
    log = write_log(tmp_path, ["5", "[1, 2, 3]", '"just a string"', timeout_line(1)])

    assert lm.count_db_timeouts(str(log)) == 1


def test_timeout_without_timestamp_is_counted_and_shows_unknown(tmp_path, capsys):
    log = write_log(
        tmp_path,
        [json.dumps({"level": "error", "message": "Database timeout for user_id 9"})],
    )

    assert lm.count_db_timeouts(str(log)) == 1
    assert "unknown" in capsys.readouterr().out


def test_null_message_does_not_crash(tmp_path):
    log = write_log(tmp_path, [json.dumps({"level": "error", "message": None})])

    assert lm.count_db_timeouts(str(log)) == 0


def test_empty_file_returns_zero(tmp_path):
    log = tmp_path / "empty.log"
    log.write_text("")

    assert lm.count_db_timeouts(str(log)) == 0


def test_missing_file_exits_with_code_1(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        lm.count_db_timeouts(str(tmp_path / "does_not_exist.log"))

    assert exc.value.code == 1
    assert "does not exist" in capsys.readouterr().out


def test_directory_instead_of_file_exits_with_code_1(tmp_path, capsys):
    with pytest.raises(SystemExit) as exc:
        lm.count_db_timeouts(str(tmp_path))

    assert exc.value.code == 1
    assert "Cannot read" in capsys.readouterr().out


# ---------------------------------------------------------------------------
# check_system_status
# ---------------------------------------------------------------------------

def test_status_200_is_online(net):
    net.get_result = FakeResponse(200)

    assert lm.check_system_status() == "ONLINE"


@pytest.mark.parametrize("code", [301, 404, 500, 503])
def test_any_non_200_is_warning(net, code):
    net.get_result = FakeResponse(code)

    assert lm.check_system_status() == "WARNING"


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ConnectionError("refused"),
        requests.exceptions.Timeout("too slow"),
    ],
)
def test_unreachable_status_api_is_critical(net, error):
    net.get_result = error

    assert lm.check_system_status() == "CRITICAL"


def test_status_check_uses_configured_url_and_a_timeout(net):
    lm.check_system_status()

    assert net.get_calls[0]["url"] == "https://status.test/health"
    assert net.get_calls[0]["timeout"] is not None


# ---------------------------------------------------------------------------
# slack_alert
# ---------------------------------------------------------------------------

def test_slack_alert_success_sends_payload_with_timeout(net):
    assert lm.slack_alert("hello team") is True

    call = net.post_calls[0]
    assert call["url"] == "https://hooks.slack.test/fake"
    assert call["json"] == {"text": "hello team"}
    assert call["timeout"] is not None


def test_slack_alert_without_webhook_returns_false_and_sends_nothing(net, monkeypatch):
    monkeypatch.setattr(lm, "SLACK_WEBHOOK_URL", None)

    assert lm.slack_alert("hello") is False
    assert net.post_calls == []


def test_slack_alert_rejected_by_slack_returns_false(net):
    net.post_result = FakeResponse(403)

    assert lm.slack_alert("hello") is False


@pytest.mark.parametrize(
    "error",
    [
        requests.exceptions.ConnectTimeout("no connect"),
        requests.exceptions.ReadTimeout("no reply"),
        requests.exceptions.ConnectionError("dns failure"),
        requests.exceptions.RequestException("something else"),
    ],
)
def test_slack_alert_network_errors_return_false_instead_of_crashing(net, error):
    net.post_result = error

    assert lm.slack_alert("hello") is False


# ---------------------------------------------------------------------------
# main: alert decisions and exit codes
#   0 = nothing to alert on, 2 = alert sent, 3 = alert needed but Slack failed
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "timeouts, status_result, slack_result, expected_exit, slack_attempted",
    [
        # No timeouts: never alert
        (0, FakeResponse(200), FakeResponse(200), 0, False),
        # Healthy API, below threshold (10): stay quiet
        (3, FakeResponse(200), FakeResponse(200), 0, False),
        (9, FakeResponse(200), FakeResponse(200), 0, False),
        # Healthy API, at or above threshold: alert
        (10, FakeResponse(200), FakeResponse(200), 2, True),
        (25, FakeResponse(200), FakeResponse(200), 2, True),
        (10, FakeResponse(200), FakeResponse(403), 3, True),
        # Unhealthy API: alert regardless of count
        (3, FakeResponse(503), FakeResponse(200), 2, True),
        (3, FakeResponse(503), FakeResponse(403), 3, True),
        (3, requests.exceptions.ConnectionError("down"), FakeResponse(200), 2, True),
        # Target down AND Slack unreachable (e.g. monitor machine offline)
        (3, requests.exceptions.ConnectionError("down"),
         requests.exceptions.ConnectTimeout("offline"), 3, True),
    ],
)
def test_main_exit_codes(
    tmp_path, monkeypatch, net,
    timeouts, status_result, slack_result, expected_exit, slack_attempted,
):
    log = write_log(tmp_path, [timeout_line(i) for i in range(timeouts)] or [""])
    net.get_result = status_result
    net.post_result = slack_result

    assert run_main(monkeypatch, log) == expected_exit
    assert (len(net.post_calls) == 1) is slack_attempted


def test_main_skips_status_check_when_there_are_no_timeouts(tmp_path, monkeypatch, net):
    log = write_log(tmp_path, [json.dumps({"level": "info", "message": "ok", "timestamp": "t"})])

    assert run_main(monkeypatch, log) == 0
    assert net.get_calls == []
    assert net.post_calls == []


def test_main_without_webhook_returns_3_when_alert_is_needed(tmp_path, monkeypatch, net):
    monkeypatch.setattr(lm, "SLACK_WEBHOOK_URL", None)
    log = write_log(tmp_path, [timeout_line(1)])
    net.get_result = FakeResponse(503)

    assert run_main(monkeypatch, log) == 3
    assert net.post_calls == []


def test_threshold_is_configurable(tmp_path, monkeypatch, net):
    monkeypatch.setattr(lm, "TIMEOUT_THRESHOLD", 2)
    log = write_log(tmp_path, [timeout_line(1), timeout_line(2)])

    assert run_main(monkeypatch, log) == 2  # 2 >= 2 with a healthy API


# ---------------------------------------------------------------------------
# main: what the Slack message says
# ---------------------------------------------------------------------------

def test_warning_alert_message_includes_status_and_count(tmp_path, monkeypatch, net):
    log = write_log(tmp_path, [timeout_line(i) for i in range(3)])
    net.get_result = FakeResponse(503)

    run_main(monkeypatch, log)

    assert "WARNING" in net.slack_text
    assert "3 database timeouts" in net.slack_text


def test_critical_alert_message_says_critical(tmp_path, monkeypatch, net):
    log = write_log(tmp_path, [timeout_line(1)])
    net.get_result = requests.exceptions.ConnectionError("down")

    run_main(monkeypatch, log)

    assert "CRITICAL" in net.slack_text


def test_threshold_alert_message_explains_api_is_online(tmp_path, monkeypatch, net):
    log = write_log(tmp_path, [timeout_line(i) for i in range(10)])
    net.get_result = FakeResponse(200)

    run_main(monkeypatch, log)

    assert "10 database timeouts" in net.slack_text
    assert "threshold" in net.slack_text
    assert "ONLINE" in net.slack_text


# ---------------------------------------------------------------------------
# Command-line entry point
# ---------------------------------------------------------------------------

def test_running_script_without_arguments_prints_usage_and_exits_1():
    result = subprocess.run(
        [sys.executable, str(PROJECT_DIR / f"{MODULE_NAME}.py")],
        capture_output=True,
        text=True,
        cwd=PROJECT_DIR,
    )

    assert result.returncode == 1
    assert "Usage" in result.stdout
