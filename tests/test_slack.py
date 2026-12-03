"""Tests: the ``SlackAlerts`` alert target, against a fake Slack server on localhost."""

from __future__ import annotations

import json
import threading
import typing as t
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest


class FakeSlack:
    """Records each POST; answers with ``status`` and ``body`` (webhooks reply ``ok``)."""

    def __init__(self) -> None:
        self.requests: t.List[t.Dict[str, t.Any]] = []
        self.status = 200
        self.body = "ok"
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("Content-Length", 0))
                fake.requests.append(
                    {
                        "path": self.path,
                        "auth": self.headers.get("Authorization"),
                        "json": json.loads(self.rfile.read(length) or b"{}"),
                    }
                )
                payload = fake.body.encode()
                self.send_response(fake.status)
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def log_message(self, *args: t.Any) -> None:
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def slack() -> t.Iterator[FakeSlack]:
    fake = FakeSlack()
    yield fake
    fake.close()


def _alert(day: str = "2024-01-15", **fields: t.Any) -> t.Dict[str, t.Any]:
    values: t.Dict[str, t.Any] = {
        "kind": "audit",
        "severity": 0,
        "model_name": 'db.shop."payments"',
        "owner": "payments",
        "signal": "not_null(columns := (amount))",
        "interval_start": f"{day} 00:00:00",
        "status": "blocking failure",
        "detail": "1 row",
        "invocation_id": "i1",
        "rows": 1,
    }
    values.update(fields)
    return values


def _send(target: t.Any, alerts: t.List[t.Dict[str, t.Any]], owner: str = "payments") -> None:
    from sqlmesh.core.notification_target import NotificationStatus

    target.send(
        NotificationStatus.FAILURE, "plain text", owner=owner, alerts=alerts, environment="prod"
    )


def _texts(blocks: t.List[t.Dict[str, t.Any]]) -> t.List[str]:
    found = []
    for block in blocks:
        if "text" in block:
            found.append(block["text"]["text"])
        found += [field["text"] for field in block.get("fields", [])]
        for element in block.get("elements", []):
            found.append(element.get("text", ""))
    return found


def _all_texts(payload: t.Dict[str, t.Any]) -> t.List[str]:
    found = _texts(payload["blocks"])
    for attachment in payload.get("attachments", []):
        found += _texts(attachment["blocks"])
    return found


def test_webhook_posts_one_block_per_issue(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts

    alerts = [_alert(f"2024-01-{d:02d}") for d in (14, 15)]
    alerts.append(
        _alert(
            kind="anomaly",
            severity=2,
            status="anomaly",
            rows=None,
            signal="row_count anomaly",
            detail="481 (expected 96 – 112)",
            model_name='db.shop."orders"',
        )
    )
    _send(SlackAlerts(webhook_url=slack.url, report_url="https://obs.example.com"), alerts)

    ((request,),) = [slack.requests]
    payload = request["json"]
    assert payload["text"] == "2 new issues in prod for payments (3 intervals)"
    header, context = payload["blocks"]
    assert header["type"] == "header"
    assert header["text"]["text"] == "2 new issues in prod · payments"
    summary = "\n".join(_texts([context]))
    assert "*Owner:* payments" in summary and "*Environment:* prod" in summary
    assert "<https://obs.example.com|Open the report>" in summary

    # One attachment per issue: a colored bar, a title, fields, and the arguments.
    failure, anomaly = payload["attachments"]
    assert failure["color"] != anomaly["color"]
    text = "\n".join(_texts(failure["blocks"]))
    assert "*not_null failed on db.shop.payments*" in text
    assert "*Status*\nBlocking failure" in text
    assert "*Intervals*\n2024-01-14 → 2024-01-15 (2)" in text
    assert "*Result*\n2 rows" in text
    assert "```columns := (amount)```" in text
    text = "\n".join(_texts(anomaly["blocks"]))
    assert "*row_count anomaly on db.shop.orders*" in text
    assert "*Value*\n481 (expected 96 – 112)" in text and "```" not in text


def test_a_failed_webhook_post_raises_without_the_url(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts, SlackError

    slack.status, slack.body = 404, "no_service"
    with pytest.raises(SlackError) as raised:
        _send(SlackAlerts(webhook_url=slack.url), [_alert()])
    assert "404" in str(raised.value) and "no_service" in str(raised.value)
    assert slack.url not in str(raised.value)


def test_long_groups_stay_within_slack_limits(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts

    alerts = [_alert(signal=f"check_{n}(x := {'y' * 4000})") for n in range(40)]
    _send(SlackAlerts(webhook_url=slack.url), alerts, owner="o" * 300)

    payload = slack.requests[0]["json"]
    blocks = payload["blocks"]
    assert len(payload["attachments"]) == 15
    assert all(len(a["blocks"]) <= 50 for a in payload["attachments"])
    assert len(blocks[0]["text"]["text"]) <= 150
    assert all(len(text) <= 3000 for text in _all_texts(payload))
    fields = [
        f["text"] for a in payload["attachments"] for b in a["blocks"] for f in b.get("fields", [])
    ]
    assert fields and all(len(text) <= 2000 for text in fields)
    assert any("and 25 more issues" in text for text in _texts(blocks))


def test_text_is_escaped_for_slack(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts

    _send(
        SlackAlerts(webhook_url=slack.url), [_alert(signal="forall(criteria := (a < b & c > d))")]
    )
    body = "\n".join(_all_texts(slack.requests[0]["json"]))
    assert "a &lt; b &amp; c &gt; d" in body and "a < b" not in body


def test_bot_token_routes_each_owner_to_its_channel(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts

    slack.body = json.dumps({"ok": True})
    target = SlackAlerts(
        token="xoxb-test",
        channel="#data-alerts",
        channels={"payments": "#payments"},
        api_url=slack.url,
    )
    _send(target, [_alert()], owner="payments")
    _send(target, [_alert(owner="growth")], owner="growth")

    assert [r["path"] for r in slack.requests] == ["/chat.postMessage"] * 2
    assert [r["json"]["channel"] for r in slack.requests] == ["#payments", "#data-alerts"]
    assert slack.requests[0]["auth"] == "Bearer xoxb-test"


def test_bot_token_errors_raise(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts, SlackError

    slack.body = json.dumps({"ok": False, "error": "not_in_channel"})
    target = SlackAlerts(token="xoxb-test", channel="#data-alerts", api_url=slack.url)
    with pytest.raises(SlackError, match="not_in_channel"):
        _send(target, [_alert()])
    assert "xoxb-test" not in str(SlackError)


def test_an_owner_without_a_channel_raises_before_sending(slack: FakeSlack) -> None:
    from sqlmesh_observability.slack import SlackAlerts, SlackError

    target = SlackAlerts(token="xoxb-test", channels={"payments": "#payments"}, api_url=slack.url)
    with pytest.raises(SlackError, match="no channel for owner growth"):
        _send(target, [_alert(owner="growth")], owner="growth")
    assert slack.requests == []


def test_needs_exactly_one_way_to_post() -> None:
    from sqlmesh_observability.slack import SlackAlerts

    with pytest.raises(ValueError):
        SlackAlerts()
    with pytest.raises(ValueError):
        SlackAlerts(webhook_url="https://hooks.slack.com/x", token="xoxb-test")
    with pytest.raises(ValueError):
        SlackAlerts(token="xoxb-test")  # no channel at all


def test_arguments_are_listed_one_per_line() -> None:
    from sqlmesh_observability.slack import _split_signal

    assert _split_signal("not_null(columns := (a, b))") == ("not_null", ["columns := (a, b)"])
    assert _split_signal(
        "accepted_values(column := s, is_in := ('a, b', 'c'), blocking := false)"
    ) == ("accepted_values", ["column := s", "is_in := ('a, b', 'c')", "blocking := false"])
    assert _split_signal("row_count anomaly") == ("row_count anomaly", [])
    assert _split_signal("null_rate(status) anomaly") == ("null_rate(status) anomaly", [])
