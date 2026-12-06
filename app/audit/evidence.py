"""Run-scoped storage and validation for tool-produced evidence."""

from dataclasses import replace
from uuid import uuid4

from app.audit.schemas import AvailabilityFinding, EvidenceRecord, Finding, RiskStatus


class EvidenceStore:
    def __init__(self):
        self._prefix = uuid4().hex[:12]
        self._records: dict[str, EvidenceRecord] = {}
        self._findings: dict[str, Finding] = {}
        self._earlier: dict[int, tuple[tuple[str, ...], str]] = {}

    def add(self, **fields) -> EvidenceRecord:
        key = f"{self._prefix}-{len(self._records) + 1}"
        record = EvidenceRecord(key, **fields)
        self._records[key] = record
        return record

    def attach(self, primary: str, finding: Finding) -> None:
        if primary not in finding.evidence_ids or not set(finding.evidence_ids) <= self._records.keys():
            raise ValueError("Finding evidence is missing from this run.")
        self._findings[primary] = finding

    def register_earlier_periods(self, feature: int, ids: tuple[str, ...], action: str) -> None:
        if any(key not in self._records or self._records[key].feature_index != feature for key in ids):
            raise ValueError("Earlier-period evidence is missing from this feature's audit.")
        self._earlier[feature] = ids, action

    def submit(self, selections: list, feature_count: int, finding_type: type[Finding]) -> tuple[Finding, ...]:
        if not isinstance(selections, list) or len(selections) != feature_count:
            raise ValueError("Submit one evidence-backed finding for each requested feature.")
        priority = (RiskStatus.INSUFFICIENT_EVIDENCE, RiskStatus.POTENTIAL_RISK,
                    RiskStatus.NO_LEAKAGE_DETECTED, RiskStatus.CONFIRMED_LEAKAGE)
        accepted = {}
        for selection in selections:
            if not isinstance(selection, dict) or set(selection) != {"evidence_id", "risk_status"}:
                raise ValueError("Each selection requires an evidence ID and risk status.")
            key = selection["evidence_id"]
            if not isinstance(key, str) or key not in self._findings:
                raise ValueError("Unknown, fabricated, or non-finding evidence ID.")
            finding = self._findings[key]
            feature = self._records[key].feature_index
            if (type(finding) is not finding_type or finding.risk_status != selection["risk_status"]
                    or feature in accepted or not 0 <= feature < feature_count):
                raise ValueError("The selected finding does not match its evidence or specialist scope.")
            if any(self._records[other].feature_index == feature and type(candidate) is finding_type
                   and priority.index(candidate.risk_status) > priority.index(finding.risk_status)
                   for other, candidate in self._findings.items()):
                raise ValueError("Consider the stronger finding supported by this feature's evidence.")
            if (finding_type is AvailabilityFinding and feature in self._earlier
                    and finding.risk_status != RiskStatus.NO_LEAKAGE_DETECTED):
                ids, action = self._earlier[feature]
                finding = replace(finding, evidence_ids=tuple(dict.fromkeys((*finding.evidence_ids, *ids))),
                                  recommended_action=f"{finding.recommended_action} {action}")
            accepted[feature] = finding
        return tuple(accepted[index] for index in range(feature_count))

    def records(self) -> tuple[EvidenceRecord, ...]:
        return tuple(self._records.values())

    def has_finding(self, evidence_id: str | None) -> bool:
        return evidence_id in self._findings

    def has_earlier_review(self, feature_index: int) -> bool:
        return feature_index in self._earlier
