# Dance Review Demo 3 · 舞蹈复盘

本地上传老师示范和自己的练习视频，试听共同音乐建议或手动对齐起点，然后查看骨骼、区域相似度、问题时间段和练习建议。视频分析由 MediaPipe 在本机完成。默认反馈使用本地规则。

Dance Review AI 当前处于 Phase 01 · Demo 产品探索与完善。接手项目先看 [当前状态](./PROJECT_STATUS.md) 和 [协作规则](./AGENTS.md)，试用反馈与本轮交付见 [Demo 3](./iterations/demo-03/RESULT.md)。

## 启动

macOS 或 Linux 用户在项目目录运行以下命令。脚本会选择 Python 3.12 或 3.11。如果已有用系统 Python 3.9 创建的 `.venv`，脚本会保留它并另建兼容环境。

```sh
bash start.command
```

启动后在桌面浏览器打开 [http://127.0.0.1:8002](http://127.0.0.1:8002)。本轮直接更新原项目，沿用 8002 端口。从 Git 仓库启动时，若缺少前端构建产物，脚本会用 Node.js 22 和 npm 安装前端依赖并构建。更新已有工作区后，可用下方构建命令重新生成前端。

用 `bash start.command --check` 查看将使用的 Python 和虚拟环境。也可用 `DANCE_PYTHON=/path/to/python3.12 bash start.command` 指定解释器。

Windows PowerShell 用户可用已安装的 Python 3.12 创建新环境。

```powershell
py -3.12 -m venv .venv-py312
.\.venv-py312\Scripts\python.exe -m pip install -r requirements.txt
.\.venv-py312\Scripts\python.exe -m scripts.setup_model
# 从源码启动且 frontend/dist/index.html 不存在时，先运行以下两条 npm 命令
npm ci --prefix frontend
npm run build --prefix frontend
.\.venv-py312\Scripts\python.exe -m uvicorn backend.app.main:app --host 127.0.0.1 --port 8002
```

首装依赖和下载模型需要网络。优先使用系统 FFmpeg 7.1+，否则回退至 imageio-ffmpeg 随包提供的二进制。系统有 ffprobe 时会额外探测视频轨道。模型安装脚本会校验三个模型的 SHA-256。安装后可断网使用本地分析和规则建议。

默认优先使用 MediaPipe Pose Landmarker VIDEO 模式。如果后台环境无法初始化图形服务，会用 OpenCV DNN 在 CPU 上运行 MediaPipe 人体检测和 33 点姿态模型。兼容权重来自 [OpenCV Zoo 人体检测](https://github.com/opencv/opencv_zoo/tree/main/models/person_detection_mediapipe) 和 [OpenCV Zoo 姿态估计](https://github.com/opencv/opencv_zoo/tree/main/models/pose_estimation_mediapipe)。

## 复盘一次练习

1. 选择两段 5–120 秒、短边至少 360 像素的 MP4、MOV 或 WebM。拍摄时尽量保持单人全身可见，角度与距离接近。
2. 有共同音乐建议时，可分别试听两路，点击「载入音乐建议」，拖动任一进度条微调，再点「对齐这两帧」。无建议时可分别手动选帧。需要时可镜像练习画面。
3. 用同步进度条查看双方画面。拖动「复盘范围」的两端把手，可只分析选中时间段。同步进度条仍可回看整个重叠区间。
4. 分析后点击时间轴上的红段，两边会停到对应帧，下方显示当前动作的观测证据和练习建议。灰色标记表示证据不足，整体与分部位相似度可在「相似度概览」展开。
5. 调整对齐、范围或镜像后可重新分析，复用已提取的骨骼。可用「删除本次数据」清除本轮及历史轮次的本地文件。

预览代理为 15 fps 静音视频。2D 指标受机位、景深和遮挡影响，特别大的角度差或置信度不足时建议先复查画面。相似度仅表示当前两段视频的可观测相似程度。

## 配置

| 服务端变量 | 用途 |
|---|---|
| `DANCE_MODEL_PATH` | 已校验的本地模型，默认 `models/pose_landmarker_lite.task` |
| `DANCE_POSE_ENGINE` | 设为 `cpu` 可直接使用 OpenCV 兼容路径，默认先尝试 Pose Landmarker |
| `DANCE_DATA_DIR` | 本地数据目录，默认 `data/jobs` |
| `DANCE_RETENTION_HOURS` | 中间数据保留时长，默认 24 小时 |
| `LLM_API_KEY`、`LLM_MODEL` | 可选。两者均配置后显示本轮远程辅助开关 |
| `LLM_ENDPOINT` | HTTPS OpenAI 兼容 Chat Completions 地址。默认 `https://api.openai.com/v1/chat/completions` |

远程辅助选择预设练习，仅在本轮主动开启且有有效差异时调用。外发的是片段编号、参考区间、严重度、身体部位及聚合指标值与单位。报告中的事实与分数来自本地算法。超时或响应无效时会保留本地建议。

## 开发与测试

服务启动后可查看 [本地 OpenAPI 接口](http://127.0.0.1:8002/docs)。前端开发模式使用 `npm run dev --prefix frontend`。以下示例使用 `.venv`。如果启动脚本选择了 `.venv-py312` 或 `.venv-py311`，换成屏幕上打印的目录。

```sh
.venv/bin/python -m pytest -q
DANCE_TEST_VIDEO=/absolute/path/to/stable-video.mp4 DANCE_MOVING_TEST_VIDEO=/absolute/path/to/moving-video.mp4 .venv/bin/python -m pytest -q
npm run build --prefix frontend
node --experimental-strip-types --test frontend/tests/timeline.test.mjs
```

无需 Key。真实视频测试验证上传、姿态分析、偏移重算、缓存、视频范围请求和删除。请使用获授权的单人全身视频。研发验收及剩余工作见 [TEST_REPORT.md](./docs/TEST_REPORT.md) 和 [PROGRESS.md](./docs/PROGRESS.md)。
