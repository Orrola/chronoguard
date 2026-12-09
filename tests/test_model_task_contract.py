"""Supplemental model-centric task contract regression checks."""

from copy import deepcopy
from unittest import TestCase

from app.agents.model_analysis import bind_implications, bind_interventions
from app.http_api.conversations import ResearchTurn, _missing, _patch
from test_conversation import plan
from test_orchestrator import Backend, Session, call

PROMPT = ("Check publication lag and data revisions for A191RL1Q225SBEA observation date 2024-01-01 and "
          "CPIAUCSL observation date 2024-03-01 at forecast cutoff 2024-03-31. Plan an XGBoost regression "
          "evaluation for next-quarter Treasury yield using RMSE and MAE and recommend improvements.")
TEMPORAL = {"dimensions": ["availability", "revision"], "forecast_cutoff": "2024-03-31",
            "features": [{"series_id": "A191RL1Q225SBEA", "observation_start": "2024-01-01"},
                         {"series_id": "CPIAUCSL", "observation_start": "2024-03-01"}]}
MODEL = {"model_type": "XGBoost Regressor", "prediction_task": "regression",
         "prediction_target": "next-quarter Treasury yield"}
CPI_REQUEST = ("Was the March 2024 CPI observation (CPIAUCSL) available on March 31, 2024? "
               "If not, identify a historically available alternative.")
SINGLE_MODEL_REQUEST = ("I use XGBoost to predict next-quarter Treasury yields. Check whether 2024 Q1 real GDP growth was available on "
                        "March 31, 2024, and recommend data and model improvements. Use RMSE and MAE for the evaluation plan.")


class AnalyticalBackend(Backend):
    def start(self, instruction, context, declarations):
        if "You are the ChronoGuard Model Impact Analyst" not in instruction or "findings" not in context:
            return super().start(instruction, context, declarations)
        if self.fail == "Model Impact Analyst":
            return super().start(instruction, context, declarations)
        self.starts.append("Model Impact Analyst")

        def submit(_session, _feedback):
            links = [key for key in context["findings"] if key.startswith("f1a") or key.startswith("f1r")][:1]
            model = context["model"]["model_type"]
            mechanism = ("The late macro reading could shift tree splits when forecasting Treasury yields."
                         if "XGBoost" in model else "Late readings could change estimated linear coefficients when forecasting Treasury yields.")
            options = context["candidates"]
            interventions = []
            if options:
                interventions.append({"candidate": next(iter(options)),
                                      "why": "Hold the original forecasting objective fixed while correcting historical information.",
                                      "tradeoff": "A lagged release may be less timely.",
                                      "test": "Compare chronological predictions on matching dates."})
            return call("submit_impact", implications=[{"findings": links, "mechanism": mechanism}], interventions=interventions)

        return Session([submit])


class NoAnalysisBackend(Backend):
    def start(self, instruction, context, declarations):
        if "You are the ChronoGuard Model Impact Analyst" in instruction and "findings" in context:
            return Session([call("submit_impact")] * 7)
        return super().start(instruction, context, declarations)


class IntentPreservationTests(TestCase):
    def test_unstated_usage_values_and_vintages_cannot_block_explicit_temporal_scope(self):
        resolver = deepcopy(TEMPORAL)
        for row in resolver["features"]:
            row.update(usage="reported", actual_vintage="2024-03-31",
                       actual_values=[{"observation_date": row["observation_start"], "value": "1.2"}])
        scope = _patch(ResearchTurn(PROMPT, objective=PROMPT), resolver, PROMPT, {})
        self.assertEqual(scope["dimensions"], ["availability", "revision", "model_impact"])
        self.assertEqual(scope["forecast_cutoff"], "2024-03-31")
        for feature in scope["features"]:
            self.assertEqual(feature["usage"], "unknown")
            self.assertNotIn("actual_vintage", feature)
            self.assertNotIn("actual_values", feature)
        self.assertIsNone(_missing(scope, None, PROMPT, {}, []))

    def test_explicit_integrated_series_and_dates_survive_omission_by_the_resolver(self):
        scope = _patch(ResearchTurn(PROMPT, objective=PROMPT), {"dimensions": ["availability", "revision"],
                       "features": [TEMPORAL["features"][0]]}, PROMPT, {})
        self.assertEqual([(row["series_id"], row["observation_start"]) for row in scope["features"]],
                         [(row["series_id"], row["observation_start"]) for row in TEMPORAL["features"]])
        self.assertEqual(scope["dimensions"], ["availability", "revision", "model_impact"])
        self.assertIsNone(_missing(scope, None, PROMPT, {}, []))

    def test_manual_prompts_preserve_conditional_alternative_and_model_objective(self):
        for message, series, observation, roles in ((CPI_REQUEST, "CPIAUCSL", "2024-03-01", ["availability"]),
                (SINGLE_MODEL_REQUEST, "A191RL1Q225SBEA", "2024-01-01", ["availability", "model_impact"])):
            with self.subTest(series=series):
                turn = ResearchTurn(message, objective=message)
                scope = _patch(turn, {"dimensions": ["availability"], "features": [{"series_id": series, "observation_start": observation}]}, message, {})
                self.assertEqual(scope["forecast_cutoff"], "2024-03-31")
                self.assertIn("data_corrections", turn.task_contract.required)
                self.assertEqual(scope["dimensions"], roles)
                if len(roles) > 1:
                    self.assertEqual(scope["model_specification"]["prediction_target"], "next-quarter Treasury yields")
                    self.assertEqual(turn.task_contract.metrics, ("rmse", "mae"))

    def test_recovers_required_fields_from_partial_resolver_outputs(self):
        for patch in (TEMPORAL, {**TEMPORAL, "model_specification": MODEL},
                      {**TEMPORAL, "evaluation_mode": "provided_predictions",
                       "evaluation_configuration": {"primary_metric": "RMSE"}}):
            with self.subTest(patch=patch):
                turn = ResearchTurn(PROMPT)
                scope = _patch(turn, deepcopy(patch), PROMPT, {})
                self.assertEqual(turn.task_contract.extracted_dimensions, ("availability", "revision"))
                self.assertEqual(scope["dimensions"], ["availability", "revision", "model_impact"])
                self.assertTrue(scope["model_specification"]["model_type"].startswith("XGBoost"))
                self.assertEqual(scope["model_specification"]["prediction_target"], MODEL["prediction_target"])
                self.assertEqual(scope["model_specification"]["forecast_horizon"], "next-quarter")
                self.assertEqual(scope["evaluation_mode"], "evaluation_plan")
                self.assertEqual(scope["evaluation_configuration"]["primary_metric"], "rmse")
                self.assertEqual(scope["evaluation_configuration"]["secondary_metrics"], ["mae"])
                self.assertTrue(scope["remediation"]["include_remediation_recommendations"])
                self.assertIsNone(_missing(scope, None, PROMPT, {}, []))

    def test_genuine_feature_intents_do_not_promote_model_context(self):
        prefix = "Check publication lag and data revisions for A191RL1Q225SBEA on 2024-01-01 at cutoff 2024-03-31."
        for suffix in ("", " XGBoost is our model.", " Do not evaluate the XGBoost model.",
                       " Optionally evaluate the XGBoost model."):
            with self.subTest(suffix=suffix):
                message = prefix + suffix
                patch = {**TEMPORAL, "features": TEMPORAL["features"][:1], "model_specification": MODEL}
                if "Optionally" in suffix or "Do not" in suffix:
                    patch.update(dimensions=["availability", "revision", "model_impact"])
                scope = _patch(ResearchTurn(message), patch, message, {})
                self.assertEqual(scope["dimensions"], ["availability", "revision"])
                self.assertNotIn("model_specification", scope)

    def test_feature_only_restores_cutoff_when_resolver_populates_a_stray_schedule(self):
        message = PROMPT.split(". Plan")[0] + ". Identify eligible earlier observations. Do not perform model evaluation."
        proposed = deepcopy(TEMPORAL)
        proposed.pop("forecast_cutoff")
        proposed["features"][0]["usage"] = "reported"
        proposed.update(granularity="single_cutoff", schedule={"start_period": "2024-01-01", "frequency": "quarterly"})
        turn = ResearchTurn(message, objective=message)
        scope = _patch(turn, proposed, message, {})
        self.assertEqual(scope["forecast_cutoff"], "2024-03-31")
        self.assertNotIn("schedule", scope)
        self.assertEqual(scope["dimensions"], ["availability", "revision"])
        self.assertEqual(scope["features"][0]["usage"], "unknown")
        self.assertIn("data_corrections", turn.task_contract.required)
        self.assertIsNone(_missing(scope, None, message, {}, []))

    def test_corrections_supersede_prior_requirements(self):
        parent = ResearchTurn(PROMPT, objective=PROMPT)
        parent.scope = _patch(parent, deepcopy(TEMPORAL), PROMPT, {})
        turn = ResearchTurn("Correction: use only MAE and do not recommend improvements.")
        turn.resume(parent, "completed")
        scope = _patch(turn, {}, PROMPT + "\n" + turn.message, {})
        self.assertEqual(scope["evaluation_configuration"]["primary_metric"], "mae")
        self.assertEqual(scope["evaluation_configuration"]["secondary_metrics"], [])
        self.assertNotIn("remediation", scope)
        turn = ResearchTurn("Correction: do not evaluate the model.")
        turn.resume(parent, "completed")
        scope = _patch(turn, {}, PROMPT + "\n" + turn.message, {})
        self.assertEqual(scope["dimensions"], ["availability", "revision"])


class DeliveryTests(TestCase):
    def run_case(self, *, failure=None, tool=None, scope=None, model="XGBoost", analytical=True, backend_type=None):
        from contextlib import nullcontext
        from unittest.mock import patch
        from app.agents.model_impact_agent import _custom_evaluation
        from app.http_api.conversations import execute_conversation
        from test_orchestrator import FredSession

        request = PROMPT.replace(" and CPIAUCSL observation date 2024-03-01", "").replace("XGBoost", model)
        patch_scope = deepcopy(scope or {**TEMPORAL, "features": TEMPORAL["features"][:1]})
        backend = (backend_type or (AnalyticalBackend if analytical else NoAnalysisBackend))([plan(patch_scope)], fail=failure)
        progress = []

        def evaluation(request, name):
            result = _custom_evaluation(request, name)
            return tool(result)

        with (patch("app.agents.model_impact_agent._custom_evaluation", side_effect=evaluation) if tool else nullcontext()):
            result = execute_conversation(ResearchTurn(request), progress.append, model_factory=lambda: backend, client_factory=FredSession)
        return result, progress

    def test_required_agent_recovers_at_scope_and_delivers_plan_without_predictions(self):
        report, events = self.run_case()
        self.assertEqual(report["status"], "completed")
        self.assertFalse(report["task_contract"]["unresolved"])
        self.assertEqual(report["model_evaluation"]["metrics"], [])
        self.assertEqual([event["roles"] for event in events if event["event"] == "specialists_dispatched"],
                         [["availability", "revision"], ["model_impact"]])

    def test_integrated_explicit_scope_bypasses_a_redundant_series_question_and_runs_ab_before_c(self):
        from dataclasses import replace
        from datetime import date
        from decimal import Decimal
        from threading import Barrier
        from app.data.schemas import Observation, QueryMode
        from app.http_api.conversations import execute_conversation
        from test_audit_tools import batch
        from test_orchestrator import FredSession

        gdp, cpi = (row["series_id"] for row in TEMPORAL["features"])
        original = {gdp: date(2024, 1, 1), cpi: date(2024, 3, 1)}
        earlier = {gdp: date(2023, 10, 1), cpi: date(2024, 2, 1)}
        releases = {gdp: date(2024, 4, 25), cpi: date(2024, 4, 10)}

        def snapshot(series, mode, rows=(), cutoff=None, bounds=None):
            start, end = bounds or (original[series], original[series])
            record = batch(mode, rows, cutoff, start, end)
            if series == cpi:
                record = replace(record, metadata=replace(record.metadata, series_id=cpi, title="Consumer Price Index",
                                                           frequency="Monthly", units="Index"))
            return record

        class Client(FredSession):
            def __init__(self):
                self.request_count = 0

            def get_series_metadata(self, series):
                return snapshot(series, QueryMode.METADATA).metadata

            def get_as_of_observations(self, series, start, end, cutoff):
                rows = (Observation(earlier[series], Decimal("3"), cutoff, cutoff),) if start <= earlier[series] <= end else ()
                return snapshot(series, QueryMode.AS_OF, rows, cutoff, (start, end))

            def get_latest_observations(self, series, *_bounds):
                return snapshot(series, QueryMode.LATEST, (Observation(original[series], Decimal("4"), date.max, date.max),))

            def get_initial_releases(self, series, *_bounds):
                released = releases[series]
                return snapshot(series, QueryMode.INITIAL_RELEASE,
                                (Observation(original[series], Decimal("4"), released, released, released),))

        scope = {**TEMPORAL, "features": [TEMPORAL["features"][0]]}
        backend = AnalyticalBackend([plan(scope, "series_id")], barrier=Barrier(2))
        events = []
        report = execute_conversation(ResearchTurn(PROMPT), events.append, model_factory=lambda: backend, client_factory=Client)
        self.assertEqual(report["status"], "completed")
        self.assertEqual([row["series_id"] for row in report["decision_context"]["corrections"]], [gdp, cpi])
        self.assertEqual([event["roles"] for event in events if event["event"] == "specialists_dispatched"],
                         [["availability", "revision"], ["model_impact"]])

    def test_contextual_submission_is_model_specific_and_fallback_is_partial(self):
        xgboost, _ = self.run_case()
        ols, _ = self.run_case(model="OLS")
        fallback, _ = self.run_case(analytical=False)
        for report, wording in ((xgboost, "tree splits"), (ols, "linear coefficients")):
            analysis = report["model_analysis"]
            self.assertEqual(analysis["status"], "validated_contextual_analysis")
            self.assertIn(wording, analysis["implications"][0]["mechanism"])
            self.assertTrue(analysis["implications"][0]["evidence_ids"])
            self.assertTrue(analysis["interventions"])
        self.assertEqual(fallback["status"], "partially_completed")
        self.assertIn("model_reasoning", fallback["task_contract"]["unresolved"])
        self.assertEqual(fallback["model_evaluation"]["status"], "evaluation_planned")

    def test_only_the_rejected_section_is_repaired_without_repeating_tools(self):
        class RepairBackend(AnalyticalBackend):
            def start(self, instruction, context, declarations):
                if "candidates" not in context:
                    return super().start(instruction, context, declarations)

                def repair(_session, feedback):
                    self.repair_message = feedback[0][1]["error"]
                    return call("submit_impact", interventions=[{"candidate": next(iter(context["candidates"])),
                        "why": "Preserve the original historical information set.", "tradeoff": "A lagged release may respond slowly.",
                        "test": "Compare predictions on chronologically matched forecast dates."}])

                return Session([call("submit_impact", implications=[{"findings": ["f1a1"],
                    "mechanism": "Later GDP readings could shift tree splits used for forecasting Treasury yields."}],
                    interventions=[{"candidate": "invalid", "why": "Keep the forecast origin fixed.",
                                    "tradeoff": "The model may lose timeliness.", "test": "Use the same forecast dates."}]), repair])

        report, events = self.run_case(backend_type=RepairBackend)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["model_analysis"]["implications"][0]["finding_keys"], ["f1a1"])
        c_events = [row for row in events if row.get("role") == "model_impact"]
        self.assertEqual(sum(row["event"] == "model_turn" for row in c_events), 2)
        self.assertEqual(sum(row.get("tool") == "inspect_remediation_options" and row["event"] == "tool_started" for row in c_events), 1)

    def test_xgboost_mechanism_feedback_repairs_only_implications(self):
        self_check = self

        class RepairBackend(AnalyticalBackend):
            def start(self, instruction, context, declarations):
                if "candidates" not in context:
                    return super().start(instruction, context, declarations)
                for requirement in ("verified temporal risk", "stated prediction target", "matched chronological forecasts", "leaf estimation"):
                    self_check.assertIn(requirement, instruction)

                def repair(_session, feedback):
                    message = feedback[0][1]["error"]
                    for requirement in ("implications:", "tree splits", "leaf estimation", "boosting", "nonlinear interactions",
                                        "cited temporal risk", "prediction target", "chronological test"):
                        self_check.assertIn(requirement, message)
                    self_check.assertNotIn("interventions:", message)
                    return call("submit_impact", implications=[{"findings": ["f1a1"], "mechanism":
                        "Using unavailable GDP growth could shift tree splits for Treasury yield forecasts. "
                        "Test with and without the cutoff-valid GDP input on matched historical forecasts."}])

                intervention = {"candidate": next(iter(context["candidates"])), "why": "Anchor the comparison to the historical information set.",
                                "tradeoff": "Earlier GDP values may respond more slowly to growth shocks.",
                                "test": "Compare forecasts on identical chronological evaluation dates."}
                return Session([call("submit_impact", implications=[{"findings": ["f1a1"],
                    "mechanism": "The unavailable information could influence forecasts."}], interventions=[intervention]), repair])

        report, events = self.run_case(backend_type=RepairBackend)
        self.assertEqual(report["status"], "completed")
        self.assertEqual(report["model_analysis"]["interventions"][0]["rationale"], "Anchor the comparison to the historical information set.")
        self.assertEqual([row["status"] for row in events if row.get("role") == "model_impact"
                          and row["event"] == "tool_completed" and row.get("tool") == "submit_impact"], ["rejected", "completed"])

    def test_mechanism_guidance_matches_the_family_and_existing_guard(self):
        findings = {"f1a1": {"index": 0, "role": "availability", "evidence_ids": ("cpi",)}}
        generic = {"findings": ["f1a1"], "mechanism": "Future data could affect predictions of the target."}
        with self.assertRaisesRegex(ValueError, "coefficient estimation.*cited temporal risk"):
            bind_implications([generic], findings, "OLS")
        for operation in ("tree splits", "leaf estimation", "boosting", "nonlinear interactions between features"):
            with self.subTest(operation=operation):
                mechanism = f"Late CPI could affect {operation} in Treasury yield forecasts. Compare matched chronological forecasts."
                self.assertEqual(bind_implications([{**generic, "mechanism": mechanism}], findings, "XGBoost")[0]["mechanism"], mechanism)

    def test_explicit_cpi_alternative_is_required_and_search_outcomes_are_distinct(self):
        from dataclasses import replace
        from datetime import date
        from decimal import Decimal
        from unittest.mock import patch
        from app.audit.report_reasoning import build_decision_context
        from app.data.schemas import Observation, QueryMode
        from app.http_api.conversations import execute_conversation
        from test_audit_tools import batch
        from test_orchestrator import FredSession

        day, earlier, released = date(2024, 3, 1), date(2024, 2, 1), date(2024, 4, 10)

        def cpi(mode, rows, cutoff=None, start=day, end=day):
            original = batch(mode, rows, cutoff, start, end)
            return replace(original, metadata=replace(original.metadata, series_id="CPIAUCSL", title="Consumer Price Index",
                                                       frequency="Monthly", units="Index"))

        class Client(FredSession):
            def __init__(self):
                self.request_count = 0

            def get_series_metadata(self, _series):
                return cpi(QueryMode.METADATA, ()).metadata

            def get_initial_releases(self, _series, *_range):
                return cpi(QueryMode.INITIAL_RELEASE, (Observation(day, Decimal("105"), released, released, released),))

            def get_as_of_observations(self, _series, start, end, cutoff):
                rows = (Observation(earlier, Decimal("102"), cutoff, cutoff),) if found and start <= earlier <= end else ()
                return cpi(QueryMode.AS_OF, rows, cutoff, start, end)

        for found, omit, expected in ((True, None, "verified"), (False, None, "no_verified_alternative"),
                                      (True, "undelivered", "undelivered"), (True, "not_searched", "not_searched")):
            with self.subTest(found=found, omit=omit):
                proposal = {"dimensions": ["availability"], "depth": "quick_check"}
                backend = Backend([plan(proposal, "confirmation")])
                def corrupt_report(*args, **kwargs):
                    decision = build_decision_context(*args, **kwargs)
                    if omit:
                        decision["corrections"] = []
                    if omit == "not_searched":
                        decision["alternative_checks"][0]["status"] = omit
                    return decision
                with patch("app.agents.report.build_decision_context", side_effect=corrupt_report):
                    report = execute_conversation(ResearchTurn(CPI_REQUEST), lambda _: None,
                                                  model_factory=lambda: backend, client_factory=Client)
                self.assertEqual(backend.starts, ["Lead Agent", "Availability Auditor"])
                self.assertEqual(report["conversation"]["configuration"]["depth"], "full_feature_audit")
                observed = report["decision_context"]["alternative_checks"][0]["status"]
                self.assertEqual(observed, "verified" if omit == "undelivered" else expected)
                self.assertEqual(report["status"], "partially_completed" if omit else "completed")
                if found and not omit:
                    self.assertEqual(report["decision_context"]["corrections"][0]["value"], "102")
                if omit:
                    self.assertIn("data_corrections", report["task_contract"]["unresolved"])

    def test_analytical_guard_rejects_performance_claims_and_cross_feature_citations(self):
        evidence = {"f1a1": {"index": 0, "role": "availability", "evidence_ids": ("cpi",)},
                    "f2e1": {"index": 1, "role": "alternative", "evidence_ids": ("gdp",)}}
        item = {"findings": ["f1a1"], "mechanism": "This could influence the splits used to forecast Treasury yields."}
        self.assertEqual(bind_implications([item], evidence, "XGBoost")[0]["evidence_ids"], ("cpi",))
        with self.assertRaisesRegex(ValueError, "learning or inference operation"):
            bind_implications([{**item, "mechanism": "The features could be unavailable at the forecast cutoff."}], evidence, "XGBoost")
        for wrong in ({"findings": ["f1a1", "f2e1"]}, {"findings": ["gdp"]},
                      {"mechanism": "The corrected model improved RMSE by 18%."},
                      {"mechanism": "The model learned the GDP sensitivity."},
                      {"mechanism": "Use an observation from series X123 for all predictions."}):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                bind_implications([{**item, **wrong}], evidence, "XGBoost")
        proposal = {"candidate": "fabricated", "why": "The proposed change preserves information.",
                    "tradeoff": "The model may lose recent signals.", "test": "Run the same forecast origins."}
        with self.assertRaisesRegex(ValueError, "candidate keys"):
            bind_interventions([proposal], {})
        candidate = {"recommendation_category": "feature_substitution", "recommendation_id": "original", "title": "Proxy study",
                     "feature_indices": (0,), "supporting_evidence_ids": ("cpi",), "required_inputs": ("Historical vintages",)}
        with self.assertRaisesRegex(ValueError, "conditional"):
            bind_interventions([{**proposal, "candidate": "c1", "why": "A higher-frequency substitute is fully available prior to cutoff."}], {"c1": candidate})
        verified = bind_interventions([{**proposal, "candidate": "c1", "why": "A higher-frequency substitute could help if available before cutoff."}], {"c1": candidate})
        self.assertEqual(verified[0]["evidence_ids"], ("cpi",))

    def test_required_but_not_dispatched_never_completes(self):
        from unittest.mock import patch
        from app.agents.orchestrator import Orchestrator
        invoke = Orchestrator.invoke

        def omit_c(instance, roles, *args, **kwargs):
            if roles == ("model_impact",):
                return {}, ()
            return invoke(instance, roles, *args, **kwargs)

        with patch.object(Orchestrator, "invoke", omit_c):
            report, _ = self.run_case()
        self.assertEqual(report["status"], "partially_completed")
        self.assertEqual(report["task_contract"]["specialist_coverage"]["model_impact"], "not_routed")

    def test_missing_output_is_detected_after_tool_completion(self):
        from unittest.mock import patch

        def without_mae(result):
            return {**result, "metric_requirements": [row for row in result["metric_requirements"] if row["metric_id"] != "mae"]}

        with patch("app.agents.model_impact_agent.get_remediation_recommendations",
                   return_value={"recommendations": [], "scope": "recommendation_only"}):
            missing_actions, _ = self.run_case()
        missing_metric, _ = self.run_case(tool=without_mae)
        for report, key in ((missing_actions, "model_modifications"), (missing_metric, "metric:mae")):
            self.assertEqual(report["status"], "partially_completed")
            self.assertIn(key, report["task_contract"]["unresolved"])

    def test_temporal_failure_allows_limited_model_planning(self):
        report, _ = self.run_case(failure="Availability Auditor")
        self.assertEqual(report["status"], "partially_completed")
        self.assertEqual(report["model_evaluation"]["status"], "evaluation_planned")
        self.assertEqual(report["task_contract"]["specialist_coverage"]["model_impact"], "completed")

    def test_model_failure_and_insufficient_evidence_preserve_temporal_results(self):
        failed, _ = self.run_case(failure="Model Impact Analyst")
        insufficient, _ = self.run_case(tool=lambda row: {**row, "status": "insufficient_evaluation_evidence"})
        self.assertEqual(failed["task_contract"]["specialist_coverage"]["model_impact"], "failed")
        self.assertEqual(insufficient["task_contract"]["specialist_coverage"]["model_impact"], "completed_deliverables_missing")
        for report in (failed, insufficient):
            self.assertEqual(report["status"], "partially_completed")
            self.assertTrue(report["features"][0]["availability_findings"])
