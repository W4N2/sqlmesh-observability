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

# Slack's limits: 50 blocks a message, 150 characters in a header, 3,000 in a section.
_MAX_BLOCKS = 50
_HEADER_LIMIT = 150
_SECTION_LIMIT = 3000
_SIGNAL_LIMIT = 500

_ICONS = {
    "blocking failure": "🔴",
    "audit error": "🔴",
    "non-blocking failure": "🟡",
    "anomaly": "📈",
}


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
        self.max_issues = max(1, min(max_issues, _MAX_BLOCKS - 4))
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
        """The Block Kit payload: a header, one section per issue, and a footer."""
        found = issues(alerts)
        failing = any(issue.status in ("blocking failure", "audit error") for issue in found)
        noun = "issue" if len(found) == 1 else "issues"
        whom = owner or "no owner"
        header = f"{'🔴' if failing else '🟡'} {len(found)} new {noun} in {environment} · {whom}"
        text = f"{len(found)} new {noun} in {environment} " + (
            f"for {owner}" if owner else "with no owner"
        )
        if len(alerts) != len(found):
            text += f" ({len(alerts)} intervals)"

        blocks: t.List[t.Dict[str, t.Any]] = [
            {"type": "header", "text": {"type": "plain_text", "text": _cut(header, _HEADER_LIMIT)}}
        ]
        shown = found[: self.max_issues]
        blocks += [_issue_block(issue) for issue in shown]
        footer = []
        if len(found) > len(shown):
            more = len(found) - len(shown)
            footer.append(
                f"…and {more} more {'issue' if more == 1 else 'issues'}. "
                "Run `sqlmesh-observe status` to see them all."
            )
        if self.report_url:
            footer.append(f"<{self.report_url}|Open the report>")
        footer.append(f"sqlmesh-observe monitor · {_escape(environment)}")
        blocks.append(
            {"type": "context", "elements": [{"type": "mrkdwn", "text": " · ".join(footer)}]}
        )
        return {"text": text, "blocks": blocks}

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


def _issue_block(issue: Issue) -> t.Dict[str, t.Any]:
    model = _escape(issue.model_name.replace('"', ""))
    signal = _escape(_cut(issue.signal, _SIGNAL_LIMIT))
    details = [_escape(issue.when), _escape(issue.status)]
    if issue.summary:
        details.append(_escape(issue.summary))
    text = f"{_ICONS.get(issue.status, '•')} *{model}*\n`{signal}`\n{' · '.join(details)}"
    return {"type": "section", "text": {"type": "mrkdwn", "text": _cut(text, _SECTION_LIMIT)}}


def _escape(text: str) -> str:
    """Slack's mrkdwn treats &, <, and > as markup."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 1] + "…"
