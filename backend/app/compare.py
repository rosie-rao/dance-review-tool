from datetime import datetime, timezone

import numpy as np

from .contracts import AnalysisResult, ReviewError
from .feedback import feedback

VERSION = "demo-0.3.0"
REGIONS = {
    "left_arm": ([11, 13, 15], ("left_elbow_angle", 11, 13, 15), [15]),
    "right_arm": ([12, 14, 16], ("right_elbow_angle", 12, 14, 16), [16]),
    "torso": ([11, 12, 23, 24], ("torso_shoulder_angle", 12, 11, 23), [11, 12]),
    "left_leg": ([23, 25, 27, 31], ("left_knee_angle", 23, 25, 27), [27]),
    "right_leg": ([24, 26, 28, 32], ("right_knee_angle", 24, 26, 28), [28]),
}
SWAPS = [(1, 4), (2, 5), (3, 6), (7, 8), (9, 10), *((i, i + 1) for i in range(11, 33, 2))]
WEIGHTS = np.array([.45, .35, .20])


def prepare(frames, video, mirror):
    time = np.array([frame["timestamp_ms"] for frame in frames])
    points = np.full((len(time), 33, 2), np.nan)
    confidence = np.zeros((len(time), 33))
    for i, frame in enumerate(frames):
        for p in frame["landmarks"]:
            if p["valid"]:
                j = p["id"]
                points[i, j] = p["x"], p["y"]
                confidence[i, j] = min(p["visibility"], p["presence"])
    raw = float(np.mean(np.all(confidence[:, [11, 12, 23, 24]] > 0, axis=1)))
    if mirror:
        points[..., 0] = 1 - points[..., 0]
        for left, right in SWAPS:
            points[:, [left, right]] = points[:, [right, left]]
            confidence[:, [left, right]] = confidence[:, [right, left]]
    points *= [video["width"], video["height"]]
    for j in range(33):
        indices = np.flatnonzero(confidence[:, j] > 0)
        for a, b in zip(indices[:-1], indices[1:]):
            if 1 < b - a <= 3:
                for i in range(a + 1, b):
                    portion = (time[i] - time[a]) / (time[b] - time[a])
                    points[i, j] = (1 - portion) * points[a, j] + portion * points[b, j]
                    confidence[i, j] = min(confidence[a, j], confidence[b, j])
        for i in range(1, len(time)):
            if confidence[i - 1, j] and confidence[i, j]:
                points[i, j] = .8 * points[i, j] + .2 * points[i - 1, j]
    hip = (points[:, 23] + points[:, 24]) / 2
    shoulder = (points[:, 11] + points[:, 12]) / 2
    scale = 2 * np.linalg.norm(shoulder - hip, axis=-1)
    hips = np.linalg.norm(points[:, 23] - points[:, 24], axis=-1)
    shoulders = np.linalg.norm(points[:, 11] - points[:, 12], axis=-1)
    scale = np.where(scale > 1e-6, scale, np.where(shoulders > 1e-6, (hips + shoulders) / 2, hips))
    scale = np.where(scale > 1e-6, scale, np.nan)
    return time, (points - hip[:, None]) / scale[:, None, None], confidence, raw


def resample(time, points, confidence, target):
    right = np.searchsorted(time, target).clip(0, len(time) - 1)
    left = np.where(time[right] == target, right, (right - 1).clip(0))
    distance = time[right] - time[left]
    mix = (target - time[left]) / np.maximum(distance, 1)
    output = points[left] * (1 - mix[:, None, None]) + points[right] * mix[:, None, None]
    outside = (target < time[0]) | (target > time[-1])
    output[outside] = np.nan
    return output, np.minimum(confidence[left], confidence[right])


def angles(points, triplet):
    a, center, b = (points[:, index] for index in triplet)
    first, second = a - center, b - center
    product = np.linalg.norm(first, axis=1) * np.linalg.norm(second, axis=1)
    return np.degrees(np.arccos(np.clip(np.sum(first * second, axis=1) / np.where(product > 1e-8, product, np.nan), -1, 1)))


def motion(points, indices):
    center = points[:, indices].mean(axis=1)
    vectors = np.full_like(center, np.nan)
    for i in range(6, len(center)):
        if np.isfinite(center[i - 6:i + 1]).all():
            vectors[i] = center[i] - center[i - 6]
    return vectors


def measure(ref, prac, weights, region):
    indices, (angle_name, *triplet), target = REGIONS[region]
    deviations = np.linalg.norm(ref[:, indices] - prac[:, indices], axis=-1)
    point_weights = np.where(np.isfinite(deviations), weights[:, indices], 0)
    totals = point_weights.sum(axis=1)
    distance = (np.nan_to_num(deviations) * point_weights).sum(axis=1) / np.where(totals > 0, totals, np.nan)
    a, b = angles(ref, triplet), angles(prac, triplet)
    u, v = motion(ref, target), motion(prac, target)
    length_u, length_v = np.linalg.norm(u, axis=1), np.linalg.norm(v, axis=1)
    direction_available = (length_u >= .05) & (length_v >= .05)
    cosine = np.sum(u * v, axis=1) / np.where(direction_available, length_u * length_v, 1)
    magnitude = np.minimum(1, np.linalg.norm(u - v, axis=1))
    trajectory = np.where(direction_available, .5 * magnitude + .25 * (1 - np.clip(cosine, -1, 1)), magnitude)
    raw = np.array([distance, abs(a - b) / 180, trajectory]).T
    valid = np.isfinite(raw)
    denominator = (valid * WEIGHTS).sum(axis=1)
    values = (np.nan_to_num(raw) * WEIGHTS).sum(axis=1) / np.where(valid.sum(axis=1) >= 2, denominator, np.nan)
    per_frame_conf = np.where(point_weights > 0, point_weights, np.inf).min(axis=1)
    per_frame_conf[~np.isfinite(per_frame_conf)] = 0
    return np.clip(values, 0, 1), per_frame_conf, (angle_name, a, b, length_u, length_v, distance)


def locate(values, times, end):
    smoothed = np.full_like(values, np.nan)
    for i, value in enumerate(values):
        if not np.isfinite(value):
            continue
        window = values[max(0, i - 3):min(len(values), i + 5)]
        if np.isfinite(window).mean() >= .7:
            smoothed[i] = np.nanmean(window)
    boundaries = np.append(times, end)
    marked = np.flatnonzero(smoothed >= .35)
    groups = np.split(marked, np.flatnonzero(np.diff(marked) != 1) + 1)
    spans = []
    for group in groups:
        if not len(group):
            continue
        a, b = group[0], group[-1] + 1
        if boundaries[b] - boundaries[a] < 500:
            continue
        if spans and boundaries[a] - boundaries[spans[-1][1]] <= 300 and np.isfinite(values[spans[-1][1]:a]).all():
            spans[-1][1] = b
        else:
            spans.append([a, b])
    return [(a, b, int(boundaries[a]), int(boundaries[b]), float(np.nanmax(smoothed[a:b]))) for a, b in spans]


def similarity(value):
    return round(100 * (1 - float(value)), 1) if np.isfinite(value) else None


def analysis_window(parameters, reference_duration, practice_duration):
    offset = parameters.offset_ms
    start = max(0, -offset)
    end = min(reference_duration, practice_duration - offset)
    if end - start < 1000:
        raise ReviewError("INSUFFICIENT_OVERLAP", "可比较区间不足 1 秒，请调整起始时间")
    selected = parameters.analysis_range
    if selected is not None:
        if selected.start_ms < start or selected.end_ms > end or selected.end_ms - selected.start_ms < 1000:
            raise ReviewError("INVALID_ANALYSIS_RANGE", "请选择重叠区间内至少 1 秒的复盘范围")
        return selected.start_ms, selected.end_ms
    return start, end


def compare(job_id, run_id, parameters, videos, reference, practice):
    offset = parameters.offset_ms
    start, end = analysis_window(parameters, videos["reference"]["duration_ms"], videos["practice"]["duration_ms"])
    if not all(any(p["valid"] for f in frames for p in f["landmarks"]) for frames in (reference, practice)):
        raise ReviewError("POSE_NOT_FOUND", "至少一段视频未检测到可靠的人体姿态")
    rt, rp, rc, r_coverage = prepare(reference, videos["reference"], False)
    pt, pp, pc, p_coverage = prepare(practice, videos["practice"], parameters.mirror_practice)
    mask = (rt >= start) & (rt < end)
    times = rt[mask]
    prac, pc = resample(pt, pp, pc, times + offset)
    ref, confidence = rp[mask], np.minimum(rc[mask], pc)
    segments, timeline, regions, scores = [], [], [], []
    for region in REGIONS:
        values, quality, evidence_data = measure(ref, prac, confidence, region)
        coverage = float(np.isfinite(values).mean())
        adequate = coverage >= .7
        mean = float(np.nanmean(values)) if adequate else np.nan
        regions.append({"region": region, "similarity": similarity(mean), "coverage": round(coverage, 3)})
        timeline.extend({"reference_ms": int(t), "practice_ms": int(t + offset), "region": region,
                         "similarity": similarity(v) if adequate else None} for t, v in zip(times, values))
        if not adequate:
            continue
        scores.append(mean)
        name, a, b, u, v, distance = evidence_data
        for lo, hi, t0, t1, peak in locate(values, times, end):
            evidence = []
            for metric, first, second, unit in (
                (name, a, b, "degree"), ("motion_amplitude", u, v, "torso_scale"),
                ("landmark_distance", np.zeros_like(distance), distance, "torso_scale"),
            ):
                one, two = first[lo:hi], second[lo:hi]
                both = np.isfinite(one) & np.isfinite(two)
                if both.any():
                    evidence.append({"metric": metric, "reference": round(float(np.median(one[both])), 2),
                                     "practice": round(float(np.median(two[both])), 2), "unit": unit})
            segments.append({"region": region, "severity": "high" if peak >= .55 else "medium",
                             "reference_start_ms": t0, "reference_end_ms": t1,
                             "practice_start_ms": t0 + offset, "practice_end_ms": t1 + offset,
                             "context_start_ms": max(start, t0 - 200), "context_end_ms": min(end, t1 + 200),
                             "peak_difference": round(peak, 3), "confidence": round(float(quality[lo:hi].mean()), 3),
                             "evidence": evidence})
    if not scores:
        raise ReviewError("INSUFFICIENT_POSE_DATA", "可比较的姿态数据不足", detail="请让全身持续入镜并尽量减少遮挡。")
    segments.sort(key=lambda s: (-s["peak_difference"], s["reference_start_ms"], s["region"]))
    segments = [dict(s, id=f"seg_{i:03}") for i, s in enumerate(segments[:5], 1)]
    report = feedback(segments, parameters.allow_remote_feedback)
    return AnalysisResult(
        job_id=job_id, run_id=run_id, parameters=dict(parameters.model_dump(), sample_fps=15),
        algorithm_version=VERSION, generated_at=datetime.now(timezone.utc),
        quality={"reference_coverage": r_coverage, "practice_coverage": p_coverage,
                 "warnings": ["部分身体区域可比较数据不足。"] if len(scores) < len(REGIONS) else []},
        summary={"overall_similarity": similarity(np.mean(scores)), "comparable_duration_ms": end - start},
        regions=regions, timeline=sorted(timeline, key=lambda s: (s["reference_ms"], s["region"])),
        segments=segments, feedback=report,
    )
