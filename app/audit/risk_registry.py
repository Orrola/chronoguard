"""Canonical temporal risk definitions and deterministic status mapping."""

from dataclasses import dataclass
from types import MappingProxyType

from app.audit.schemas import RiskStatus


@dataclass(frozen=True, slots=True)
class RiskDefinition:
    risk_id: str
    name: str
    definition: str
    specialist: str
    detection_criteria: str
    required_evidence: tuple[str, ...]
    mitigation: str
    comparison: tuple[str, str]


RISKS = MappingProxyType({
    "R01": RiskDefinition("R01", "Publication Lag Risk",
                          "The requested observation was unavailable by the historical forecast cutoff.",
                          "availability", "Verify availability at the cutoff and distinguish absence from archive failure.",
                          ("as_of_observation", "reference_period", "forecast_cutoff", "first_recorded_release_when_known"),
                          "Use a verified earlier observation or adjust forecast timing.", ("naive", "lag_adjusted")),
    "R02": RiskDefinition("R02", "Data Revision Risk",
                          "A feature version was unavailable by the historical forecast cutoff.",
                          "revision", "Compare equivalent observations and verify any reported version against its historical record.",
                          ("as_of_observation", "comparison_version", "matching_observation_date", "reported_usage_for_confirmation"),
                          "Use a verified historical vintage or reconstruct point-in-time features.", ("lag_adjusted", "point_in_time")),
})
RISK_BY_ROLE = MappingProxyType({entry.specialist: key for key, entry in RISKS.items()})
IMPACT_RISKS = MappingProxyType({"overall": ("R01", "R02"), "publication_lag": ("R01",), "revision": ("R02",),
                                "predictions": (), "coefficients": (), "reliability": ()})


def scoped_status(*, risk_detected=False, reported_verified_violation=False, reported_verified_safe=False):
    if reported_verified_violation:
        return RiskStatus.CONFIRMED_LEAKAGE
    if reported_verified_safe:
        return RiskStatus.NO_LEAKAGE_DETECTED
    if risk_detected:
        return RiskStatus.POTENTIAL_RISK
    return RiskStatus.INSUFFICIENT_EVIDENCE


def risk_record(risk_id, *, status, feature_index, dates=(), cutoffs=(), evidence_ids=(), limitations=(), **details):
    if risk_id not in RISKS or status not in (*RiskStatus, "not_assessed"):
        raise ValueError("Unknown temporal risk or status.")
    if status not in ("not_assessed", RiskStatus.INSUFFICIENT_EVIDENCE) and not evidence_ids:
        raise ValueError("This risk status requires supporting evidence.")
    return {"definition": RISKS[risk_id], "status": status, "feature_index": feature_index,
            "examined_observation_dates": dates, "examined_forecast_cutoffs": cutoffs,
            "evidence_ids": evidence_ids, "limitations": limitations, **details}
