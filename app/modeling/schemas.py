"""Structured inputs and outputs for aligned forecasting experiments."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from app.data.schemas import Observation, Retrieval


@dataclass(frozen=True, slots=True)
class ForecastRow:
    cutoff: date
    target_start: date
    target_end: date
    features: tuple[float, ...]
    actual: Decimal


@dataclass(frozen=True, slots=True)
class TargetEvidence:
    observation_dates: tuple[date, ...]
    first_releases: tuple[date | None, ...]
    complete_on: date | None
    initial_values: tuple[Decimal | None, ...]
    initial_intervals: tuple[tuple[date, date] | None, ...]
    realized_values: tuple[Decimal, ...]


@dataclass(frozen=True, slots=True)
class AlignedData:
    rows: dict[str, tuple[ForecastRow, ...]]
    targets: dict[date, TargetEvidence]


@dataclass(frozen=True, slots=True)
class BacktestConfig:
    initial_rows: int
    first_evaluation: date
    last_evaluation: date
    expected_evaluations: int
    minimum_training: int


@dataclass(frozen=True, slots=True)
class TrainingDecision:
    row: ForecastRow
    evidence: TargetEvidence
    components: tuple[Observation | None, ...]
    retrieval: Retrieval | None
    value: Decimal | None
    issue: str = ""


@dataclass(frozen=True, slots=True)
class OLSFit:
    coefficients: tuple[float, ...] | None
    rank: int
    columns: int
    condition_number: float | None
    issue: str = ""


@dataclass(frozen=True, slots=True)
class Prediction:
    dataset_version: str
    cutoff: date
    target_start: date
    target_end: date
    actual: float
    predicted: float
    training_sample_size: int

    @property
    def error(self) -> float:
        return self.predicted - self.actual


@dataclass(frozen=True, slots=True)
class Fold:
    cutoff: date
    training: tuple[TrainingDecision, ...]
    fits: dict[str, OLSFit]
    predictions: tuple[Prediction, ...] = ()
    issue: str = ""

    @property
    def training_sample_size(self) -> int:
        return sum(row.value is not None for row in self.training)


@dataclass(frozen=True, slots=True)
class BacktestResult:
    config: BacktestConfig
    folds: tuple[Fold, ...]

    @property
    def predictions(self) -> tuple[Prediction, ...]:
        return tuple(prediction for fold in self.folds for prediction in fold.predictions)


@dataclass(frozen=True, slots=True)
class Metrics:
    dataset_version: str
    predictions: int
    rmse: float | None
    mae: float | None
    r_squared: float | None
    mean_signed_error: float | None


@dataclass(frozen=True, slots=True)
class Comparison:
    first_dataset: str
    second_dataset: str
    metric: str
    first_value: float | None
    second_value: float | None
    signed_difference: float | None
    absolute_difference: float | None
    relative_difference_percent: float | None
