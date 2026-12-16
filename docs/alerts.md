# Alerts

`sqlmesh-observe monitor` sends **one message per model owner** for new prod audit failures and
anomalies, through a notification target you provide. Schedule it to run every few minutes.

## Slack

Pass `SlackAlerts` as the `alert_target`:

```python
# config.py
import os

from sqlmesh_observability import SlackAlerts, install

config = install(
    Config(...),
    "warehouse",
    alert_target=SlackAlerts(webhook_url=os.environ["SLACK_WEBHOOK_URL"]),
)
```

```bash
sqlmesh-observe monitor            # e.g. every 10 minutes from cron or your orchestrator
```

Each owner gets one message: a header with the count, a line with the owner, environment, and
report link, then one block per issue with its status, interval, result, and the audit's
arguments:

![A Slack alert from sqlmesh-observe monitor: a blocking not_null failure over three days and a non-blocking dimension_anomaly](images/slack-alert.png){ width="620" }

The bar beside each issue is red for a blocking failure, an audit error, or a failed model, amber
for a non-blocking failure, and purple for a metric anomaly. Errors show their error message. A
message lists at most `max_issues` issues (15, up to 20) and counts the rest, so it stays within
Slack's size limits.

### Getting a webhook

1. Go to [api.slack.com/apps](https://api.slack.com/apps), click **Create New App**, then
   **From scratch**, and pick your workspace.
2. Open **Incoming Webhooks**, switch it on, click **Add New Webhook to Workspace**, and choose
   the channel.
3. Copy the webhook URL into a secret your scheduler passes as `SLACK_WEBHOOK_URL`. Anyone with
   the URL can post to the channel, so keep it out of `config.py` and out of git.

### A channel per owner

A webhook posts to one channel. To send each owner's issues to their own channel, use a bot
token instead: in the same Slack app, open **OAuth & Permissions**, add the `chat:write` bot
scope, install the app, and invite the bot to each channel (`/invite @your-app`).

```python
SlackAlerts(
    token=os.environ["SLACK_BOT_TOKEN"],
    channels={"payments-team": "#payments", "growth-team": "#growth"},
    channel="#data-alerts",            # everyone else, and models with no owner
    report_url="https://observability.example.com",
)
```

### Options

| Argument | Default | Meaning |
| --- | --- | --- |
| `webhook_url` | | An incoming webhook. Use this or `token`. |
| `token` | | A bot token with `chat:write`. Use this or `webhook_url`. |
| `channels` | `{}` | With a token: the channel for each owner, as written in the models' `owner`. |
| `channel` | | With a token: the channel for owners not in `channels` and for models with no owner. |
| `report_url` | | Adds an "Open the report" link, for example to `sqlmesh-observe serve` or a published report. |
| `max_issues` | `15` | Issues listed in one message; the rest are counted. |
| `timeout` | `10` | Seconds to wait for Slack. |

If Slack rejects a message or cannot be reached, `SlackAlerts` raises an error, `monitor` exits 1,
and the issues are sent again on its next run (see [Delivery](#delivery)). The error says what Slack
replied, such as `no_service` for a deleted webhook or `not_in_channel` for a bot that was not
invited, and never includes the URL or the token.

SQLMesh's own `SlackWebhookNotificationTarget` also works as an `alert_target`, but it ignores
Slack's error replies: a rejected message counts as delivered and is never sent again. Use
`SlackAlerts`.

## Other targets

Any SQLMesh notification target works. To post somewhere else, write a
`GenericNotificationTarget` subclass and pass an instance to `install()`:

```python
# config.py
from sqlmesh.core.notification_target import GenericNotificationTarget
from sqlmesh_observability import install

class TeamChat(GenericNotificationTarget):
    def send(self, notification_status, msg, **kwargs):
        post_to_chat(msg)

config = install(Config(...), "warehouse", alert_target=TeamChat())
```

Without an `alert_target`, `monitor` prints the messages instead. `monitor --dry-run` shows what
would be sent without sending it; see [the CLI reference](cli.md#monitor).

## What gets sent

`monitor` collects failed or errored audits, models that failed for any other reason, and anomalous
metric points that match all three of these:
1. **In the environment's view:** `prod` by default, chosen the same way as for the
   [report](report.md#whats-in-scope).
2. **Produced by a plan or run that targeted that environment.** A dev build's failures are left
   out, even after the version is promoted.
3. **Newer than the watermark:** finished after the newest invocation already alerted on.

They are grouped by model owner, read from SQLMesh state. Models without an owner share one
message. A message looks like this:

```
sqlmesh-observe: 2 new issues in prod for payments-team (4 intervals)
- db.analytics.payments · not_null(columns := (payment_id)) · 2024-01-01 → 2024-01-03 (3 intervals) · blocking failure · 6 rows
- db.analytics.orders · row_count anomaly · 2024-01-16 · anomaly · 481 (expected 96.47 – 112.38)
```

A model that fails without a failing audit has the signal `model run`, or `table setup` when SQLMesh
could not create or migrate its table, and the first line of its error message. A model stopped by
its own blocking audit is reported once, as that audit.

A signal that fails on several intervals is one line with the date range, and failing rows are
summed. For an anomaly over several intervals, the line shows the latest value.

## What your target receives

`monitor` calls `send()` on your target directly, once per group. It does not go through
`notify_on`. The call is:

```python
target.send(notification_status, msg, owner=..., alerts=[...], environment=...)
```

| Argument | Value |
| --- | --- |
| `notification_status` | `NotificationStatus.FAILURE` if the group has a blocking failure, an audit error, or a failed model, otherwise `NotificationStatus.WARNING`. |
| `msg` | The message text shown above. |
| `owner` | The owner, or `None` for the group without one. |
| `environment` | The environment, `prod` by default. |
| `alerts` | One dict per interval, not per line: `kind` (`audit`, `run`, or `anomaly`), `severity`, `model_name`, `owner`, `signal`, `interval_start`, `status`, `detail`, `invocation_id`, `rows` (failing rows, for audit failures). |

## Delivery

The watermark is stored per environment in the `alert_watermarks` table. It moves forward only
after every group's `send()` returns. If any send raises an exception, `monitor`:
- exits 1;
- leaves the watermark where it was;
- sends the same messages again on the next run.

A group that was already delivered can therefore arrive twice, so delivery is at least once.

## Things to know

- **First run.** With no watermark yet, the first run alerts on every failure and anomaly
  already in the log.
- **Double notification.** `alert_target` is used only by `monitor`, and it is not added to your
  project's notification targets. SQLMesh's own `audit_failure` notification still fires during
  plans and runs. A target that has `audit_failure` in `notify_on` and also receives `monitor`
  messages is told twice. Remove `audit_failure` from `notify_on` if `monitor` is your alert path.
- **Promotions.** A version built in dev and then promoted is never alerted on, because its audit
  results came from a dev run. Its earlier prod failures were already alerted on if `monitor` ran
  while that version was current, so schedule `monitor` regularly.
- **Close finishes.** If two plans or runs finish within moments of each other, a `monitor` run
  that falls between their writes can step past the earlier one.
