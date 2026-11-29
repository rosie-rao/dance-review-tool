import asyncio
import json
import logging
import os
import re
import shutil
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import FastAPI, File, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles

from .compare import VERSION, analysis_window, compare
from .contracts import AnalysisResult, Job, Parameters, ReviewError
from .feedback import provider
from .media import MAX_BYTES, MODEL_SHA256, SIDES, atomic_json, digest, extract, ffmpeg, make_proxy, model_path
from .music import prepare_music
from .pose_engine import CPU_FILES

API = "/api/v1"
LOG = logging.getLogger("dance_review")
PROJECT = Path(__file__).resolve().parents[2]
ASSETS = {f"{side}{suffix}.mp4" for side in SIDES for suffix in ("", ".skeleton")}


AUDIO_ASSETS = {f"{side}.audio.wav" for side in SIDES}


class LocalStore:
    def __init__(self, root):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.entries = {}
        self.work = ThreadPoolExecutor(max_workers=1)
        self.validating = False
        self.analysing = False
        for folder in self.root.iterdir():
            if not re.fullmatch("[0-9a-f]{32}", folder.name) or folder.is_symlink() or not folder.is_dir():
                continue
            try:
                stored = json.loads((folder / "manifest.json").read_text())
                job = Job.model_validate(stored)
                if job.job_id != folder.name:
                    continue
                entry = self.entries[job.job_id] = {"job": job, "cancel": threading.Event(), "future": None}
                if job.status in {"processing", "validating"}:
                    self.update(entry, status="failed", stage="interrupted",
                                error=ReviewError("PROCESSING_FAILED", "上轮处理因服务重启而中断", retryable=True).info)
            except (ValueError, OSError):
                shutil.rmtree(folder, ignore_errors=True)
        self.cleanup()

    def folder(self, entry):
        return self.root / entry["job"].job_id

    def get(self, identifier, include_deleted=False):
        entry = self.entries.get(identifier)
        if not entry or (entry["job"].status == "deleted" and not include_deleted):
            raise ReviewError("JOB_NOT_FOUND", "任务不存在或已清理", status=404)
        return entry

    def update(self, entry, **fields):
        with self.lock:
            if entry["cancel"].is_set() and fields.get("status") != "deleted":
                return
            updated = Job.model_validate({**entry["job"].model_dump(), **fields})
            atomic_json(self.folder(entry) / "manifest.json", updated.model_dump(mode="json"))
            entry["job"] = updated
            if updated.status in {"ready", "completed", "failed"}:
                for kind in ("validating", "analysing"):
                    if getattr(self, kind) is entry:
                        setattr(self, kind, False)

    def execute(self, entry, kind, operation):
        started = time.monotonic()
        try:
            operation()
        except Exception as error:
            info = error if isinstance(error, ReviewError) else ReviewError(
                "PROCESSING_FAILED", "处理失败，请检查依赖或重新尝试", retryable=True
            )
            LOG.warning("job=%s stage=%s code=%s error_type=%s",
                        entry["job"].job_id, kind, info.info.code, type(error).__name__)
            self.update(entry, status="failed", error=info.info, stage=kind)
        finally:
            with self.lock:
                if getattr(self, kind) is entry:
                    setattr(self, kind, False)
            LOG.info("job=%s stage=%s status=%s elapsed_ms=%s", entry["job"].job_id, kind,
                     entry["job"].status, round((time.monotonic() - started) * 1000))

    def prepare(self, entry):
        folder = self.folder(entry)
        videos = {}
        for i, side in enumerate(SIDES):
            meta = make_proxy(folder, side, entry["cancel"])
            videos[side] = dict(meta, url=f"{API}/jobs/{folder.name}/assets/{side}.mp4")
            self.update(entry, progress=40 + 40 * i)
        timestamp_offset = prepare_music(folder, videos, entry["cancel"])
        self.update(entry, status="ready", stage="calibration", progress=100, videos=videos,
                    music_offset_ms=timestamp_offset)

    def analyse(self, entry, run_id, parameters):
        folder = self.folder(entry)
        model = model_path()
        if not model.is_file() or digest(model) != MODEL_SHA256:
            raise ReviewError("MODEL_UNAVAILABLE", "本地姿态模型缺失或校验失败", retryable=True)
        videos = {side: video.model_dump() for side, video in entry["job"].videos.items()}
        analysis_window(parameters, videos["reference"]["duration_ms"], videos["practice"]["duration_ms"])
        poses = []
        for i, side in enumerate(SIDES):
            start = 5 + i * 40
            poses.append(extract(folder, side, entry["cancel"], lambda fraction: self.update(
                entry, stage=f"pose_{side}", progress=start + round(fraction * 39)
            ), model, MODEL_SHA256))
        self.update(entry, stage="compare", progress=88, previews_ready=True)
        if entry["cancel"].is_set():
            return
        result = compare(folder.name, run_id, parameters, videos, *poses)
        with self.lock:
            if entry["cancel"].is_set() or entry["job"].run_id != run_id:
                return
            directory = folder / "runs" / str(run_id)
            directory.mkdir(parents=True, exist_ok=True)
            atomic_json(directory / "result.json", result.model_dump(mode="json"))
            self.update(entry, status="completed", stage="report", progress=100)

    def delete(self, entry):
        with self.lock:
            if entry["job"].job_id not in self.entries:
                return
            self.update(entry, status="deleted", stage="deleted")
            entry["cancel"].set()
            future = entry["future"]
        if future:
            future.result()
        with self.lock:
            if entry["job"].job_id not in self.entries:
                return
            try:
                shutil.rmtree(self.folder(entry))
            except OSError as error:
                raise ReviewError("DELETE_FAILED", "清理未完成，请重试", status=500, retryable=True) from error
            self.entries.pop(entry["job"].job_id)

    def cleanup(self):
        ttl = max(1, float(os.getenv("DANCE_RETENTION_HOURS", "24"))) * 3600
        with self.lock:
            entries = [
                entry for entry in self.entries.values()
                if entry["job"].status == "deleted" or (
                    entry["job"].status not in {"processing", "validating"}
                    and time.time() - (self.folder(entry) / "manifest.json").stat().st_mtime >= ttl)
            ]
        for entry in entries:
            try:
                self.delete(entry)
            except ReviewError:
                LOG.warning("Unable to clean up an expired job")


@asynccontextmanager
async def lifespan(app):
    store = app.state.store = LocalStore(Path(os.getenv("DANCE_DATA_DIR", "data/jobs")))

    async def janitor():
        while True:
            await asyncio.sleep(300)
            await asyncio.to_thread(store.cleanup)

    cleanup = asyncio.create_task(janitor())
    try:
        yield
    finally:
        cleanup.cancel()
        with store.lock:
            for entry in store.entries.values():
                entry["cancel"].set()
        store.work.shutdown(cancel_futures=True)


app = FastAPI(title="Dance Review", version=VERSION, lifespan=lifespan)


@app.middleware("http")
async def local_only(request: Request, call_next):
    host = request.url.hostname
    origin = request.headers.get("origin")
    if host not in {"localhost", "127.0.0.1", "::1"} or (
        origin and urlsplit(origin).hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        return JSONResponse({"error": {"code": "LOCAL_ONLY", "message": "仅允许本机访问"}}, status_code=403)
    if request.method == "POST" and request.url.path == f"{API}/jobs":
        length = request.headers.get("content-length", "")
        if not length.isdigit() or len(length) > 10:
            return JSONResponse({"error": {"code": "LENGTH_REQUIRED", "message": "上传需要有效的文件大小"}}, status_code=411)
        if int(length) > MAX_BYTES * 2 + 65536:
            return JSONResponse({"error": {"code": "FILE_TOO_LARGE", "message": "单个视频不能超过 200 MB"}}, status_code=413)
    response = await call_next(request)
    if request.url.path.startswith(API):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(ReviewError)
async def review_error(request, error):
    return JSONResponse({"error": error.info.model_dump()}, status_code=error.status)


@app.exception_handler(RequestValidationError)
async def validation_error(request, error):
    return await review_error(request, ReviewError("INVALID_REQUEST", "请检查上传文件或校准参数"))


@app.get(f"{API}/health")
def health():
    config = provider()
    model = model_path()
    available = model.is_file() and all((model.parent / name).is_file() for name in CPU_FILES)
    return {"ffmpeg": Path(ffmpeg()).is_file(), "ffprobe": bool(shutil.which("ffprobe")),
            "pose_model": available, "llm_configured": bool(config),
            "llm_recipient": urlsplit(config[0]).hostname if config else None, "algorithm_version": VERSION}


@app.post(f"{API}/jobs", status_code=202, response_model=Job)
def upload(request: Request, reference: UploadFile = File(), practice: UploadFile = File()):
    store = request.app.state.store
    with store.lock:
        if store.validating or store.analysing:
            raise ReviewError("WORKER_BUSY", "当前有视频正在处理，请稍后重试", status=429, retryable=True)
        store.validating = True
    identifier = uuid.uuid4().hex
    directory = store.root / identifier
    entry = {"job": Job(job_id=identifier, status="validating", stage="upload", progress=0),
             "cancel": threading.Event(), "future": None}
    try:
        directory.mkdir()
        for side, uploaded in zip(SIDES, (reference, practice)):
            if not uploaded.size or uploaded.size > MAX_BYTES:
                raise ReviewError("FILE_TOO_LARGE" if uploaded.size else "VIDEO_UNSUPPORTED",
                                  "单个视频大小需在 0 至 200 MB 之间",
                                  status=413 if uploaded.size else 422)
            with (directory / f"{side}.upload").open("xb") as target:
                shutil.copyfileobj(uploaded.file, target, length=1024 * 1024)
        with store.lock:
            store.update(entry, stage="preprocess", progress=5)
            store.entries[identifier] = entry
            store.validating = entry
            entry["future"] = store.work.submit(store.execute, entry, "validating", lambda: store.prepare(entry))
            return entry["job"]
    except Exception:
        shutil.rmtree(directory, ignore_errors=True)
        with store.lock:
            store.entries.pop(identifier, None)
            store.validating = False
        raise


@app.get(f"{API}/jobs/{{identifier}}", response_model=Job)
def status(identifier: str, request: Request):
    store = request.app.state.store
    with store.lock:
        return store.get(identifier)["job"]


@app.post(f"{API}/jobs/{{identifier}}/analyze", status_code=202, response_model=Job)
def analyze(identifier: str, parameters: Parameters, request: Request):
    store = request.app.state.store
    with store.lock:
        entry = store.get(identifier)
        previous = entry["job"]
        if previous.status == "processing":
            raise ReviewError("JOB_BUSY", "本任务正在分析", status=409)
        if not previous.videos:
            raise ReviewError("JOB_NOT_READY", "视频尚未准备好", status=409)
        analysis_window(parameters, previous.videos["reference"].duration_ms, previous.videos["practice"].duration_ms)
        if store.analysing or store.validating:
            raise ReviewError("WORKER_BUSY", "当前有视频正在处理，请稍后重试", status=429, retryable=True)
        run_id = (previous.run_id or 0) + 1
        store.update(entry, run_id=run_id, status="processing", stage="pose_reference",
                     error=None, parameters=parameters, progress=0)
        store.analysing = entry
        entry["future"] = store.work.submit(store.execute, entry, "analysing",
                                            lambda: store.analyse(entry, run_id, parameters))
        return entry["job"]


@app.get(f"{API}/jobs/{{identifier}}/result", response_model=AnalysisResult)
def result(identifier: str, request: Request):
    store = request.app.state.store
    with store.lock:
        entry = store.get(identifier)
        job = entry["job"]
        if job.status != "completed":
            raise ReviewError("RESULT_NOT_READY", "本轮报告尚未就绪", status=409)
        return AnalysisResult.model_validate_json((store.folder(entry) / "runs" / str(job.run_id) / "result.json").read_text())


@app.get(f"{API}/jobs/{{identifier}}/assets/{{name}}")
def asset(identifier: str, name: str, request: Request):
    store = request.app.state.store
    with store.lock:
        entry = store.get(identifier)
        job = entry["job"]
        path = store.folder(entry) / name
        is_audio = name in AUDIO_ASSETS
        if (name not in ASSETS and not is_audio) or not job.videos or (
            name.endswith(".skeleton.mp4") and not job.previews_ready
        ) or (is_audio and job.music_offset_ms is None) or not path.is_file():
            raise ReviewError("ASSET_NOT_FOUND", "视频预览不存在", status=404)
        requested = request.headers.get("range")
        if requested is not None and not re.fullmatch(r"bytes=(?:\d{1,12}-\d{0,12}|-\d{1,12})", requested):
            return Response(status_code=416, headers={"Content-Range": f"bytes */{path.stat().st_size}"})
        return FileResponse(path, media_type="audio/wav" if is_audio else "video/mp4")


@app.delete(f"{API}/jobs/{{identifier}}", status_code=204)
def delete(identifier: str, request: Request):
    store = request.app.state.store
    with store.lock:
        entry = store.get(identifier, include_deleted=True)
    store.delete(entry)
    return Response(status_code=204)


if (PROJECT / "frontend" / "dist" / "index.html").is_file():
    app.mount("/", StaticFiles(directory=PROJECT / "frontend" / "dist", html=True), name="frontend")
