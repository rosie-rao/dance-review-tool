import hashlib
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from bisect import bisect_right
from importlib.metadata import version
from pathlib import Path

from .contracts import Landmark, PoseFrame, ReviewError
from .pose_engine import CPU_FILES, open_engine

FPS = 15
MAX_BYTES = 200_000_000
MODEL_SHA256 = "59929e1d1ee95287735ddd833b19cf4ac46d29bc7afddbbf6753c459690d574a"
SIDES = ("reference", "practice")
INPUT_FLAGS = [
    "-protocol_whitelist", "file",
    "-format_whitelist", "mov,mp4,m4a,3gp,3g2,mj2,matroska,webm",
]
NAMES = (
    "nose left_eye_inner left_eye left_eye_outer right_eye_inner right_eye "
    "right_eye_outer left_ear right_ear mouth_left mouth_right left_shoulder "
    "right_shoulder left_elbow right_elbow left_wrist right_wrist left_pinky "
    "right_pinky left_index right_index left_thumb right_thumb left_hip right_hip "
    "left_knee right_knee left_ankle right_ankle left_heel right_heel "
    "left_foot_index right_foot_index"
).split()
SKELETON = (
    (11, 12), (11, 13), (13, 15), (12, 14), (14, 16),
    (11, 23), (12, 24), (23, 24), (23, 25), (25, 27), (24, 26), (26, 28),
    (27, 29), (29, 31), (27, 31), (28, 30), (30, 32), (28, 32),
)


def ffmpeg():
    from imageio_ffmpeg import get_ffmpeg_exe

    return shutil.which("ffmpeg") or get_ffmpeg_exe()


def atomic_json(path, value):
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, allow_nan=False), encoding="utf-8")
    temporary.replace(path)


def run_media(args, cancel, timeout=155):
    with tempfile.TemporaryFile() as log:
        with subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=log, stderr=log) as process:
            deadline = time.monotonic() + timeout
            while process.poll() is None:
                if cancel.wait(0.05) or time.monotonic() > deadline:
                    process.kill()
                    process.wait()
                    raise ReviewError("PROCESSING_FAILED", "视频处理已取消或超时", retryable=True)
            if process.returncode:
                raise ReviewError("VIDEO_UNSUPPORTED", "无法解码或转换该视频")
        log.seek(0)
        return log.read().decode(errors="replace")


def make_proxy(folder, side, cancel):
    source = folder / f"{side}.upload"
    proxy = folder / f"{side}.mp4"
    mapping = folder / f"{side}.timestamps.json"
    if proxy.is_file() and mapping.is_file():
        return json.loads(mapping.read_text())["meta"]

    command = ffmpeg()
    probe = shutil.which("ffprobe")
    if probe:
        info = json.loads(run_media(
            [probe, "-v", "error", *INPUT_FLAGS, "-select_streams", "v:0",
             "-show_entries", "stream=width,height", "-of", "json", str(source)], cancel
        ))
        if not info.get("streams"):
            raise ReviewError("VIDEO_UNSUPPORTED", "文件没有视频轨道")
    stage = folder / f"{side}.partial.mp4"
    trace = run_media([
        command, "-nostdin", "-hide_banner", "-nostats", "-y", "-xerror",
        "-threads", "2", *INPUT_FLAGS, "-i", str(source), "-map", "0:v:0",
        "-an", "-sn", "-dn", "-map_metadata", "-1", "-map_chapters", "-1",
        "-filter_threads", "2", "-vf",
        "showinfo@origin,setpts=PTS-STARTPTS,showinfo@source,"
        "fps=15:start_time=0:round=up,"
        "scale=w='max(2,trunc(min(min(1280,iw*sar),1280*dar)/2)*2)':"
        "h='max(2,trunc(min(1280,ow/dar)/2)*2)',setsar=1,format=yuv420p,showinfo@proxy",
        "-t", "121", "-c:v", "libx264", "-threads", "2", "-preset", "veryfast",
        "-movflags", "+faststart", str(stage),
    ], cancel)
    pattern = r"showinfo@{}[^\n]+?\bn:\s*\d+[^\n]+?pts_time:([\d.eE+-]+)[^\n]+?\bs:(\d+)x(\d+)"
    frames = {
        name: re.findall(pattern.format(name), trace) for name in ("origin", "source", "proxy")
    }
    if not all(frames.values()):
        raise ReviewError("VIDEO_UNSUPPORTED", "视频没有可用的呈现时间戳")
    if min(map(int, frames["source"][0][1:])) < 360:
        raise ReviewError("VIDEO_RESOLUTION_LOW", "视频短边至少需要 360 像素")
    duration_ms = round(len(frames["proxy"]) * 1000 / FPS)
    if duration_ms < 5000:
        raise ReviewError("VIDEO_TOO_SHORT", "视频至少需要 5 秒")
    if duration_ms > 120000:
        raise ReviewError("VIDEO_TOO_LONG", "视频最多支持 120 秒")
    source_seconds = sorted(float(frame[0]) for frame in frames["source"])
    samples = [
        round(1000 * source_seconds[max(0, bisect_right(source_seconds, i / FPS + 0.000001) - 1)])
        for i in range(len(frames["proxy"]))
    ]
    width, height = map(int, frames["proxy"][0][1:])
    meta = {"width": width, "height": height, "duration_ms": duration_ms,
            "audio_origin_seconds": float(frames["origin"][0][0])}
    stage.replace(proxy)
    atomic_json(mapping, {"meta": meta, "source_pts_ms": samples})
    return meta


def digest(path):
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def model_path():
    return Path(os.getenv("DANCE_MODEL_PATH", "models/pose_landmarker_lite.task"))


def extract(folder, side, cancel, progress, model, model_digest):
    import cv2

    use_cpu = os.getenv("DANCE_POSE_ENGINE") == "cpu"
    cpu_digests = [digest(model.parent / name) if (model.parent / name).is_file() else None for name in CPU_FILES]
    if any(actual != data[1] for actual, data in zip(cpu_digests, CPU_FILES.values())):
        raise ReviewError("MODEL_UNAVAILABLE", "CPU 兼容姿态模型缺失或校验失败，请重新运行模型安装脚本", retryable=True)
    key = [digest(folder / f"{side}.upload"), model_digest, cpu_digests, version("mediapipe"),
           cv2.__version__, "pose-v2", FPS, use_cpu]
    cache = folder / f"{side}.pose.json"
    preview = folder / f"{side}.skeleton.mp4"
    if cache.is_file() and preview.is_file():
        payload = json.loads(cache.read_text())
        if payload["key"] == key:
            progress(1)
            return payload["frames"]
    mapping = json.loads((folder / f"{side}.timestamps.json").read_text())
    width, height = (mapping["meta"][dimension] for dimension in ("width", "height"))
    stage = folder / f"{side}.skeleton.partial.mp4"
    capture = cv2.VideoCapture(str(folder / f"{side}.mp4"))
    frames = []
    try:
        with subprocess.Popen([
            ffmpeg(), "-nostdin", "-v", "error", "-y", "-f", "rawvideo",
            "-pixel_format", "bgr24", "-video_size", f"{width}x{height}",
            "-framerate", str(FPS), "-i", "pipe:0", "-c:v", "libx264",
            "-threads", "2", "-preset", "veryfast", "-pix_fmt", "yuv420p",
            "-movflags", "+faststart", str(stage),
        ], stdin=subprocess.PIPE, stderr=subprocess.DEVNULL) as encoder:
            try:
                with open_engine(cv2, model, use_cpu) as (detect, engine):
                    for i, source_time in enumerate(mapping["source_pts_ms"]):
                        if cancel.is_set():
                            raise ReviewError("PROCESSING_FAILED", "分析已取消")
                        ok, image = capture.read()
                        if not ok:
                            raise ReviewError("VIDEO_UNSUPPORTED", "分析代理缺少预期视频帧")
                        timestamp = round(i * 1000 / FPS)
                        rgb = cv2.cvtColor(image, cv2.COLOR_BGR2RGB)
                        points = detect(rgb, timestamp) or [None] * 33
                        landmarks = [
                            Landmark(id=j, name=NAMES[j],
                                     x=p.x if p else None, y=p.y if p else None, z=p.z if p else None,
                                     visibility=p.visibility if p else None, presence=p.presence if p else None,
                                     valid=bool(p and (p.visibility or 0) >= .5 and (p.presence or 0) >= .5
                                                and 0 <= p.x <= 1 and 0 <= p.y <= 1))
                            for j, p in enumerate(points)
                        ]
                        frames.append(PoseFrame(video_id=side, timestamp_ms=timestamp, source_pts_ms=source_time,
                                                frame_index=i, landmarks=landmarks).model_dump())
                        skeleton = [(int(p.x * width), int(p.y * height)) if p.valid else None for p in landmarks]
                        for start, end in SKELETON:
                            a, b = skeleton[start], skeleton[end]
                            if a and b:
                                cv2.line(image, a, b, (235, 194, 173), 2, cv2.LINE_AA)
                        for point in skeleton[11:]:
                            if point:
                                cv2.circle(image, point, 3, (236, 222, 200), -1, cv2.LINE_AA)
                        encoder.stdin.write(image.tobytes())
                        if i % 15 == 0:
                            progress((i + 1) / len(mapping["source_pts_ms"]))
                encoder.stdin.close()
                if encoder.wait(timeout=15):
                    raise ReviewError("PROCESSING_FAILED", "骨骼预览无法保存", retryable=True)
            finally:
                if encoder.poll() is None:
                    encoder.kill()
        stage.replace(preview)
        atomic_json(cache, {"key": key, "engine": engine, "frames": frames})
        progress(1)
        return frames
    finally:
        capture.release()
