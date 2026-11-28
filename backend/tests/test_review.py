import json
import os
import subprocess
import time
from pathlib import Path
from threading import Event

import numpy as np
import pytest
from fastapi.testclient import TestClient

from backend.app import feedback
from backend.app.compare import angles, compare, locate, prepare
from backend.app.contracts import Parameters, ReviewError
from backend.app.main import LocalStore, app
from backend.app.media import ffmpeg, make_proxy


def skeleton(duration=6, *, width=640, height=480, arm=False, missing=False):
    put = {
        11: (260, 125), 12: (380, 125), 13: (190, 140), 14: (450, 140),
        15: (130, 125), 16: (510, 125), 23: (275, 230), 24: (365, 230),
        25: (270, 320), 26: (370, 320), 27: (265, 410), 28: (375, 410),
        31: (263, 430), 32: (378, 430),
    }
    if arm:
        put[14] = (220, 150)
        put[16] = (355, 100)
    landmarks = [
        {"id": j, "x": put[j][0] / width, "y": put[j][1] / height,
         "visibility": 1.0, "presence": 1.0, "valid": not missing}
        for j in put
    ]
    return [{"timestamp_ms": round(i * 1000 / 15), "landmarks": landmarks} for i in range(duration * 15)]


def compare_fixture(reference, practice, offset=0, analysis_range=None):
    video = {"duration_ms": 6000, "width": 640, "height": 480}
    return compare("test", 2, Parameters(offset_ms=offset, mirror_practice=False, analysis_range=analysis_range),
                   {"reference": video, "practice": video}, reference, practice)


def test_same_motion_and_alignment():
    good = skeleton()
    result = compare_fixture(good, good, -500)
    assert result.summary.overall_similarity == 100
    assert result.summary.comparable_duration_ms == 5500
    assert all(point.practice_ms - point.reference_ms == -500 for point in result.timeline)
    assert result.feedback.source == "rules"
    assert result.segments == []


@pytest.mark.parametrize("offset", [-500, 500])
def test_selected_range_caps_timeline_and_segment(offset):
    selected = {"start_ms": 1400, "end_ms": 3900}
    result = compare_fixture(skeleton(), skeleton(arm=True), offset, selected)
    assert result.parameters.analysis_range.model_dump() == selected
    assert result.summary.comparable_duration_ms == 2500
    assert result.timeline and all(1400 <= point.reference_ms < 3900 for point in result.timeline)
    assert all(point.practice_ms == point.reference_ms + offset for point in result.timeline)
    assert len(result.segments) == 1
    segment = result.segments[0]
    assert segment.region == "right_arm"
    assert 1400 <= segment.reference_start_ms < segment.reference_end_ms <= 3900
    assert segment.practice_start_ms == segment.reference_start_ms + offset
    assert segment.practice_end_ms == segment.reference_end_ms + offset


@pytest.mark.parametrize("selected", [
    {"start_ms": 0, "end_ms": 2300},
    {"start_ms": 1500, "end_ms": 2200},
    {"start_ms": 4900, "end_ms": 6100},
    {"start_ms": 3200, "end_ms": 1400},
])
def test_invalid_range_is_rejected(selected):
    with pytest.raises(ReviewError) as failure:
        compare_fixture(skeleton(), skeleton(), -500, selected)
    assert failure.value.info.code == "INVALID_ANALYSIS_RANGE"


def test_angle_ignores_canvas_shape():
    _, a, _, _ = prepare(skeleton(width=640, height=480), {"width": 640, "height": 480}, False)
    _, b, _, _ = prepare(skeleton(width=960, height=630), {"width": 960, "height": 630}, False)
    np.testing.assert_allclose(angles(a, (12, 14, 16)), angles(b, (12, 14, 16)), atol=.1)


def test_right_arm_and_no_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    result = compare_fixture(skeleton(), skeleton(arm=True))
    assert {segment.region for segment in result.segments} == {"right_arm"}
    assert result.feedback.source == "rules"
    assert result.feedback.items[0].segment_id == result.segments[0].id


def test_feedback_leads_with_meaningful_evidence(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    segment = {"id": "test", "region": "left_arm", "confidence": .9, "evidence": [
        {"metric": "left_elbow_angle", "reference": 176.5, "practice": 176.4, "unit": "degree"},
        {"metric": "landmark_distance", "reference": 0, "practice": 1.1, "unit": "torso_scale"},
        {"metric": "motion_amplitude", "reference": .02, "practice": .88, "unit": "torso_scale"},
    ]}
    item = feedback.feedback([segment], False)["items"][0]
    assert "位置偏差" in item["observation"]
    assert "1.1" in item["observation"]
    assert "176.5" not in item["observation"]


def test_missing_pose_and_overlap():
    with pytest.raises(ReviewError, match="未检测到"):
        compare_fixture(skeleton(), skeleton(missing=True))
    with pytest.raises(ReviewError, match="不足 1 秒"):
        compare_fixture(skeleton(), skeleton(), 5100)


def test_missing_frames_split_segments():
    times = np.array([round(i * 1000 / 15) for i in range(40)])
    values = np.full(40, .7)
    values[15:17] = np.nan
    spans = locate(values, times, 2667)
    assert len(spans) == 2
    assert spans[0][3] <= spans[1][2]


def test_provider_consent_and_fallback(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "unused-test-value")
    monkeypatch.setenv("LLM_MODEL", "test-model")
    calls = []
    monkeypatch.setattr(feedback, "remote_choices", lambda segments, config: calls.append(1) or {"seg_001": "trace"})
    segments = [{"id": "seg_001", "region": "right_arm", "confidence": .9, "evidence": []}]
    assert feedback.feedback(segments, False)["source"] == "rules"
    assert feedback.feedback([], True)["source"] == "rules"
    assert not calls
    assert feedback.feedback(segments, True)["source"] == "llm"
    assert calls == [1]

    def fails(*args):
        raise TimeoutError

    monkeypatch.setattr(feedback, "remote_choices", fails)
    assert feedback.feedback(segments, True)["source"] == "rules"


def until_terminal(client, job_id):
    deadline = time.monotonic() + 150
    while time.monotonic() < deadline:
        job = client.get(f"/api/v1/jobs/{job_id}").json()
        if job["status"] not in {"validating", "processing"}:
            return job
        time.sleep(.08)
    raise AssertionError("Job did not complete")


def test_http_error_contract(tmp_path, monkeypatch):
    monkeypatch.setenv("DANCE_DATA_DIR", str(tmp_path))
    with TestClient(app, base_url="http://localhost") as client:
        response = client.get("/api/v1/jobs/unknown")
        assert response.status_code == 404 and response.json()["error"]["code"] == "JOB_NOT_FOUND"
        assert client.get("/api/v1/health", headers={"Origin": "https://example.org"}).status_code == 403
        assert client.post("/api/v1/jobs/unknown/analyze", json={"offset_ms": "1", "mirror_practice": False}).status_code == 422
        upload = {"reference": ("bad.mp4", b"broken"), "practice": ("bad.mp4", b"broken")}
        job_id = client.post("/api/v1/jobs", files=upload).json()["job_id"]
        job = until_terminal(client, job_id)
        assert job["status"] == "failed" and job["error"]["code"] == "VIDEO_UNSUPPORTED"
        assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 204
        assert not (tmp_path / job_id).exists()


def test_varying_frame_rate_preserves_source_pts(tmp_path):
    source = tmp_path / "input.mp4"
    subprocess.run([
        ffmpeg(), "-hide_banner", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=640x480:r=30:d=6",
        "-vf", r"select=not(mod(n\,7))+not(mod(n\,10))", "-fps_mode", "vfr",
        "-c:v", "libx264", "-threads", "2", str(source),
    ], check=True)
    source.replace(tmp_path / "reference.upload")
    info = make_proxy(tmp_path, "reference", Event())
    mapping = json.loads((tmp_path / "reference.timestamps.json").read_text())["source_pts_ms"]
    assert 5600 < info["duration_ms"] <= 6100
    assert mapping[0] == 0
    assert mapping == sorted(mapping)
    assert len(set(mapping)) < len(mapping)
    assert all(source <= round(i * 1000 / 15) for i, source in enumerate(mapping))


def test_delete_waits_for_writer(tmp_path, monkeypatch):
    monkeypatch.setenv("DANCE_DATA_DIR", str(tmp_path))
    started = Event()

    def wait_for_delete(store, entry):
        started.set()
        assert entry["cancel"].wait(5)
        (store.folder(entry) / "temporary-output").write_text("finishing a write")
        store.update(entry, status="ready")

    monkeypatch.setattr(LocalStore, "prepare", wait_for_delete)
    with TestClient(app, base_url="http://localhost") as client:
        data = {"reference": ("a.mp4", b"first"), "practice": ("b.mp4", b"second")}
        job_id = client.post("/api/v1/jobs", files=data).json()["job_id"]
        assert started.wait(5)
        assert client.delete(f"/api/v1/jobs/{job_id}").status_code == 204
        assert not (tmp_path / job_id).exists()
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 404


@pytest.mark.parametrize(("env", "offsets"), [
    ("DANCE_TEST_VIDEO", (0, -500, 500)),
    ("DANCE_MOVING_TEST_VIDEO", (0,)),
])
def test_real_pipeline_cache_range_delete(tmp_path, monkeypatch, env, offsets):
    if not os.getenv(env):
        pytest.skip("requires a local authorised video fixture")
    monkeypatch.setenv("DANCE_DATA_DIR", str(tmp_path))
    payload = Path(os.environ[env]).read_bytes()
    with TestClient(app, base_url="http://localhost") as client:
        result = client.post("/api/v1/jobs", files={"reference": ("reference.mp4", payload), "practice": ("practice.mp4", payload)})
        assert result.status_code == 202, result.text
        job_id = result.json()["job_id"]
        endpoint = f"/api/v1/jobs/{job_id}"
        job = until_terminal(client, job_id)
        assert job["status"] == "ready", job
        for run_id, offset in enumerate(offsets, 1):
            parameters = {"offset_ms": offset, "mirror_practice": False}
            if run_id > 1:
                invalid = dict(parameters, analysis_range={"start_ms": 500, "end_ms": 1200})
                rejected = client.post(endpoint + "/analyze", json=invalid)
                assert rejected.status_code == 422
                assert rejected.json()["error"]["code"] == "INVALID_ANALYSIS_RANGE"
                assert client.get(endpoint + "/result").json()["run_id"] == run_id - 1
                parameters["analysis_range"] = {"start_ms": 1000, "end_ms": 4000}
            next_run = client.post(endpoint + "/analyze", json=parameters)
            assert next_run.status_code == 202, next_run.text
            assert next_run.json()["run_id"] == run_id
            job = until_terminal(client, job_id)
            assert job["status"] == "completed", job
            report = client.get(endpoint + "/result").json()
            assert report["run_id"] == run_id and report["feedback"]["source"] == "rules"
            assert all(p["practice_ms"] - p["reference_ms"] == offset for p in report["timeline"])
            cache = (tmp_path / job_id / "practice.pose.json").stat().st_mtime_ns
            if run_id == 1:
                assert report["summary"]["overall_similarity"] > 95
                before = cache
            else:
                assert before == cache
                assert report["parameters"]["analysis_range"] == parameters["analysis_range"]
                assert report["summary"]["comparable_duration_ms"] == 3000
                assert all(1000 <= p["reference_ms"] < 4000 for p in report["timeline"])
        media = client.get(endpoint + "/assets/reference.skeleton.mp4", headers={"Range": "bytes=0-31"})
        assert media.status_code == 206 and len(media.content) == 32
        assert client.delete(endpoint).status_code == 204
        assert client.get(endpoint + "/assets/reference.mp4").status_code == 404
        assert not (tmp_path / job_id).exists()
