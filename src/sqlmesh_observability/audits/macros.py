"""Macros used by the shipped anomaly audits.

``sqlmesh-observe init-audits`` copies this file verbatim to
``<project>/macros/observability_audits.py``, so it must stay self-contained: it imports only
SQLMesh and sqlglot.

Why macros: no single SQL spelling of "date plus N days" or "date difference in days" parses the
same way across DuckDB, Snowflake, BigQuery, Postgres, Trino, and others. The audit's interval
bounds and execution time are literals at render time, so the date arithmetic is done here and the
audit SQL only sees ``CAST('YYYY-MM-DD' AS DATE)`` / ``CAST('YYYY-MM-DD HH:MM:SS' AS TIMESTAMP)``
literals, which every engine accepts.
"""

from __future__ import annotations

import datetime
import functools
import typing as t

from sqlglot import exp
from sqlmesh import macro

OBS_MAX_SPINE_DAYS = 10_000


def _obs_text(value: t.Any) -> str:
    return value.name if isinstance(value, exp.Expression) else str(value)


def _obs_date(value: t.Any) -> datetime.date:
    from sqlmesh.utils.date import to_datetime

    return to_datetime(_obs_text(value)).date()


def _obs_int(value: t.Any) -> int:
    return int(float(_obs_text(value)))


def _obs_date_literal(day: datetime.date) -> exp.Expression:
    return exp.cast(exp.Literal.string(day.isoformat()), exp.DataType.build("DATE"))


@macro()
def obs_days_before(evaluator: t.Any, day: t.Any, days: t.Any) -> exp.Expression:
    """``@obs_days_before(@start_ds, 14)`` -> ``CAST('<start_ds - 14 days>' AS DATE)``."""
    return _obs_date_literal(_obs_date(day) - datetime.timedelta(days=_obs_int(days)))


OBS_SEASONALITIES = ("day_of_week",)


def _obs_seasonality(value: t.Any) -> t.Optional[str]:
    """``NULL`` (the default) or ``day_of_week``, given as a string or a bare word."""
    if value is None or isinstance(value, exp.Null):
        return None
    name = _obs_text(value).strip().lower()
    if name in ("", "null", "none"):
        return None
    if name not in OBS_SEASONALITIES:
        raise ValueError(
            f"unknown seasonality {name!r}; use NULL or one of {', '.join(OBS_SEASONALITIES)}"
        )
    return name


def _obs_lookback(training_days: t.Any, seasonality: t.Any) -> datetime.timedelta:
    """How far back history goes: ``training_days`` days, or as many weeks with day_of_week."""
    days = _obs_int(training_days)
    return datetime.timedelta(days=days * 7 if _obs_seasonality(seasonality) else days)


@macro()
def obs_training_start(
    evaluator: t.Any, start_ds: t.Any, training_days: t.Any, seasonality: t.Any = None
) -> exp.Expression:
    """First day of history, as a ``CAST('…' AS DATE)`` literal."""
    return _obs_date_literal(_obs_date(start_ds) - _obs_lookback(training_days, seasonality))


@macro()
def obs_day_spine(
    evaluator: t.Any,
    start_ds: t.Any,
    end_ds: t.Any,
    training_days: t.Any,
    seasonality: t.Any = None,
) -> exp.Query:
    """One row per day: ``bucket``, and ``slot``, the group a day is compared within.

    Without seasonality every day is in slot 0, from ``start_ds - training_days`` to ``end_ds``.
    With ``day_of_week`` the slot is the weekday, and the spine holds the processed days plus the
    same weekdays in the ``training_days`` weeks before ``start_ds``.
    """
    start, last = _obs_date(start_ds), _obs_date(end_ds)
    weekly = _obs_seasonality(seasonality) is not None
    first = start - _obs_lookback(training_days, seasonality)
    count = (last - first).days + 1
    if count < 1 or count > OBS_MAX_SPINE_DAYS:
        raise ValueError(
            f"obs_day_spine: {count} days from {first} to {last}; "
            f"expected 1..{OBS_MAX_SPINE_DAYS}. Use a smaller batch_size or training_days."
        )
    days = [first + datetime.timedelta(days=offset) for offset in range(count)]
    if weekly:
        processed = {day.weekday() for day in days if day >= start}
        days = [day for day in days if day >= start or day.weekday() in processed]
    selects: t.List[exp.Query] = [
        exp.select(
            _obs_date_literal(day).as_("bucket"),
            exp.Literal.number(day.weekday() if weekly else 0).as_("slot"),
        )
        for day in days
    ]
    return functools.reduce(lambda left, right: exp.union(left, right, distinct=False), selects)


@macro()
def obs_freshness_cutoff(evaluator: t.Any, *args: t.Any) -> exp.Expression:
    """``min(execution_ts, end_ts) - hours`` as a ``CAST('…' AS TIMESTAMP)`` literal.

    ``@obs_freshness_cutoff(@warn_after_hours)`` reads the times from the evaluator, because a
    FULL model has no interval and ``@end_ts`` is undefined there; it then uses the execution
    time alone. The older ``@obs_freshness_cutoff(@execution_ts, @end_ts, hours)`` still works.
    """
    from sqlmesh.utils.date import to_datetime

    if len(args) == 3:
        execution_ts, end_ts, hours = args
        times = [execution_ts, end_ts]
    else:
        (hours,) = args
        times = [evaluator.locals.get(name) for name in ("execution_ts", "end_ts")]
    reference = min(to_datetime(_obs_text(value)) for value in times if value is not None)
    cutoff = reference - datetime.timedelta(hours=_obs_int(hours))
    text = cutoff.replace(tzinfo=None).isoformat(sep=" ", timespec="microseconds")
    return exp.cast(exp.Literal.string(text), exp.DataType.build("TIMESTAMP"))


OBS_COLUMN_METRICS = ("null_rate", "mean")


@macro()
def obs_column_metric(evaluator: t.Any, column: t.Any, metric: t.Any) -> exp.Expr:
    """Per-bucket aggregate for ``column_anomaly``.

    ``null_rate`` -> share of rows where the column is null (0 to 1).
    ``mean`` -> average of the non-null values (``NULL`` when all are null).
    """
    name = _obs_text(metric).lower()
    double = exp.DataType.build("DOUBLE")
    target = column if isinstance(column, exp.Expression) else exp.column(str(column))
    if name == "null_rate":
        nulls = exp.Sub(this=exp.func("COUNT", exp.Star()), expression=exp.func("COUNT", target))
        return exp.Div(this=exp.cast(nulls, double), expression=exp.func("COUNT", exp.Star()))
    if name == "mean":
        return exp.func("AVG", exp.cast(target, double))
    raise ValueError(
        f"column_anomaly: unknown metric {name!r}; use one of {', '.join(OBS_COLUMN_METRICS)}"
    )
