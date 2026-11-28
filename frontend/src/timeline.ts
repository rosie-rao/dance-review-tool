import type { AnalysisRange, Segment } from "./api";

export const MIN_RANGE = 1000;
export const seconds = (ms: number) => (ms / 1000).toFixed(2);
export const clamp = (value: number, min: number, max: number) => Math.min(Math.max(value, min), max);
export const equalRange = (a?: AnalysisRange | null, b?: AnalysisRange | null) =>
  a?.start_ms === b?.start_ms && a?.end_ms === b?.end_ms;

export function overlap(referenceDuration: number, practiceDuration: number, offset: number): AnalysisRange {
  return { start_ms: Math.max(0, -offset), end_ms: Math.min(referenceDuration, practiceDuration - offset) };
}

export function pairedTime(reference: number, offset: number, bounds: AnalysisRange) {
  const time = clamp(reference, bounds.start_ms, bounds.end_ms - 1);
  return [time, time + offset] as const;
}

export function segmentLanes(segments: Segment[], bounds: AnalysisRange) {
  const laneEnds: number[] = [];
  const minimum = (bounds.end_ms - bounds.start_ms) * .065;
  return [...segments].sort((a, b) => a.reference_start_ms - b.reference_start_ms).map(segment => {
    const start = segment.reference_start_ms;
    const free = laneEnds.findIndex(end => end <= start);
    const lane = free < 0 ? laneEnds.length : free;
    laneEnds[lane] = Math.max(segment.reference_end_ms, start + minimum);
    return { segment, lane };
  });
}

export function seekMedia(video: HTMLVideoElement, ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    let target: number | undefined;
    const timeout = window.setTimeout(() => finish(new Error("视频定位超时，请重试。")), 6500);
    function finish(error?: Error) {
      window.clearTimeout(timeout);
      signal.removeEventListener("abort", abort);
      video.removeEventListener("loadedmetadata", move);
      video.removeEventListener("seeked", arrived);
      video.removeEventListener("error", failed);
      if (error) reject(error); else resolve();
    }
    function abort() { finish(new DOMException("Seek replaced", "AbortError")); }
    function failed() { finish(new Error("视频读取失败，请重试。")); }
    function arrived() {
      if (target !== undefined && !video.seeking && Math.abs(video.currentTime - target) < .07) finish();
    }
    function move() {
      if (!Number.isFinite(video.duration) || video.duration <= 0) return;
      target = clamp(ms / 1000, 0, Math.max(0, video.duration - .001));
      if (!video.seeking && Math.abs(video.currentTime - target) < .001) {
        finish();
      } else {
        try { video.currentTime = target; }
        catch { failed(); }
      }
    }
    if (signal.aborted) { abort(); return; }
    signal.addEventListener("abort", abort, { once: true });
    video.addEventListener("loadedmetadata", move, { once: true });
    video.addEventListener("seeked", arrived);
    video.addEventListener("error", failed, { once: true });
    if (video.error) failed();
    else if (video.readyState >= 1) move();
  });
}
