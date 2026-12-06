"""Shared schedule investigations using bounded native FRED observations."""

from collections import defaultdict
from datetime import timedelta
from time import monotonic

from app.audit.evidence import EvidenceStore
from app.audit.historical_statistics import availability_statistics, revision_statistics
from app.audit.risk_registry import RISK_BY_ROLE, risk_record, scoped_status
from app.audit.tools import ARCHIVE_LIMIT, REVISION_LIMIT, _measurement, classify_reported_revision
from app.data.dataset_builder import shift_month
from app.data.fred_client import FredError, HistoricalArchiveUnavailable, HistoricalLimitExceeded
from app.data.forecast_schedule import period_label


def _fetch(function, *args):
    try:
        return function(*args), "verified"
    except HistoricalLimitExceeded:
        raise
    except HistoricalArchiveUnavailable:
        return None, "archive_unavailable"
    except FredError:
        return None, "api_failure"


def _at(batch, day):
    return next((row for row in batch.observations if row.observation_date == day), None) if batch else None


def _record(store, row, batch, observation, mode, status, *, versions=()):
    retrieval = batch.retrieval if batch else None
    day = observation.observation_date if observation else row.observation_date
    observations = versions or ((observation,) if observation else ())
    return store.add(feature_index=row.feature_index, series_id=row.series_id,
                     observation_dates=tuple(item.observation_date for item in observations) or (day,),
                     forecast_cutoff=row.forecast_cutoff, observed_values=tuple(item.value for item in observations),
                     units=batch.metadata.units if batch else None,
                     realtime_intervals=tuple((item.realtime_start, item.realtime_end) for item in observations),
                     source=retrieval.source_endpoint if retrieval else "/fred/series/observations",
                     retrieved_at=retrieval.retrieved_at if retrieval else None, query_mode=mode,
                     limitations=(ARCHIVE_LIMIT,), details={"schedule_identity": row.identity, "status": status,
                     "requested_vintage": retrieval.requested_as_of if retrieval else None,
                     "first_recorded_release": observation.first_recorded_release_date if observation else None})


def investigate_schedule(client, request, schedule, role, deadline, notify):
    """Return row-level evidence and per-feature summaries with an explicit partial state."""
    store, grouped = EvidenceStore(), defaultdict(list)
    results, summaries, covered = [], {}, set()
    issues = []
    for row in schedule:
        grouped[row.feature_index].append(row)
    try:
        for index, rows in grouped.items():
            spec = request.features[index]
            start, end, series = rows[0].observation_date, rows[-1].observation_date, spec.series_id
            initial, release_status = (None, "not_assessed")
            latest, comparison_status = (None, "not_assessed")
            reported, reported_status = (None, "not_assessed")
            if role == "availability":
                initial, release_status = _fetch(client.get_initial_releases, series, start, end)
            elif spec.comparison_vintage:
                latest, comparison_status = _fetch(client.get_as_of_observations, series, start, end, spec.comparison_vintage)
            else:
                latest, comparison_status = _fetch(client.get_latest_observations, series, start, end)
            if spec.usage_declaration == "reported" and spec.actual_vintage:
                reported, reported_status = _fetch(client.get_as_of_observations, series, start, end, spec.actual_vintage)
            for row in rows:
                if monotonic() >= deadline:
                    raise HistoricalLimitExceeded("The historical investigation reached its deadline.")
                day, cutoff = row.observation_date, row.forecast_cutoff
                historical, lookup = _fetch(client.get_as_of_observations, series, day, day, cutoff)
                old, first = _at(historical, day), _at(initial, day)
                reported_row = _at(reported, day)
                declared = dict(spec.actual_values)
                reported_valid = bool(reported_row and not reported_row.is_missing and
                                      (not declared or day in declared and reported_row.value == declared[day]) and
                                      (not historical or _measurement(historical) == _measurement(reported)))
                first_date = first.first_recorded_release_date if first is not None else None
                if historical and day < historical.metadata.observation_start:
                    status = "outside_coverage"
                elif lookup != "verified":
                    status = lookup
                elif old is not None and not old.is_missing and old.realtime_start <= cutoff <= old.realtime_end:
                    status = "available"
                elif old is not None and old.is_missing:
                    status = "explicit_missing"
                elif first_date and first_date > cutoff:
                    status = "not_yet_available"
                else:
                    status = "unknown"
                primary = _record(store, row, historical, old, "schedule_as_of", status)
                ids = [primary.evidence_id]
                if role == "availability":
                    ids.append(_record(store, row, initial, first, "schedule_initial_release", release_status).evidence_id)
                if spec.actual_vintage:
                    ids.append(_record(store, row, reported, reported_row, "schedule_reported_vintage", reported_status).evidence_id)
                point = old.value if status == "available" else None
                recommendation = ({"observation_date": day, "forecast_cutoff": cutoff, "value": point,
                                   "units": primary.units, "as_of": cutoff, "evidence_id": primary.evidence_id}
                                  if point is not None else None)
                comparison, difference, alternative = None, None, None
                alternative_status = "not_assessed"
                version_status, history_status = "not_verified", "not_assessed"
                if role == "availability":
                    risk = scoped_status(risk_detected=status == "not_yet_available",
                                         reported_verified_violation=reported_valid and status == "not_yet_available" and spec.actual_vintage > cutoff,
                                         reported_verified_safe=reported_valid and point is not None)
                    if request.depth == "full_feature_audit" and point is None:
                        lookup_batch, alternate = _fetch(client.get_as_of_observations, series, shift_month(day, -12), day - timedelta(days=1), cutoff)
                        alternatives = [item for item in (lookup_batch.observations if lookup_batch else ())
                                        if not item.is_missing and item.observation_date < day
                                        and item.realtime_start <= cutoff <= item.realtime_end]
                        alternative_status = alternate if lookup_batch is None else "no_verified_alternative"
                        if alternatives:
                            chosen = max(alternatives, key=lambda item: item.observation_date)
                            record = _record(store, row, lookup_batch, chosen, "schedule_eligible_alternative", "verified")
                            ids.append(record.evidence_id)
                            alternative_status = "verified"
                            alternative = {"observation_date": chosen.observation_date,
                                           "period": period_label(chosen.observation_date, lookup_batch.metadata.frequency),
                                           "value": chosen.value, "units": record.units, "forecast_cutoff": cutoff,
                                           "evidence_id": record.evidence_id, "lookback_months": 12}
                        elif lookup_batch is None:
                            ids.append(_record(store, row, None, None, "schedule_eligible_alternative", alternate).evidence_id)
                else:
                    candidate = _at(latest, day)
                    ids.append(_record(store, row, latest, candidate, "schedule_comparison", comparison_status).evidence_id)
                    comparison = candidate.value if candidate and not candidate.is_missing else None
                    if point is not None and comparison is not None and _measurement(historical) == _measurement(latest):
                        difference = comparison - point
                    if reported_valid and point is not None:
                        if spec.actual_vintage <= cutoff:
                            version_status = "verified_earlier_vintage"
                        else:
                            history, history_status = _fetch(client.get_revision_history, series, day)
                            version_status = classify_reported_revision(history, historical, day, cutoff, spec.actual_vintage,
                                                                        point, reported_row.value)
                            versions = tuple(item for item in history.observations if item.observation_date == day) if history else ()
                            ids.append(_record(store, row, history, None, "schedule_revision_history", history_status,
                                               versions=versions).evidence_id)
                    comparison_exposure = bool(difference) and (spec.comparison_vintage is None or spec.comparison_vintage > cutoff)
                    reported_difference = reported_valid and point is not None and reported_row.value != point
                    risk = scoped_status(risk_detected=comparison_exposure or reported_difference,
                                         reported_verified_violation=version_status == "verified_future_version",
                                         reported_verified_safe=version_status in ("verified_earlier_vintage", "previously_available_version"))
                execution_failures = tuple(step for step, step_status in (
                    ("as_of", lookup), ("initial_release", release_status), ("comparison", comparison_status),
                    ("reported_vintage", reported_status), ("revision_history", history_status), ("eligible_alternative", alternative_status)
                ) if step_status == "api_failure")
                result = {"schedule": row, "usage": spec.usage_declaration, "availability": status,
                          "as_of_lookup_status": lookup, "execution_failures": execution_failures,
                          "eligibility": "eligible" if point is not None else "not_eligible" if status in
                          ("not_yet_available", "explicit_missing") else "unknown",
                          "first_recorded_release": first_date, "publication_lag_days": (first_date - row.reference_end).days if first_date else None,
                          "point_in_time_value": point, "comparison_value": comparison, "comparison_vintage": spec.comparison_vintage,
                          "comparison_lookup_status": comparison_status,
                          "comparison_possible": difference is not None if role == "revision" else None,
                          "reported_revision_provenance": version_status if role == "revision" else None,
                          "signed_difference": difference, "absolute_difference": abs(difference) if difference is not None else None,
                          "units": primary.units, "eligible_alternative": alternative, "alternative_status": alternative_status,
                          "eligible_historical_version": recommendation, "evidence_ids": tuple(ids),
                          "risk": risk_record(RISK_BY_ROLE[role], status=risk, feature_index=index, dates=(day,), cutoffs=(cutoff,),
                                              evidence_ids=tuple(ids), limitations=(ARCHIVE_LIMIT, REVISION_LIMIT) if role == "revision" else (ARCHIVE_LIMIT,))}
                results.append(result)
                covered.add(row.identity)
                notify("historical_progress", completed=len(results), requested=len(schedule), schedule_identity=row.identity)
                notify("evidence_collected", tool="investigate_schedule", evidence_ids=tuple(ids))
    except HistoricalLimitExceeded:
        issues.append("The deadline or aggregate HTTP request budget was exhausted.")
    for index, rows in grouped.items():
        selected = [result for result in results if result["schedule"].feature_index == index]
        statistics = availability_statistics(selected, len(rows)) if role == "availability" else revision_statistics(selected, len(rows))
        summaries[index] = {"series_id": request.features[index].series_id, "statistics": statistics,
                            "evidence_ids": tuple(dict.fromkeys(key for result in selected for key in result["evidence_ids"]))}
    notify("statistics_calculated", features=len(summaries), completed=len(results), requested=len(schedule))
    return {"rows": tuple(results), "summaries": summaries,
            "unexamined": tuple(row.identity for row in schedule if row.identity not in covered), "issues": tuple(issues)}, store
