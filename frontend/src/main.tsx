import { useEffect, useRef, useState } from "react";
import { createRoot } from "react-dom/client";
import { api, ApiError, JOBS } from "./api";
import type { Health, Job, Parameters, Result } from "./api";
import { Player } from "./player";
import { equalRange, MIN_RANGE, overlap } from "./timeline";
import "./style.css";

const JOB_KEY = "dance-review-job";
const initial: Parameters = { offset_ms: 0, mirror_practice: false, allow_remote_feedback: false };
const stages: Record<string, string> = {
  upload: "接收视频", preprocess: "检查并转换视频", pose_reference: "提取示范骨骼",
  pose_practice: "提取练习骨骼", compare: "对比动作并生成建议",
};

function UploadCard({ label, file, onFile }: { label: string; file: File | null; onFile: (file: File) => void }) {
  return <label className="upload-card" onDragOver={event => event.preventDefault()} onDrop={event => {
    event.preventDefault();
    if (event.dataTransfer.files[0]) onFile(event.dataTransfer.files[0]);
  }}>
    <span className="upload-label">{label}</span>
    <input type="file" accept=".mp4,.mov,.webm,video/mp4,video/quicktime,video/webm" onChange={event => {
      const selected = event.target.files?.[0];
      if (selected) onFile(selected);
    }} />
    <span className="upload-icon" aria-hidden="true">{file ? "✓" : "＋"}</span>
    <strong>{file?.name || "选择或拖入视频"}</strong>
    <small>{file ? `${(file.size / 1e6).toFixed(1)} MB` : "MP4 / MOV / WebM"}</small>
  </label>;
}

function App() {
  const [id, setId] = useState(() => sessionStorage.getItem(JOB_KEY));
  const [job, setJob] = useState<Job | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [files, setFiles] = useState<[File | null, File | null]>([null, null]);
  const [parameters, setParameters] = useState(initial);
  const [result, setResult] = useState<Result | null>(null);
  const [calibrating, setCalibrating] = useState(true);
  const [hasAlignment, setHasAlignment] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const minRun = useRef(0);

  useEffect(() => { api<Health>("/api/v1/health").then(setHealth).catch(() => setError("无法连接本地分析服务。")); }, []);
  useEffect(() => {
    if (!id) return;
    let stopped = false;
    let timer = 0;
    let initialise = true;
    async function poll() {
      try {
        const current = await api<Job>(`${JOBS}/${id}`);
        if (stopped || current.job_id !== id) return;
        if ((current.run_id ?? 0) < minRun.current) {
          timer = window.setTimeout(poll, 500);
          return;
        }
        setJob(current);
        if (initialise && current.parameters) {
          setParameters({ ...current.parameters, allow_remote_feedback: false });
          setCalibrating(false);
          setHasAlignment(true);
        }
        initialise = false;
        if (current.status === "completed") {
          const report = await api<Result>(`${JOBS}/${id}/result`);
          if (!stopped && report.job_id === id && report.run_id === current.run_id && report.run_id >= minRun.current) setResult(report);
        }
        if (current.status === "processing" || current.status === "validating") timer = window.setTimeout(poll, 1000);
      } catch (cause) {
        if (stopped) return;
        if (cause instanceof ApiError && cause.status === 404) {
          sessionStorage.removeItem(JOB_KEY); setId(null); setJob(null); setResult(null);
          setParameters(initial); setCalibrating(true); setHasAlignment(false);
          setError("这个任务已删除或过期，可以重新上传。");
        } else {
          timer = window.setTimeout(poll, 1600);
        }
      }
    }
    void poll();
    return () => { stopped = true; window.clearTimeout(timer); };
  }, [id, refresh]);

  async function upload() {
    if (!files[0] || !files[1]) return;
    setBusy(true); setError("");
    try {
      const form = new FormData();
      form.append("reference", files[0]); form.append("practice", files[1]);
      const next = await api<Job>(JOBS, { method: "POST", body: form });
      sessionStorage.setItem(JOB_KEY, next.job_id);
      setParameters(initial); setCalibrating(true); setHasAlignment(false);
      minRun.current = 0; setJob(next); setId(next.job_id);
    } catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }
  async function analyze() {
    if (!id) return;
    setBusy(true); setError("");
    try {
      const next = await api<Job>(`${JOBS}/${id}/analyze`, {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(parameters),
      });
      minRun.current = next.run_id ?? 0;
      setJob(next); setResult(null);
      setParameters({ ...parameters, allow_remote_feedback: false });
      setRefresh(count => count + 1);
    } catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }
  async function remove() {
    if (!id || !confirm("删除这次上传、骨骼预览和所有复盘报告？")) return;
    setBusy(true); setError("");
    try {
      await api(`${JOBS}/${id}`, { method: "DELETE" });
      sessionStorage.removeItem(JOB_KEY);
      setId(null); setJob(null); setResult(null); setFiles([null, null]); setParameters(initial);
      setCalibrating(true); setHasAlignment(false);
    } catch (cause) { setError((cause as Error).message); }
    finally { setBusy(false); }
  }
  const running = job?.status === "processing" || job?.status === "validating";
  const changed = Boolean(result && (parameters.offset_ms !== result.parameters.offset_ms ||
    parameters.mirror_practice !== result.parameters.mirror_practice ||
    !equalRange(parameters.analysis_range, result.parameters.analysis_range)));
  const bounds = job?.videos && overlap(job.videos.reference.duration_ms, job.videos.practice.duration_ms, parameters.offset_ms);
  const canAnalyze = !calibrating && bounds && bounds.end_ms - bounds.start_ms >= MIN_RANGE;
  return <>
    <header className="top"><div className="brand"><span className="brand-mark" aria-hidden="true">◒</span> Dance Review</div>
      <span className="local"><i /> 本地工作台</span></header>
    <main>
      <div className="hero"><div className="hero-copy"><h1>舞蹈复盘<span>.</span></h1>
        <p>并排看老师示范和自己的练习，找到值得重练的动作。</p></div>
        {id && <button className="text-button" onClick={remove} disabled={busy}>删除本次数据</button>}
      </div>
      {error && <p role="alert" className="notice error">{error}</p>}
      {!id && <section className="panel">
        <div className="section-title"><h2>上传视频</h2><span>两个角度接近的全身视频</span></div>
        <div className="uploads">
          <UploadCard label="老师示范" file={files[0]} onFile={file => setFiles([file, files[1]])} />
          <UploadCard label="我的练习" file={files[1]} onFile={file => setFiles([files[0], file])} />
        </div>
        <div className="actions"><span>每段 5–120 秒，最高 200 MB。视频保存在本机。</span>
          <button className="primary" onClick={upload} disabled={busy || !files[0] || !files[1]}>{busy ? "正在上传…" : "载入视频 →"}</button>
        </div>
      </section>}
      {id && !job && <p role="status">正在恢复上次任务…</p>}
      {job?.videos && <section className="panel">
        <div className="section-title"><h2>{calibrating ? "对齐两段视频" : "同步回看"}</h2></div>
        <Player key={job.job_id} job={job} offset={parameters.offset_ms} mirror={parameters.mirror_practice}
          result={changed ? null : result} range={parameters.analysis_range} calibrating={calibrating} editable={!running && !busy}
          onStart={() => setCalibrating(true)} onCancel={hasAlignment ? () => setCalibrating(false) : null}
          onApply={offset => {
            setParameters(current => ({ ...current, offset_ms: offset,
              analysis_range: current.offset_ms === offset ? current.analysis_range : null }));
            setCalibrating(false); setHasAlignment(true);
          }}
          onRangeChange={range => setParameters(current => ({ ...current, analysis_range: range }))} />
        <div className="form-row">
          <label className="check"><input type="checkbox" checked={parameters.mirror_practice} disabled={running || busy}
            onChange={event => setParameters({ ...parameters, mirror_practice: event.target.checked })} /> 镜像练习视频</label>
        </div>
        {changed && <p className="notice">对齐或复盘范围已更新。重新分析后会显示这次的差异片段。</p>}
        {health?.llm_configured && <label className="check remote"><input type="checkbox" checked={parameters.allow_remote_feedback}
          disabled={running || busy} onChange={event => setParameters({ ...parameters, allow_remote_feedback: event.target.checked })} />
          本轮允许向 {health.llm_recipient} 发送片段编号、区间、部位、严重度及汇总测量，用于选择练习建议</label>}
        <div className="actions"><span>{health && !health.pose_model ? "需要先配置本地姿态模型。" : ""}</span>
          <button className="primary" disabled={busy || running || health?.pose_model === false || !canAnalyze}
            onClick={analyze}>{result ? "重新分析" : "开始分析"} →</button></div>
      </section>}
      {running && <section className="panel progress" role="status">
        <strong>{stages[job.stage] ?? "正在处理"}</strong><progress max="100" value={job.progress} />
        <span>{job.progress}%</span></section>}
      {job?.error && <p role="alert" className="notice error">{job.error.message} {job.error.detail}</p>}
      <footer>单人 · 全身入镜 · 相近机位 <span>Dance Review Demo 3</span></footer>
    </main>
  </>;
}

createRoot(document.getElementById("root")!).render(<App />);
