# Dance Review Demo — 技术方案

> 版本 v0.3 · Demo 2 · 更新日期 2026-11-28  
> 产品范围见 [PRD.md](./PRD.md)，执行约束见 [AGENTS.md](./AGENTS.md)，实施顺序见 [TASKS.md](./TASKS.md)。

当前试用及用户验收状态见 [PROJECT_STATUS.md](./PROJECT_STATUS.md)。本文件描述当前系统和已知限制，版本执行范围以经确认的 [迭代需求](./iterations/demo-02/REQUIREMENTS.md) 为准。

## 1. 架构与技术栈

本地单体开发形态，前后端分离：

- `frontend/`：React + TypeScript + Vite；原生 video 元素负责播放同步。
- `backend/`：启动脚本支持 Python 3.11 / 3.12，使用 FastAPI、Pydantic、NumPy、OpenCV、MediaPipe Tasks。
- 视频工具：系统 FFmpeg/ffprobe，统一探测、转码和生成预览。
- 存储：`data/jobs/{job_id}/` 本地目录和 `manifest.json`；不引入数据库。
- 已有测试：Pytest（后端、算法和集成）、Node.js 内置测试运行器（前端定位）、TypeScript / Vite 构建及记录在案的浏览器验证。见 [测试报告](./docs/TEST_REPORT.md)。

建议项目结构：

```text
.
├── AGENTS.md
├── PRD.md
├── TECH_SPEC.md
├── TASKS.md
├── README.md
├── .env.example
├── frontend/
├── backend/
│   ├── app/{api,core,models,services}/
│   └── tests/{unit,integration,fixtures}/
├── data/jobs/                 # gitignored
└── docs/{PROGRESS.md,TEST_REPORT.md}
```

长期管理文档位于项目根目录，各版次的反馈、确认范围和结果位于 `iterations/`，原研发进度和测试证据沿用 `docs/`。

## 2. 处理流水线

`upload → probe → preprocess → pose_extract → normalize → align_by_offset → compare → segment → feedback → persist`

FastAPI 以单进程运行，计算交给容量为 1 的后台执行器。manifest 在任务锁内以临时文件加原子替换写入。前端只读已发布产物。

| 操作 | 状态变化 | 可见结果 |
|---|---|---|
| 双文件接收完毕 | validating → ready 或 failed | ready 提供元数据及两段可播放代理 |
| 提交校准参数 | ready / completed / failed → processing | 仅允许源视频已验证且代理完整的任务进入分析 |
| 分析结束 | processing → completed 或 failed | 当前轮次成功提交后开放报告 |
| 服务重启 | validating / processing → failed | 保留已验证输入和完整姿态缓存，可重试分析或重新上传 |
| 删除 | 任意状态 → deleted | 立即关闭读取，取消并等待该任务的写入者退出后清理 |

每次接受分析请求时，在任务锁内递增整数 `run_id`（首次为 1）并冻结参数。结果先写入 `data/jobs/{job_id}/runs/{run_id}/`，发布前在同一把锁内核对当前轮次及状态。重跑期间结果接口返回 409。前端只渲染与最近一次提交的 job_id、run_id 均相符的响应，媒体和报告禁用浏览器持久缓存。

原始姿态缓存限定在同一任务内。键包含源文件摘要、模型文件摘要、提取代码版本、采样及预处理配置。双视频分别提交完整缓存，未完成文件不能命中。偏移和镜像作用于提取后的副本，调整它们只重算对齐、指标和反馈。

### 2.1 视频探测与预处理

ffprobe 获取容器、编码、宽高、时长、fps 和旋转信息。拒绝超限、零时长、无视频流或解码失败文件。生成内部分析代理视频：H.264、固定旋转、最长边不超过 1280、目标采样 15 fps，并保留从采样帧到原视频秒数的映射。音频不参与分析，可从代理中移除。

文件名由服务生成；不得直接拼接用户文件名。所有读写须验证解析后的路径仍位于当前任务目录。

代理采用方形像素并烘焙旋转。用解码帧的呈现时间戳（PTS）减首帧 PTS 建立各视频的本地零点。记录每个 15 fps 样点对应的源帧 PTS，可变帧率视频也按实际呈现时间匹配。模型使用严格递增的采样毫秒，遇到重复源帧保留映射。浏览器统一播放同一零点的代理。

### 2.2 姿态提取

使用 MediaPipe Pose Landmarker VIDEO mode，输出 33 个 landmark。每个采样帧保存 `x,y,z,visibility,presence`；`x,y` 为归一化图像坐标，`timestamp_ms` 来自原视频时间轴。骨骼预览只用于检查模型质量，不作为算法输入。

Pose Landmarker 无法初始化图形服务时，兼容路径用 OpenCV DNN 在 CPU 上执行 [MediaPipe 人体检测](https://github.com/opencv/opencv_zoo/tree/main/models/person_detection_mediapipe) 和 [MediaPipe 33 点姿态模型](https://github.com/opencv/opencv_zoo/tree/main/models/pose_estimation_mediapipe)。兼容路径逐帧检测，继续使用相同的时间戳、置信度门槛和 PoseFrame 格式。安装时校验两个 ONNX 权重，缓存记录引擎名称及权重摘要。

有效关键点条件默认：`visibility >= 0.5 AND presence >= 0.5`。阈值配置化。短缺口（最多 2 个采样帧）可线性插值，并标记 `interpolated=true`；更长缺口保留为空。对有效坐标使用 Savitzky–Golay 或指数平滑，窗口不得跨越长缺口。

### 2.3 空间归一化与镜像

对每帧：

1. 若用户选择镜像，将练习视频 landmark 的 `x` 变为 `1-x`，并交换左右 landmark 语义。
2. 先用方形像素代理宽高还原平面坐标 `(W*x, H*y)`，角度、长度和方向均在同一像素尺度计算。再取左右髋中点作原点，髋无效则该帧缺测。
3. 尺度取肩中点至髋中点距离的 2 倍；无效或小于 epsilon 时回退为肩宽与髋宽均值，否则该帧无效。
4. `(x,y)` 减原点后除以尺度。P0 不做相机旋转/透视纠正。

### 2.4 时间对齐

P0 只使用用户指定偏移，不使用 DTW。定义：

```text
offset_ms = practice action start - reference action start
practice_time_ms = reference_time_ms + offset_ms
```

正值表示练习动作更晚开始。只比较两段视频的重叠区间，使用参考视频的 15 fps 时间栅格；练习关键点按时间线性插值到对应 `practice_time_ms`。报告片段同时保存参考与练习时间，不丢失原始节奏差。

参考轴可比区间为 `[max(0,-offset_ms), min(ref_duration_ms,practice_duration_ms-offset_ms))`。默认少于 1000 ms 返回 `INSUFFICIENT_OVERLAP`。例如老师长 8 秒、练习长 10 秒，偏移 +500 ms 时老师第 3 秒对应练习第 3.5 秒。只在同一连续有效段内做时间插值，片段和展示上下文均裁到可比区间。

Demo 2 可传 `analysis_range: {start_ms, end_ms}`，使用老师视频原始时间轴的半开区间。选区必须在重叠内且至少 1000 ms，否则返回 `INVALID_ANALYSIS_RANGE`。省略或为 null 时分析完整重叠。覆盖率、差异片段和汇总分按实际选区计算。播放器的可拖动范围仍是完整重叠。重选范围和对齐点复用姿态缓存。

播放头定位共用可取消的双路跳转。标记和详情按钮使用片段中各自的时间戳，等两路达到目标位置后选中该片段。视频源切换和后续拖动会取消尚未完成的旧跳转。

Demo 3 在上传校验时，从两段视频的第一条音轨提取本地 8 kHz 单声道 PCM。FFmpeg 以各视频首帧时刻为零点，填补音轨晚开始造成的空白，并将音频截到视频时长。对一阶差分信号使用 FFT 计算归一化互相关，要求至少 3 秒重叠、每路至少 2 秒幅度超过 0.003 的样点，且最佳峰值至少为 0.28、比 40 ms 邻域外的峰值至少高 0.08。结果为练习相对示范的整数毫秒偏移。录音差异、重复乐句、变速、缺失音轨或低置信度都可能导致无建议。音轨处理限 120 秒，每路 FFmpeg 超时 15 秒。

任务状态添加可空的 `music_offset_ms`，旧任务读取为 null。仅有建议时，现有 asset 接口允许访问当前任务的 `reference.audio.wav` 与 `practice.audio.wav`，支持 Range。试听文件保存在本地任务目录，随任务清理。确认与微调用现有 `offset_ms`，音轨不进入姿态、报告或远程反馈。

### 2.5 差异指标

身体区域：`left_arm, right_arm, torso, left_leg, right_leg`。默认指标：

1. **关键点距离**：对区域内双方均有效的点计算加权欧氏距离：  
   `D_pose = sum(w_i * ||p_ref_i - p_practice_i||2) / sum(w_i)`，其中 `w_i` 为双方置信度最小值。
2. **关节角差**：肩、肘、髋、膝、踝等三点夹角，`D_angle = |a_ref-a_practice|/180`。
3. **轨迹与方向**。取相隔 6 个采样间隔的端点，手臂用腕，腿用踝，躯干用肩中点。计算各点相对髋中心的位移向量 u、v，以躯干尺度为单位。幅度项为 min(1, ‖u−v‖)。双方位移长度均达到 0.05 时，与方向项 (1−cos(u,v))/2 等权平均，否则仅用幅度项。长缺口切断窗口。这项指标描述肢体相对身体的运动，整体走位留待后续评估。

每个区域每帧：

`D_region = 0.45*D_pose + 0.35*D_angle + 0.20*D_trajectory`

缺失指标重新归一化剩余权重；可用证据不足两个类别时该区域帧标记为 `insufficient_data`。差异截断到 `[0,1]`，相似度为 `round(100*(1-D),1)`。整体分数按有效帧和区域均值聚合，并携带覆盖率；它是产品内部指标，不是舞蹈能力分数。权重和阈值集中在版本化配置中。

### 2.6 问题片段

对 `D_region` 做 0.5 秒移动平均。默认候选条件：差异 ≥ 0.35、持续 ≥ 0.5 秒、窗口有效覆盖率 ≥ 0.7。间隔 ≤ 0.3 秒的同区域候选合并；片段前后各增加 0.2 秒展示上下文但不改变证据区间。严重度：`medium [0.35,0.55)`，`high >=0.55`。按峰值差异排序，最多返回 5 个问题。

区域覆盖率用可比区间内有效区域帧数除以该区间总采样帧数。覆盖率低于 0.7 的区域保留覆盖率，区域分数返回 null 并跳过分段。全部区域不足时返回 INSUFFICIENT_POSE_DATA。覆盖充分但未发现问题时，正常返回空片段和空清单。局部缺测切断候选段，同区域候选只跨有效帧合并。confidence 取证据区间内参与测量的双方关键点最低置信度的帧均值，表示可见质量。阈值须用授权样例校准。

## 3. 版本化数据契约

结果文件使用 schema_version、algorithm_version 和 UTC generated_at 标识口径。PoseFrame 使用独立的格式版本，模型和提取参数记录在同任务 manifest。API 错误使用 §3.3 的独立结构。视频时间统一为整数毫秒，分数取 0–100，差异取 0–1。后端 Pydantic 模型提供 OpenAPI，前端在 `frontend/src/api.ts` 维护实际需要的类型子集。

### 3.1 PoseFrame

下例节选一个点展示字段。落盘时固定写满 ID 0–32，无人帧也保留时间和 33 个槽位，缺测坐标为 null、valid 为 false。timestamp_ms 是代理采样时刻，source_pts_ms 是相对源视频首帧的呈现时刻。

```json
{
  "schema_version": "1.0",
  "video_id": "reference",
  "timestamp_ms": 1200,
  "source_pts_ms": 1198,
  "frame_index": 18,
  "landmarks": [{
    "id": 0, "name": "nose", "x": 0.51, "y": 0.18, "z": -0.12,
    "visibility": 0.98, "presence": 0.99, "valid": true, "interpolated": false
  }]
}
```

### 3.2 AnalysisResult

```json
{
  "schema_version": "1.0",
  "algorithm_version": "demo-0.3.0",
  "generated_at": "2026-11-27T09:30:00Z",
  "run_id": 2,
  "job_id": "01J...",
  "status": "completed",
  "parameters": {"offset_ms": 500, "mirror_practice": false, "sample_fps": 15, "allow_remote_feedback": false},
  "quality": {"reference_coverage": 0.91, "practice_coverage": 0.88, "warnings": []},
  "summary": {"overall_similarity": 78.4, "comparable_duration_ms": 18400},
  "regions": [{"region": "right_arm", "similarity": 65.2, "coverage": 0.86}],
  "timeline": [{"reference_ms": 3200, "practice_ms": 3700, "region": "right_arm", "similarity": 39.0}],
  "segments": [{
    "id": "seg_001", "region": "right_arm", "severity": "high",
    "reference_start_ms": 3200, "reference_end_ms": 4100,
    "practice_start_ms": 3700, "practice_end_ms": 4600,
    "peak_difference": 0.61, "confidence": 0.84,
    "evidence": [{"metric": "right_elbow_angle", "reference": 121.0, "practice": 88.0, "unit": "degree"}]
  }],
  "feedback": {"source": "rules", "items": [{
    "segment_id": "seg_001", "observation": "该片段右肘测得的夹角比示范小 33°。",
    "possible_causes": [], "practice_steps": ["分别暂停在右臂动作末端，对照肘部形状。", "单练这一段两次，再复拍一次。"],
    "verification": "对齐同一动作后，复查右肘夹角差。", "confidence": 0.84, "source": "rules"
  }]}
}
```

`feedback.items[]` 必含：`segment_id, observation, possible_causes[], practice_steps[], verification, confidence, source`。`source` 仅允许 `rules | llm`。

结果示例节选一个区域与一个时间点。timeline 按参考时间和区域输出整个可比区间，每行 similarity 为 0–100 或 null，前端用 null 绘制灰色。每个问题对应且仅对应一个反馈条目。时序、证据区间与建议共用同一 run_id。

### 3.3 错误契约

```json
{"error":{"code":"VIDEO_UNSUPPORTED","message":"无法读取该视频","detail":"请转换为 MP4 后重试","retryable":false}}
```

稳定错误码至少包括：`FILE_TOO_LARGE, VIDEO_UNSUPPORTED, VIDEO_TOO_SHORT, POSE_NOT_FOUND, INSUFFICIENT_OVERLAP, INSUFFICIENT_POSE_DATA, JOB_NOT_FOUND, PROCESSING_FAILED, LLM_UNAVAILABLE`。LLM 不可用不应令整个分析任务失败。

## 4. HTTP API

| 方法与路径 | 用途 | 主要返回 |
|---|---|---|
| `POST /api/v1/jobs` | multipart 上传两段视频 | `202 {job_id,status}` |
| `GET /api/v1/jobs/{id}` | 查询任务状态与进度 | job_id、run_id（首次分析前为 null）、状态、阶段、进度、错误，ready 起含双视频时长和代理 URL |
| `POST /api/v1/jobs/{id}/analyze` | JSON 含 offset_ms、mirror_practice、可选 analysis_range 及 allow_remote_feedback（默认 false） | `202 {job_id,run_id,status}` |
| `GET /api/v1/jobs/{id}/result` | 获取 AnalysisResult | `200/409/404` |
| `GET /api/v1/jobs/{id}/assets/{name}` | 读取允许列表中的视频/预览产物 | 流式响应，支持 Range |
| `DELETE /api/v1/jobs/{id}` | 删除任务全部数据 | `204` |
| `GET /api/v1/health` | 依赖与版本健康检查 | ffmpeg、pose model、LLM 配置状态 |

同一任务同一时刻只允许一个分析；重复调用返回 `409 JOB_BUSY`。上传与错误日志只记录 job ID、阶段、耗时和错误码，不记录关键点内容、原文件名或 key。

## 5. 反馈生成与无 Key 降级

规则引擎是 P0 的可靠基线：根据 `region + dominant metric + severity` 选择中文模板，用实测证据填充观察事实，并提供保守的可能原因、2–3 个训练步骤和复拍验证方法。

先生成本地规则报告。仅当本轮 allow_remote_feedback 为 true、服务端已配置 LLM_API_KEY 且存在问题片段时调用配置的提供方，限时 10 秒。提交前显示接收方和字段清单。请求体仅含片段编号、区间、部位、严重度及聚合指标值与单位。图片、逐帧坐标、任务标识、文件名及路径留在本机。失败后使用已生成的规则报告。模型必须返回指定 JSON Schema。服务端验证后还要：

- 以算法结果覆盖/核对 segment ID、时间、部位、数值和严重度；
- 禁止诊断性、绝对性或虚构内容；
- 超时、限流、鉴权失败、schema 不合格时记录非敏感告警并切换到规则引擎；
- 结果注明 `source`，不伪装调用成功。

## 6. 隐私与安全

- `data/`、`.env`、模型缓存和生成媒体加入 `.gitignore`；只提交 `.env.example`。
- API key 仅在服务端环境变量中；前端 bundle 和 API 响应不得出现。
- CORS 默认只允许本地前端来源；上传 MIME 仅作提示，最终以 ffprobe 解码为准。
- 防止路径穿越、任意 asset 读取和文件名注入；限制请求体、时长与并发。
- 删除先将任务状态置 `deleted`，停止后续写入，再删除任务目录；失败时返回可重试错误。
- 默认清理超过 24 小时任务；清理逻辑不得越过 `data/jobs/`。

## 7. 测试策略

### 单元测试

- 角度、距离、余弦方向、归一化、镜像左右交换、偏移映射、缺失值与分数边界。
- 合成 skeleton：完全相同应接近 100；已知肘角变化应定位正确侧；全缺失不得产生动作问题。
- 片段阈值、最短持续、合并、覆盖率和排序。
- 规则反馈不得修改证据；LLM schema 失败回退。

### 集成测试

- ffprobe/转码/姿态提取形成合法 PoseFrame；坏视频与无人视频返回稳定错误。
- API 从上传到结果、重跑、Range asset、删除全流程。
- 数据目录隔离、非法 job ID/asset 名被拒绝。

### E2E 与人工算法验收

至少准备三类获授权 fixture（大文件不提交 Git，可附获取说明）：同动作相近表现、明显局部差异、遮挡/出框低质量。验证上传、校准、处理进度、同步跳转、问题卡片、无 Key 降级和删除。人工记录每个预期问题是否命中、误报和不可判断项；Demo 基线目标是明显差异样例的预先标注问题至少命中 2/3，低质量样例不产生确定性结论。此目标用于 Demo 验证，不宣称通用准确率。

## 8. 可观测性与性能

每阶段记录耗时、处理帧数、有效覆盖率、问题数量、算法版本和错误码。不得记录原始关键点或视频画面。为每个任务生成 manifest，支持复现实验参数。

模型文件安装时下载并校验摘要，分析时从本机读取。每段视频单独创建 VIDEO 模式识别器并按时序处理，结束时释放跟踪状态。全局同时执行一项分析，容量满时返回 429 WORKER_BUSY，客户端保留当前校准参数供重试。前端每秒轮询，进入终态后停止。

## 9. 已知限制与后续演进

2D 比较无法可靠处理不同机位、转身遮挡和景深动作；MediaPipe world landmarks 也不等同专业 3D 动捕。若 P0 验证通过，下一步应先校准阈值和拍摄引导，再评估 DTW、节拍、视觉 LLM 或持久化数据库，而不是默认全部加入。
