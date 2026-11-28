"""Download and verify the local MediaPipe model once before going offline."""

from pathlib import Path
from urllib.request import urlopen

from backend.app.media import MODEL_SHA256, digest, model_path
from backend.app.pose_engine import CPU_FILES

URL = (
    "https://storage.googleapis.com/mediapipe-models/"
    "pose_landmarker/pose_landmarker_lite/float16/1/pose_landmarker_lite.task"
)


def install(target: Path, url: str, checksum: str):
    if target.is_file() and digest(target) == checksum:
        print(f"Model verified: {target}")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".download")
    try:
        with urlopen(url, timeout=60) as response:
            with temp.open("wb") as output:
                while chunk := response.read(1024 * 1024):
                    output.write(chunk)
        if digest(temp) != checksum:
            raise SystemExit("Model checksum mismatch")
        temp.replace(target)
        print(f"Model installed: {target}")
    finally:
        temp.unlink(missing_ok=True)


if __name__ == "__main__":
    target = model_path()
    install(target, URL, MODEL_SHA256)
    base = "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models"
    for filename, (folder, checksum) in CPU_FILES.items():
        install(target.parent / filename, f"{base}/{folder}/{filename}", checksum)
