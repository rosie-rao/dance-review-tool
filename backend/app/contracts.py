from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

Region = Literal["left_arm", "right_arm", "torso", "left_leg", "right_leg"]
Status = Literal["validating", "ready", "processing", "completed", "failed", "deleted"]


class AnalysisRange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start_ms: int = Field(ge=0, le=120000)
    end_ms: int = Field(ge=0, le=120000)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    offset_ms: int = Field(ge=-120000, le=120000)
    mirror_practice: bool
    allow_remote_feedback: bool = False
    analysis_range: AnalysisRange | None = None


class ResultParameters(Parameters):
    sample_fps: Literal[15] = 15


class ErrorInfo(BaseModel):
    code: str
    message: str
    detail: str = ""
    retryable: bool = False


class ReviewError(Exception):
    def __init__(self, code, message, *, status=422, detail="", retryable=False):
        super().__init__(message)
        self.status = status
        self.info = ErrorInfo(code=code, message=message, detail=detail, retryable=retryable)


class Video(BaseModel):
    duration_ms: int
    width: int
    height: int
    url: str


class Job(BaseModel):
    job_id: str
    run_id: int | None = None
    status: Status
    stage: str
    progress: int = Field(ge=0, le=100)
    error: ErrorInfo | None = None
    videos: dict[str, Video] | None = None
    parameters: Parameters | None = None
    previews_ready: bool = False
    music_offset_ms: int | None = None


class Landmark(BaseModel):
    id: int = Field(ge=0, le=32)
    name: str
    x: float | None
    y: float | None
    z: float | None
    visibility: float | None
    presence: float | None
    valid: bool
    interpolated: bool = False


class PoseFrame(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    video_id: Literal["reference", "practice"]
    timestamp_ms: int = Field(ge=0)
    source_pts_ms: int = Field(ge=0)
    frame_index: int = Field(ge=0)
    landmarks: list[Landmark] = Field(min_length=33, max_length=33)


class Quality(BaseModel):
    reference_coverage: float
    practice_coverage: float
    warnings: list[str]


class Summary(BaseModel):
    overall_similarity: float
    comparable_duration_ms: int


class RegionScore(BaseModel):
    region: Region
    similarity: float | None = Field(ge=0, le=100)
    coverage: float = Field(ge=0, le=1)


class TimelineSample(BaseModel):
    reference_ms: int = Field(ge=0)
    practice_ms: int = Field(ge=0)
    region: Region
    similarity: float | None = Field(ge=0, le=100)


class Evidence(BaseModel):
    metric: str
    reference: float
    practice: float
    unit: str


class Segment(BaseModel):
    id: str
    region: Region
    severity: Literal["medium", "high"]
    reference_start_ms: int
    reference_end_ms: int
    practice_start_ms: int
    practice_end_ms: int
    context_start_ms: int
    context_end_ms: int
    peak_difference: float = Field(ge=0, le=1)
    confidence: float = Field(ge=0, le=1)
    evidence: list[Evidence]


class FeedbackItem(BaseModel):
    segment_id: str
    observation: str
    possible_causes: list[str]
    practice_steps: list[str]
    verification: str
    confidence: float
    source: Literal["rules", "llm"]


class Feedback(BaseModel):
    source: Literal["rules", "llm"]
    items: list[FeedbackItem]


class AnalysisResult(BaseModel):
    schema_version: Literal["1.0"] = "1.0"
    algorithm_version: str
    generated_at: datetime
    run_id: int
    job_id: str
    status: Literal["completed"] = "completed"
    parameters: ResultParameters
    quality: Quality
    summary: Summary
    regions: list[RegionScore]
    timeline: list[TimelineSample]
    segments: list[Segment]
    feedback: Feedback
