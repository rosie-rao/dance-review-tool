import { useCallback, useEffect, useRef, useState } from "react";
import { regionLabel } from "./api";
import type { AnalysisRange, Job, Result, Segment, Video } from "./api";
import { MusicPreview } from "./music-preview";
import { ReviewPanel } from "./review-panel";
import { clamp, equalRange, MIN_RANGE, overlap, pairedTime, seconds, seekMedia, segmentLanes } from "./timeline";

type Position = readonly [number, number];
type VideoRef = React.RefObject<HTMLVideoElement | null>;

function Clip({ video, player, skeleton, mirror = false, label, time, scrub }: {
  video: Video; player: VideoRef; skeleton: boolean; mirror?: boolean; label: string;
  time: number; scrub?: (ms: number) => void;
}) {
  return <div className="clip-track" style={{ width: `calc(var(--clip-height) * ${video.width / video.height})` }}>
    <div className="clip">
      <div className="clip-title"><strong>{label}</strong><span>{seconds(time)} 秒</span></div>
      <video ref={player} muted playsInline preload="metadata" className={mirror ? "mirrored" : ""}
        src={skeleton ? video.url.replace(/\.mp4$/, ".skeleton.mp4") : video.url} aria-label={label} />
    </div>
    {scrub && <input className="clip-scrub" type="range" aria-label={`${label}校准进度`}
      aria-valuetext={`${seconds(time)} 秒`} min={0} max={video.duration_ms - 1} step={1}
      value={time} onChange={event => scrub(Number(event.target.value))} />}
  </div>;
}

function RangeEditor({ bounds, range, editable, onChange }: {
  bounds: AnalysisRange; range: AnalysisRange; editable: boolean; onChange: (range: AnalysisRange | null) => void;
}) {
  const percent = (t: number) => 100 * (t - bounds.start_ms) / (bounds.end_ms - bounds.start_ms);
  const narrowed = range.start_ms !== bounds.start_ms || range.end_ms !== bounds.end_ms;
  return <div className="range-editor">
    <div className="range-label">
      <span>复盘范围 <strong>{seconds(range.start_ms)}–{seconds(range.end_ms)} 秒</strong></span>
      {narrowed && <button type="button" className="reset-range" disabled={!editable} onClick={() => onChange(null)}>恢复全段</button>}
    </div>
    <div className="range-controls">
      <div className="range-bed" aria-hidden="true">
        <div style={{ left: `${percent(range.start_ms)}%`, right: `${100 - percent(range.end_ms)}%` }} />
      </div>
      <input type="range" className="range-start" aria-label="复盘范围起点" aria-valuetext={`${seconds(range.start_ms)} 秒`}
        min={bounds.start_ms} max={bounds.end_ms} step={1} value={range.start_ms} disabled={!editable}
        onChange={event => onChange({ ...range, start_ms: Math.min(Number(event.target.value), range.end_ms - MIN_RANGE) })} />
      <input type="range" className="range-end" aria-label="复盘范围终点" aria-valuetext={`${seconds(range.end_ms)} 秒`}
        min={bounds.start_ms} max={bounds.end_ms} step={1} value={range.end_ms} disabled={!editable}
        onChange={event => onChange({ ...range, end_ms: Math.max(Number(event.target.value), range.start_ms + MIN_RANGE) })} />
    </div>
  </div>;
}

function MarkerTrack({ result, bounds, active, onSelect }: {
  result: Result; bounds: AnalysisRange; active: Segment | null; onSelect: (segment: Segment) => void;
}) {
  const groups = new Map<number, boolean>();
  for (const sample of result.timeline) {
    groups.set(sample.reference_ms, Boolean(groups.get(sample.reference_ms) || sample.similarity !== null));
  }
  const times = [...groups.keys()].sort((a, b) => a - b);
  const last = result.parameters.analysis_range?.end_ms ?? bounds.end_ms;
  const gaps: { start: number; end: number }[] = [];
  for (const [index, t] of times.entries()) {
    if (groups.get(t)) continue;
    const next = times[index + 1] ?? last;
    if (gaps.at(-1)?.end === t) gaps[gaps.length - 1].end = next;
    else gaps.push({ start: t, end: next });
  }
  const percent = (t: number) => 100 * (t - bounds.start_ms) / (bounds.end_ms - bounds.start_ms);
  const markers = segmentLanes(result.segments, bounds);
  const lanes = Math.max(1, ...markers.map(marker => marker.lane + 1));
  return <>
    <div className="marks" aria-label="动作差异时间轴" style={{ height: lanes * 27 }}>
      {gaps.map(gap => <span className="gap" key={gap.start} style={{
        left: `${percent(gap.start)}%`, width: `${percent(gap.end) - percent(gap.start)}%`,
      }} />)}
      {markers.map(({ segment, lane }) => <button type="button" key={segment.id}
        aria-label={`跳到 ${regionLabel[segment.region]}差异 · ${seconds(segment.reference_start_ms)} 秒`}
        aria-pressed={active?.id === segment.id} title={`${regionLabel[segment.region]} · ${seconds(segment.reference_start_ms)} 秒`}
        style={{ left: `${percent(segment.reference_start_ms)}%`, top: lane * 27 + 2,
          width: `${percent(segment.reference_end_ms) - percent(segment.reference_start_ms)}%` }}
        onClick={() => onSelect(segment)} />)}
    </div>
    <p className="help">{markers.length ? "红色标出动作差异，灰色表示证据不足。" : "本次分析未生成可标记的差异片段"}</p>
  </>;
}

export function Player({ job, offset, mirror, result, calibrating, range, editable, onStart, onApply, onCancel, onRangeChange }: {
  job: Job; offset: number; mirror: boolean; result: Result | null; calibrating: boolean;
  range?: AnalysisRange | null; editable: boolean; onStart: () => void;
  onApply: (offset: number) => void; onCancel: (() => void) | null; onRangeChange: (range: AnalysisRange | null) => void;
}) {
  const reference = useRef<HTMLVideoElement>(null);
  const practice = useRef<HTMLVideoElement>(null);
  const pending = useRef<AbortController | null>(null);
  const playRequest = useRef(0);
  const sourceMode = useRef(false);
  const [skeleton, setSkeleton] = useState(false);
  const [playing, setPlaying] = useState(false);
  const [seeking, setSeeking] = useState(false);
  const [active, setActive] = useState<Segment | null>(null);
  const [playError, setPlayError] = useState("");
  const { reference: teacher, practice: student } = job.videos!;
  const preview = active ?? result?.segments.reduce<Segment | null>((first, segment) =>
    !first || segment.reference_start_ms < first.reference_start_ms ? segment : first, null) ?? null;
  const bounds = overlap(teacher.duration_ms, student.duration_ms, offset);
  const available = bounds.end_ms - bounds.start_ms >= MIN_RANGE;
  const window = range ?? bounds;
  const initial: Position = available ? pairedTime(bounds.start_ms, offset, bounds) : [0, 0];
  const position = useRef<Position>(initial);
  const [time, setTime] = useState<Position>(initial);
  const urlMode = job.previews_ready && skeleton;

  const seekPair = useCallback(async (target: Position) => {
    const a = reference.current, b = practice.current;
    if (!a || !b) return false;
    playRequest.current++;
    pending.current?.abort();
    const controller = new AbortController();
    pending.current = controller;
    a.pause();
    b.pause();
    setPlaying(false);
    setPlayError("");
    setSeeking(true);
    position.current = target;
    setTime(target);
    try {
      await Promise.all([seekMedia(a, target[0], controller.signal), seekMedia(b, target[1], controller.signal)]);
      return !controller.signal.aborted && pending.current === controller;
    } catch (error) {
      if (!controller.signal.aborted) setPlayError((error as Error).message);
      return false;
    } finally {
      if (pending.current === controller) {
        pending.current = null;
        if (!controller.signal.aborted) setSeeking(false);
        controller.abort();
      }
    }
  }, []);

  useEffect(() => {
    if (sourceMode.current !== urlMode) {
      sourceMode.current = urlMode;
      reference.current?.load();
      practice.current?.load();
    }
    const next = calibrating || !available ? position.current : pairedTime(position.current[0], offset, bounds);
    void seekPair(next);
    return () => pending.current?.abort();
  }, [job.job_id, calibrating, offset, bounds.start_ms, bounds.end_ms, available, urlMode, seekPair]);

  useEffect(() => { setActive(null); }, [result?.run_id, calibrating]);
  useEffect(() => {
    if (!playing) return;
    const timer = globalThis.setInterval(() => {
      const a = reference.current, b = practice.current;
      if (!a || !b) return;
      const current: Position = [Math.round(a.currentTime * 1000), Math.round(b.currentTime * 1000)];
      position.current = current;
      setTime(current);
      setActive(selected => selected && current[0] >= selected.reference_start_ms && current[0] < selected.reference_end_ms
        ? selected : null);
      if (current[0] >= bounds.end_ms - 35 || a.ended || b.ended) {
        a.pause(); b.pause(); setPlaying(false); return;
      }
      const intended = (current[0] + offset) / 1000;
      if (!b.seeking && Math.abs(b.currentTime - intended) > .15) b.currentTime = intended;
    }, 65);
    return () => globalThis.clearInterval(timer);
  }, [playing, offset, bounds.end_ms]);

  async function togglePlay() {
    const a = reference.current, b = practice.current;
    if (!a || !b || !available) return;
    if (playing) { a.pause(); b.pause(); setPlaying(false); return; }
    if (a.ended || position.current[0] >= bounds.end_ms - 35) {
      if (!await seekPair(pairedTime(bounds.start_ms, offset, bounds))) return;
    }
    const request = ++playRequest.current;
    try {
      setPlayError("");
      await Promise.all([a.play(), b.play()]);
      if (playRequest.current === request) setPlaying(true);
    } catch {
      if (playRequest.current !== request) return;
      a.pause(); b.pause(); setPlaying(false);
      setPlayError("视频暂时无法播放，请等待加载完成后重试。");
    }
  }

  function scrub(track: 0 | 1, ms: number) {
    setActive(null);
    if (calibrating) {
      const next: Position = track === 0 ? [ms, position.current[1]] : [position.current[0], ms];
      void seekPair(next);
    } else {
      void seekPair(pairedTime(ms, offset, bounds));
    }
  }

  async function select(segment: Segment) {
    setActive(null);
    if (await seekPair([segment.reference_start_ms, segment.practice_start_ms])) setActive(segment);
  }

  const selectedOffset = time[1] - time[0];
  const selectedOverlap = overlap(teacher.duration_ms, student.duration_ms, selectedOffset);
  const alignmentValid = selectedOverlap.end_ms - selectedOverlap.start_ms >= MIN_RANGE;
  return <div className="player">
    <div className="clips" style={{ "--combined-ratio": teacher.width / teacher.height + student.width / student.height } as React.CSSProperties}>
      <Clip video={teacher} player={reference} label="老师示范" skeleton={urlMode} time={time[0]}
        scrub={calibrating ? ms => scrub(0, ms) : undefined} />
      <Clip video={student} player={practice} label="我的练习" skeleton={urlMode} time={time[1]} mirror={mirror}
        scrub={calibrating ? ms => scrub(1, ms) : undefined} />
    </div>
    {calibrating ? <>
      <MusicPreview offset={job.music_offset_ms} referenceUrl={teacher.url.replace(/\.mp4$/, ".audio.wav")}
        practiceUrl={student.url.replace(/\.mp4$/, ".audio.wav")}
        onPreview={(a, b) => void seekPair([a, b])} />
      <p className="help">载入建议后可直接确认，也可拖动任一进度条微调。手动对齐时，请分别选择两路的对应位置。</p>
      <div className="play-controls">
        <button type="button" className="primary" onClick={() => onApply(selectedOffset)} disabled={seeking || !alignmentValid}>
          对齐这两帧
        </button>
        {onCancel && <button type="button" className="secondary" onClick={onCancel}>取消校准</button>}
        {!alignmentValid && <small>两段视频需保留至少 1 秒重叠。</small>}
      </div>
    </> : <>
      <div className="play-controls">
        <button type="button" className="secondary" onClick={togglePlay} disabled={!available || seeking}>
          {playing ? "暂停" : "同步播放"}
        </button>
        <button type="button" className="secondary" onClick={onStart} disabled={!editable}>重新对齐</button>
        {job.previews_ready && <label className="check skeleton"><input type="checkbox" checked={skeleton}
          onChange={event => setSkeleton(event.target.checked)} /> 显示骨骼</label>}
      </div>
      {available && <div className="scrub">
        <label className="scrub-label" htmlFor="linked-scrub">同步进度
          <span>{seconds(time[0])} / {seconds(bounds.end_ms)} 秒</span>
        </label>
        <input id="linked-scrub" type="range" aria-valuetext={`${seconds(time[0])} 秒`}
          min={bounds.start_ms} max={bounds.end_ms - 1} step={1}
          value={clamp(time[0], bounds.start_ms, bounds.end_ms - 1)} onChange={event => scrub(0, Number(event.target.value))} />
        {result && <MarkerTrack result={result} bounds={bounds} active={active} onSelect={select} />}
        <RangeEditor bounds={bounds} range={window} editable={editable}
          onChange={next => onRangeChange(equalRange(next, bounds) ? null : next)} />
      </div>}
    </>}
    {playError && <p className="notice error" role="alert">{playError}</p>}
    {!calibrating && result && <ReviewPanel result={result} active={active} preview={preview} onSelect={select} />}
  </div>;
}
