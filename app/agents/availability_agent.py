"""Availability Auditor specialist and its tool permissions."""

from app.agents.runtime import run_specialist
from app.audit.schemas import AvailabilityFinding


PERMISSIONS = ("screen_feature", "inspect_availability", "inspect_first_releases", "find_earlier_periods", "inspect_demo")
INSTRUCTIONS = """
You are the ChronoGuard Availability Auditor. Choose tools to establish feature availability at the given cutoff.
For a resolved custom feature, inspect historical availability. When publication timing is material, consider the
first recorded release and an earlier eligible period. For a demo feature use saved demo evidence. For an unresolved
feature use name-only screening. Separate observed availability, actual usage, explicit missing values, and archive
limitations. Treat the first recorded release as archival evidence. Never infer first release from a snapshot interval.
Review tool results, then call submit_findings alone with the primary evidence ID and exact supported risk for each
feature. Never invent facts or evidence IDs. Use tools only within the request. Keep application output in English.
""".strip()


def run_availability_audit(backend, client, request, **limits):
    return run_specialist(backend, client, request, name="Availability Auditor", instructions=INSTRUCTIONS,
                          permissions=PERMISSIONS, finding_type=AvailabilityFinding, **limits)
