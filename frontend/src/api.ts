export type Region = "left_arm" | "right_arm" | "torso" | "left_leg" | "right_leg";
export const regionLabel: Record<Region, string> = {
  left_arm: "左臂", right_arm: "右臂", torso: "躯干", left_leg: "左腿", right_leg: "右腿",
};
export type AnalysisRange = { start_ms: number; end_ms: number };
export type Parameters = {
  offset_ms: number; mirror_practice: boolean; allow_remote_feedback: boolean;
  analysis_range?: AnalysisRange | null;
};
export type Video = { duration_ms: number; width: number; height: number; url: string };
export type Job = {
  job_id: string; run_id: number | null;
  status: "validating" | "ready" | "processing" | "completed" | "failed" | "deleted";
  stage: string; progress: number;
  videos: { reference: Video; practice: Video } | null;
  error: { code: string; message: string; detail?: string } | null;
  parameters: Parameters | null; previews_ready: boolean; music_offset_ms?: number | null;
};
export type Segment = {
  id: string; region: Region; severity: "medium" | "high"; confidence: number;
  reference_start_ms: number; reference_end_ms: number; practice_start_ms: number; practice_end_ms: number;
  evidence: { metric: string; reference: number; practice: number; unit: string }[];
};
export type Result = {
  job_id: string; run_id: number; parameters: Parameters; segments: Segment[];
  quality: { warnings: string[] };
  summary: { overall_similarity: number; comparable_duration_ms: number };
  timeline: { reference_ms: number; region: Region; similarity: number | null }[];
  regions: { region: Region; similarity: number | null; coverage: number }[];
  feedback: {
    source: "rules" | "llm";
    items: { segment_id: string; observation: string; practice_steps: string[]; verification: string }[];
  };
};
export type Health = { ffmpeg: boolean; pose_model: boolean; llm_configured: boolean; llm_recipient: string | null };

export class ApiError extends Error {
  constructor(message: string, public status: number) { super(message); }
}
export const JOBS = "/api/v1/jobs";

export async function api<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, { ...init, cache: "no-store" });
  if (!response.ok) {
    const value = await response.json().catch(() => null);
    throw new ApiError(value?.error?.message || "本地服务暂不可用，请稍后重试。", response.status);
  }
  return response.status === 204 ? undefined as T : response.json() as Promise<T>;
}
