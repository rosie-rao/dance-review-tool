"""Single-person MediaPipe inference with OpenCV Zoo CPU compatibility."""

from contextlib import contextmanager
from typing import NamedTuple

import numpy as np


CPU_FILES = {
    "person_detection_mediapipe_2023mar.onnx": (
        "person_detection_mediapipe", "47fd5599d6fa17608f03e0eb0ae230baa6e597d7e8a2c8199fe00abea55a701f"
    ),
    "pose_estimation_mediapipe_2023mar.onnx": (
        "pose_estimation_mediapipe", "9d89c599319a18fb7d2e28451a883476164543182bafca5f09eb2cf767ed2f3f"
    ),
}


class Point(NamedTuple):
    x: float
    y: float
    z: float
    visibility: float
    presence: float


def sigmoid(value):
    return 1 / (1 + np.exp(-np.clip(value, -80, 80)))


class CvPose:
    def __init__(self, cv, model_dir):
        self.cv = cv
        self.detector, self.landmarker = [cv.dnn.readNet(str(model_dir / name)) for name in CPU_FILES]
        for network in (self.detector, self.landmarker):
            network.setPreferableBackend(cv.dnn.DNN_BACKEND_OPENCV)
            network.setPreferableTarget(cv.dnn.DNN_TARGET_CPU)
        self.anchors = np.array([
            ((column + .5) / cells, (row + .5) / cells)
            for cells, repeats in ((28, 2), (14, 2), (7, 6))
            for row in range(cells) for column in range(cells) for _ in range(repeats)
        ])

    def __call__(self, rgb, timestamp_ms):
        height, width = rgb.shape[:2]
        ratio = 224 / max(height, width)
        resized = self.cv.resize(rgb, (max(1, int(width * ratio)), max(1, int(height * ratio))))
        left, top = (224 - resized.shape[1]) // 2, (224 - resized.shape[0]) // 2
        canvas = np.zeros((224, 224, 3), np.float32)
        canvas[top:top + resized.shape[0], left:left + resized.shape[1]] = resized / 127.5 - 1
        self.detector.setInput(canvas.transpose(2, 0, 1)[None])
        deltas, scores = self.detector.forward(self.detector.getUnconnectedOutLayersNames())
        index = int(np.argmax(scores))
        if scores.reshape(-1)[index] < 0:
            return []
        # The detector provides the hip centre and a point on the circle covering the whole pose.
        keypoints = (deltas[0, index, 4:8].reshape(2, 2) +
                     self.anchors[index] * 224 - [left, top]) / ratio
        center, extent = keypoints
        axis = extent - center
        radius = float(np.linalg.norm(axis))
        if not np.isfinite(radius) or radius < 5:
            return []
        angle = np.degrees(np.pi / 2 - np.arctan2(-axis[1], axis[0]))
        scale = 128 / radius
        matrix = self.cv.getRotationMatrix2D(tuple(center), float(angle), scale)
        matrix[:, 2] += [128 - center[0], 128 - center[1]]
        crop = self.cv.warpAffine(rgb, matrix, (256, 256)).astype(np.float32) / 255
        self.landmarker.setInput(crop[None])
        raw, confidence, *_ = self.landmarker.forward(self.landmarker.getUnconnectedOutLayersNames())
        if float(confidence.item()) < .5:
            return []
        points = raw.reshape(39, 5)[:33].astype(float)
        inverse = self.cv.invertAffineTransform(matrix)
        points[:, :2] = self.cv.transform(points[None, :, :2], inverse)[0] / [width, height]
        points[:, 2] /= scale * width
        points[:, 3:] = sigmoid(points[:, 3:])
        return [Point(*map(float, point)) for point in points] if np.isfinite(points).all() else []


@contextmanager
def open_engine(cv, model, use_cpu):
    if not use_cpu:
        import mediapipe as mp

        options = mp.tasks.vision.PoseLandmarkerOptions(
            base_options=mp.tasks.BaseOptions(model_asset_path=str(model), delegate=mp.tasks.BaseOptions.Delegate.CPU),
            running_mode=mp.tasks.vision.RunningMode.VIDEO,
            num_poses=1,
        )
        try:
            landmarker = mp.tasks.vision.PoseLandmarker.create_from_options(options)
        except RuntimeError as error:
            if not any(message in str(error) for message in ("kGpuService", "NSOpenGLPixelFormat", "EGL")):
                raise
        else:
            def detect(rgb, timestamp):
                result = landmarker.detect_for_video(mp.Image(image_format=mp.ImageFormat.SRGB, data=rgb), timestamp)
                return result.pose_landmarks[0] if result.pose_landmarks else []

            with landmarker:
                yield detect, "mediapipe_tasks"
            return
    yield CvPose(cv, model.parent), "opencv_mediapipe"
