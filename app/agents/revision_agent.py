"""Revision Auditor specialist and its tool permissions."""

from app.agents.runtime import run_specialist
from app.audit.schemas import RevisionFinding


PERMISSIONS = ("screen_feature", "compare_versions", "revision_history", "verify_reported_usage", "inspect_demo")
INSTRUCTIONS = """
You are the ChronoGuard Revision Auditor. Decide which tools can establish revision exposure or actual vintage use.
For reported historical usage, verify it against FRED. Use same-date comparisons for revision magnitudes; request
actual observation-level history where it will clarify changes. Use saved provenance for demo cases and name-only
screening for unresolved series. Treat absent cutoff observations as unavailable for numerical comparisons.
Do not calculate metrics yourself or infer actual future-vintage usage from a historical-versus-latest difference.
Review the results, then call submit_findings alone with the primary evidence ID and exact supported risk for each
feature. Never invent facts or evidence IDs. Use tools only within the request. Keep application output in English.
""".strip()


def run_revision_audit(backend, client, request, **limits):
    return run_specialist(backend, client, request, name="Revision Auditor", instructions=INSTRUCTIONS,
                          permissions=PERMISSIONS, finding_type=RevisionFinding, **limits)
