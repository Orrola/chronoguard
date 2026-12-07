"""Structured remediation request and evidence-grounded recommendation types."""

from dataclasses import dataclass


REMEDIATION_TOPICS = ("options", "experiment", "feature_selection", "regularization", "risk_weights", "validation", "out_of_time")
VALIDATION_STATUSES = ("verified_data_correction", "candidate_model_improvement", "experiment_validated_action", "insufficient_evidence")


@dataclass(frozen=True, slots=True)
class RemediationRequest:
    include_remediation_recommendations: bool = False
    inspect_predefined_remediation: bool = False
    requested_remediation_topics: tuple[str, ...] = ()

    def __post_init__(self):
        if any(type(flag) is not bool for flag in (self.include_remediation_recommendations, self.inspect_predefined_remediation)):
            raise ValueError("Remediation options must use boolean flags.")
        topics = self.requested_remediation_topics
        if (not isinstance(topics, (tuple, list)) or len(topics) > len(REMEDIATION_TOPICS)
                or any(topic not in REMEDIATION_TOPICS for topic in topics) or len(set(topics)) != len(topics)):
            raise ValueError("Select distinct supported remediation topics.")
        if any(topic != "options" for topic in topics) and not self.inspect_predefined_remediation:
            raise ValueError("Saved diagnostic topics require inspect_predefined_remediation.")
        if not (self.include_remediation_recommendations or self.inspect_predefined_remediation):
            raise ValueError("Select remediation recommendations or the saved experiment.")
        object.__setattr__(self, "requested_remediation_topics", tuple(topics))


@dataclass(frozen=True, slots=True)
class Recommendation:
    recommendation_id: str
    recommendation_category: str
    title: str
    affected_features: tuple[str, ...]
    applicable_risk_ids: tuple[str, ...]
    related_model_specification: dict | None
    supporting_evidence_ids: tuple[str, ...]
    recommendation_description: str
    proposed_action: dict
    rationale: str
    expected_mechanism: str
    required_inputs: tuple[str, ...]
    applicable_model_types: tuple[str, ...]
    applicable_prediction_tasks: tuple[str, ...]
    tradeoffs: tuple[str, ...]
    validation_status: str
    validation_method: str
    observed_experiment_result: dict | None
    limitations: tuple[str, ...]

    def __post_init__(self):
        if self.validation_status not in VALIDATION_STATUSES or not set(self.applicable_risk_ids) <= {"R01", "R02"}:
            raise ValueError("Unsupported remediation validation or risk status.")
        if self.validation_status in ("verified_data_correction", "experiment_validated_action") and not self.supporting_evidence_ids:
            raise ValueError("Verified recommendations require supporting evidence.")
        if (self.observed_experiment_result is not None) != (self.validation_status == "experiment_validated_action"):
            raise ValueError("Numerical results must come from a verified experiment.")
