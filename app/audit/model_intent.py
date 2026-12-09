"""Ground conversational task inference in the requested output and model catalog."""

import re

from app.modeling.metric_registry import METRICS
from app.modeling.model_specification import CLASSIFICATION, MODELS, TASK_TARGETS


OBJECTIVE = re.compile(
    r"\b(?P<verb>predict(?:ing)?|forecast(?:ing)?|estimat(?:e|ing)|project(?:ing)?|rank(?:ing)?|"
    r"classif(?:y|ying)|target(?:\s+(?:is|of))?|evaluation for)\s+"
    r"(?P<target>[^.!?;,:]{1,160}?)(?=\s+(?:using|with|at|and recommend|from (?:my|our) outputs)\b|,|$)", re.I)
HORIZON = re.compile(
    r"\b(?:next[- ](?:quarter|month|year|week|day)|(?:\d+|one|two|three|four|five|six)[- ]"
    r"(?:quarter|month|year|week|day)s?\s+ahead)\b", re.I)
EVENT = re.compile(r"\b(?:whether|yes or no|true or false|(?:probability|likelihood|chance)\s+(?:of|that))\b", re.I)
NUMERICAL = re.compile(
    r"\b(?:numerical|continuous|number|count|amount|demand|volume|income|revenue|sales|costs?|prices?|"
    r"inflation|yields?|interest rates?|exchange rates?|returns?|growth|values?|levels?|temperature|duration|"
    r"traffic|consumption|loads?|balances?)\b", re.I)
AMBIGUOUS_OUTPUT = re.compile(r"\b(?:direction|categoriz(?:e|ation)|categor(?:y|ies|ical)|class(?:es)?|labels?|distribution)\b", re.I)


def stated_objective(clause):
    match = OBJECTIVE.search(clause)
    if not match:
        return None
    target = match["target"].strip()
    if target.casefold().startswith(("cutoff ", "date ")):
        return None
    horizon = HORIZON.search(target)
    shape = ("relevance" if match["verb"].lower() in ("rank", "ranking") else
             "binary" if EVENT.search(target) and not re.search(r"\b(?:multiclass|distribution)\b", target, re.I) else
             "continuous" if NUMERICAL.search(target) and not AMBIGUOUS_OUTPUT.search(target)
             and not match["verb"].lower().startswith("classif") else None)
    return target, horizon[0].casefold().replace("next ", "next-") if horizon else None, shape


def catalog_tasks(model):
    name = (model.get("model_type") or "").casefold().strip()
    if not name:
        return set()
    return {task for task, families in MODELS.items() if any(
        name in (family.casefold(), re.sub(r" (?:regressor|classifier)$", "", family.casefold())) for family in families)}


def metric_supports(task, target_type, names):
    return all(task in METRICS[name].applicable_prediction_tasks and target_type in METRICS[name].supported_target_types
               for name in names if name in METRICS)


def semantic_task(shape, model, names):
    if shape == "continuous":
        supported = catalog_tasks(model)
        if supported == {"time_series_forecasting"} or (
                names and not metric_supports("regression", shape, names) and metric_supports("time_series_forecasting", shape, names)):
            return "time_series_forecasting"
        return "regression"
    return {"binary": "classification", "relevance": "ranking"}.get(shape)


def target_type_for(task, subtype=None):
    allowed = TASK_TARGETS.get(task, ())
    return CLASSIFICATION.get(subtype) or (allowed[0] if len(allowed) == 1 else None)
