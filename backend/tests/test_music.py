import numpy as np
import pytest

from backend.app.music import SAMPLE_RATE, match_offset


@pytest.mark.parametrize("delay", [731, -482])
def test_music_matches_a_common_recording_with_different_leading_silence(delay):
    rng = np.random.default_rng(42)
    samples = rng.normal(0, .2, SAMPLE_RATE * 5)
    pad = np.zeros(abs(delay) * SAMPLE_RATE // 1000)
    early = np.r_[samples, pad]
    late = np.r_[pad, samples] * .4 + rng.normal(0, .012, len(early))
    assert match_offset(*(early, late) if delay > 0 else (late, early)) == delay


def test_silence_unrelated_and_periodic_audio_do_not_get_a_suggestion():
    rng = np.random.default_rng(42)
    n = SAMPLE_RATE * 5
    noise = rng.normal(0, .2, n)
    assert match_offset(np.zeros(n), noise) is None
    assert match_offset(noise, rng.normal(0, .2, n)) is None
    tone = np.sin(np.arange(n) * 2 * np.pi * 400 / SAMPLE_RATE)
    assert match_offset(tone, tone) is None


def test_upload_suggests_offset_and_only_serves_allowlisted_audio(tmp_path, monkeypatch):
    import subprocess

    from fastapi.testclient import TestClient

    from backend.app.main import app
    from backend.app.media import ffmpeg
    from backend.tests.test_review import until_terminal

    clips = []
    for delay in (250, 950):
        path = tmp_path / f"fixture-{delay}.mp4"
        subprocess.run([
            ffmpeg(), "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=360x640:r=15:d=7",
            "-f", "lavfi", "-i", "anoisesrc=color=pink:seed=52:d=5",
            "-af", f"adelay={delay}:all=1,apad", "-t", "7", "-c:v", "libx264",
            "-threads", "2", "-c:a", "aac", str(path),
        ], check=True)
        clips.append(path.read_bytes())

    monkeypatch.setenv("DANCE_DATA_DIR", str(tmp_path / "jobs"))
    with TestClient(app, base_url="http://localhost") as client:
        response = client.post("/api/v1/jobs", files=dict(zip(("reference", "practice"), clips)))
        assert response.status_code == 202
        job_id = response.json()["job_id"]
        job = until_terminal(client, job_id)
        assert job["status"] == "ready"
        assert abs(job["music_offset_ms"] - 700) <= 2
        base = f"/api/v1/jobs/{job_id}"
        audio = client.get(f"{base}/assets/practice.audio.wav", headers={"Range": "bytes=0-15"})
        assert audio.status_code == 206
        assert audio.headers["content-type"] == "audio/wav"
        assert audio.content.startswith(b"RIFF")
        assert client.get(f"{base}/assets/practice.upload").status_code == 404
        assert client.delete(base).status_code == 204
        assert not (tmp_path / "jobs" / job_id).exists()
