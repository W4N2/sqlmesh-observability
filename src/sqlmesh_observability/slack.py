"""``SlackAlerts``: an ``alert_target`` that posts ``sqlmesh-observe monitor`` groups to Slack.

It needs no Slack library: it posts JSON with the standard library, either to an incoming
webhook (one channel) or through a bot token (``chat.postMessage``, a channel per owner).

Any failed post raises :class:`SlackError`, so ``monitor`` keeps the issues and sends them again
on its next run. SQLMesh's own ``SlackWebhookNotificationTarget`` ignores a webhook's error
reply, which would let ``monitor`` treat a rejected message as delivered.
"""

from __future__ import annotations

import json
import typing as t
import urllib.error
import urllib.request

from sqlmesh_observability.alerts import Alert, Issue, issues

SLACK_API = "https://slack.com/api"

# Slack's limits: 150 characters in a header, 2,000 in a field, 3,000 in a section. Slack
# recommends no more than 20 attachments, one per issue here.
_MAX_ISSUES = 20
_HEADER_LIMIT = 150
_FIELD_LIMIT = 1900
_CODE_LIMIT = 2500
_SIGNAL_LIMIT = 300

# The bar beside each issue: red stops a deploy, amber warns, purple is a metric anomaly.
_COLORS = {
    "blocking failure": "#E01E5A",
    "audit error": "#E01E5A",
    "run error": "#E01E5A",
    "non-blocking failure": "#ECB22E",
    "anomaly": "#8B5CF6",
}

_ERRORS = ("audit error", "run error")  # shown with their error message


class SlackError(RuntimeError):
    """Slack did not accept a message. Never includes the webhook URL or the token."""


class SlackAlerts:
    """Post each owner's new issues to Slack.

    Use one of:

    - ``webhook_url``: an incoming webhook. Every message goes to the webhook's channel.
    - ``token``: a bot token with ``chat:write``. Each owner's message goes to
      ``channels[owner]``, or to ``channel`` for owners not listed (and models with no owner).
      Invite the bot to each channel.

    ``report_url`` adds a link to a hosted report (``sqlmesh-observe serve`` or a published
    ``report.html``). ``max_issues`` caps the issues listed in one message; the rest are counted.
    """

    def __init__(
        self,
        webhook_url: t.Optional[str] = None,
        *,
        token: t.Optional[str] = None,
        channel: t.Optional[str] = None,
        channels: t.Optional[t.Mapping[str, str]] = None,
        report_url: t.Optional[str] = None,
        max_issues: int = 15,
        timeout: float = 10.0,
        api_url: str = SLACK_API,
    ) -> None:
        if bool(webhook_url) == bool(token):
            raise ValueError("SlackAlerts needs exactly one of webhook_url or token")
        if token and not (channel or channels):
            raise ValueError("SlackAlerts with a token needs channel, channels, or both")
        self._webhook_url = webhook_url
        self._token = token
        self.channel = channel
        self.channels = dict(channels or {})
        self.report_url = report_url
        self.max_issues = max(1, min(max_issues, _MAX_ISSUES))
        self.timeout = timeout
        self._api_url = api_url.rstrip("/")

    def __repr__(self) -> str:  # never show the URL or the token
        how = "webhook" if self._webhook_url else "token"
        return f"SlackAlerts({how})"

    # --- What ``monitor`` calls ----------------------------------------------------------------

    def send(
        self,
        notification_status: t.Any,
        msg: str,
        owner: t.Optional[str] = None,
        alerts: t.Sequence[t.Mapping[str, t.Any]] = (),
        environment: str = "prod",
        **kwargs: t.Any,
    ) -> None:
        payload = self.message(owner, [Alert(**a) for a in alerts], environment)
        if self._webhook_url:
            self._post_webhook(payload)
        else:
            self._post_api(owner, payload)

    # --- The message ---------------------------------------------------------------------------

    def message(
        self, owner: t.Optional[str], alerts: t.Sequence[Alert], environment: str
    ) -> t.Dict[str, t.Any]:
        """The payload: a header and a summary line, then one colored attachment per issue."""
        found = issues(alerts)
        noun = "issue" if len(found) == 1 else "issues"
        text = f"{len(found)} new {noun} in {environment} " + (
            f"for {owner}" if owner else "with no owner"
        )
        if len(alerts) != len(found):
            text += f" ({len(alerts)} intervals)"

        summary = [
            f"*Owner:* {_escape(owner) if owner else 'none'}",
            f"*Environment:* {_escape(environment)}",
        ]
        shown = found[: self.max_issues]
        if len(found) > len(shown):
            more = len(found) - len(shown)
            summary.append(
                f"…and {more} more {'issue' if more == 1 else 'issues'}: "
                "run `sqlmesh-observe status` to see them all"
            )
        if self.report_url:
            summary.append(f"<{self.report_url}|Open the report>")
        header = f"{len(found)} new {noun} in {environment} · {owner or 'no owner'}"
        return {
            "text": text,
            "blocks": [
                {
                    "type": "header",
                    "text": {"type": "plain_text", "text": _cut(header, _HEADER_LIMIT)},
                },
                {
                    "type": "context",
                    "elements": [{"type": "mrkdwn", "text": "  |  ".join(summary)}],
                },
            ],
            "attachments": [_issue_attachment(issue) for issue in shown],
        }

    # --- Posting -------------------------------------------------------------------------------

    def _post_webhook(self, payload: t.Dict[str, t.Any]) -> None:
        assert self._webhook_url
        status, body = self._post(self._webhook_url, payload, {})
        if status != 200 or body.strip() != "ok":
            raise SlackError(f"Slack rejected the message: HTTP {status}, {body.strip()[:200]}")

    def _post_api(self, owner: t.Optional[str], payload: t.Dict[str, t.Any]) -> None:
        channel = self.channels.get(owner or "", self.channel)
        if not channel:
            raise SlackError(f"no channel for owner {owner}; set channel= for a default")
        headers = {"Authorization": f"Bearer {self._token}"}
        status, body = self._post(
            f"{self._api_url}/chat.postMessage", {"channel": channel, **payload}, headers
        )
        try:
            reply = json.loads(body)
        except ValueError:
            reply = {}
        if status != 200 or not reply.get("ok"):
            error = reply.get("error") or body.strip()[:200]
            raise SlackError(f"Slack rejected the message for {channel}: HTTP {status}, {error}")

    def _post(
        self, url: str, payload: t.Dict[str, t.Any], headers: t.Dict[str, str]
    ) -> t.Tuple[int, str]:
        request = urllib.request.Request(
            url,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json; charset=utf-8", **headers},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, response.read().decode("utf-8", "replace")
        except urllib.error.HTTPError as error:
            return error.code, error.read().decode("utf-8", "replace")
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise SlackError(f"could not reach Slack: {reason}") from None


def _issue_attachment(issue: Issue) -> t.Dict[str, t.Any]:
    """One issue: a colored bar, a title, two-column fields, and the audit's arguments."""
    model = _escape(issue.model_name.replace('"', ""))
    name, args = _split_signal(issue.signal)
    verb = {"audit error": "errored on", "anomaly": "on"}.get(issue.status, "failed on")
    title = f"*{_escape(_cut(name, _SIGNAL_LIMIT))} {verb} {model}*"

    fields = [("Status", issue.status.capitalize())]
    if issue.intervals > 1 and issue.first != issue.last:
        fields.append(("Intervals", f"{issue.first} → {issue.last} ({issue.intervals})"))
    else:
        fields.append(("Interval", issue.first or "-"))
    if issue.status == "anomaly":
        fields.append(("Value", issue.summary))
    elif issue.status not in _ERRORS and issue.summary:
        fields.append(("Result", issue.summary))

    blocks: t.List[t.Dict[str, t.Any]] = [
        {
            "type": "section",
            "text": {"type": "mrkdwn", "text": title},
            "fields": [
                {"type": "mrkdwn", "text": f"*{label}*\n{_escape(_cut(value, _FIELD_LIMIT))}"}
                for label, value in fields
            ],
        }
    ]
    if issue.status in _ERRORS and issue.detail:
        blocks.append(_code_block("Error", issue.detail))
    if args:
        blocks.append(_code_block("Arguments", "\n".join(args)))
    return {"color": _COLORS.get(issue.status, _COLORS["anomaly"]), "blocks": blocks}


def _code_block(label: str, body: str) -> t.Dict[str, t.Any]:
    code = _escape(_cut(body, _CODE_LIMIT))
    return {"type": "section", "text": {"type": "mrkdwn", "text": f"*{label}*\n```{code}```"}}


def _split_signal(signal: str) -> t.Tuple[str, t.List[str]]:
    """``not_null(columns := (a, b))`` -> ``("not_null", ["columns := (a, b)"])``.

    Splits the arguments on top-level commas only, outside parentheses and quotes. Anything that
    is not ``name(args)``, such as ``row_count anomaly``, comes back whole.
    """
    name, opening, rest = signal.partition("(")
    if not opening or not rest.endswith(")") or " " in name.strip():
        return signal, []
    args: t.List[str] = []
    depth, quote = 0, ""
    current: t.List[str] = []
    for char in rest[:-1]:
        if quote:
            quote = "" if char == quote else quote
        elif char in "'\"":
            quote = char
        elif char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif char == "," and depth == 0:
            args.append("".join(current).strip())
            current = []
            continue
        current.append(char)
    if "".join(current).strip():
        args.append("".join(current).strip())
    return name.strip(), args


def _escape(text: str) -> str:
    """Slack's mrkdwn treats &, <, and > as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
