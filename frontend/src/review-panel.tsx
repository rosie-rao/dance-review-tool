import { regionLabel } from "./api";
import type { Result, Segment } from "./api";
import { seconds } from "./timeline";

export function ReviewPanel({ result, active, onSelect }: {
  result: Result; active: Segment | null; onSelect: (segment: Segment) => void;
}) {
  const item = result.feedback.items.find(feedback => feedback.segment_id === active?.id);
  return <section className="review-panel" aria-label="动作复盘">
    <div className="section-title"><h2>动作复盘</h2>
      <span>{result.feedback.source === "llm" ? "远程模型辅助" : "规则生成"}</span>
    </div>
    {result.segments.length > 0 && <div className="finding-list" aria-label="差异片段">
      {[...result.segments].sort((a, b) => a.reference_start_ms - b.reference_start_ms).map(segment =>
        <button type="button" className="finding-tab" key={segment.id} aria-pressed={active?.id === segment.id}
          onClick={() => onSelect(segment)}>
          {seconds(segment.reference_start_ms)} 秒 · {regionLabel[segment.region]}
        </button>)}
    </div>}
    {active ? <article className="finding" aria-labelledby="active-finding-title">
      <h3 id="active-finding-title">{regionLabel[active.region]}动作对照</h3>
      <p className="finding-times">
        示范 {seconds(active.reference_start_ms)}–{seconds(active.reference_end_ms)} 秒 ·
        练习 {seconds(active.practice_start_ms)}–{seconds(active.practice_end_ms)} 秒
      </p>
      <h4>哪里不同</h4>
      <p>{item?.observation ?? "这个片段出现持续的动作差异，可以对照两边画面查看。"}</p>
      <h4>怎么看</h4>
      {active.evidence.length > 0
        ? <ul className="measurements">{active.evidence.map(evidence => <li key={evidence.metric}>
          {evidence.metric === "landmark_distance" ? `关键点偏差中位数 ${evidence.practice}（躯干尺度）`
            : evidence.unit === "degree" ? `画面夹角中位数：示范 ${evidence.reference}° / 练习 ${evidence.practice}°`
            : `轨迹位移中位数：示范 ${evidence.reference} / 练习 ${evidence.practice}（躯干尺度）`}
        </li>)}</ul>
        : <p>该部位可见证据不足，请先对照画面。</p>}
      <small>观测质量 {Math.round(active.confidence * 100)}% · {active.severity === "high" ? "差异较大" : "持续差异"}</small>
      {item && <><h4>怎么练</h4><ol>{item.practice_steps.map(step => <li key={step}>{step}</li>)}</ol>
        <p>{item.verification}</p></>}
    </article> : <p className="empty-result">
      {result.segments.length ? "点选时间轴上的红段，查看该动作的差异和练习建议。" : "在可比较的片段内未发现明显差异。"}
    </p>}
    {result.quality.warnings.map(warning => <p className="notice" key={warning}>{warning}</p>)}
    <details className="score-details">
      <summary>相似度概览</summary>
      <div className="score"><strong>{result.summary.overall_similarity.toFixed(1)}</strong><span>动作相似度 / 100
        <small>可比较区间 {seconds(result.summary.comparable_duration_ms)} 秒</small></span></div>
      <div className="regions">{result.regions.map(item => <div key={item.region}>
        <span>{regionLabel[item.region]}</span><strong>{item.similarity ?? "数据不足"}</strong>
        <small>覆盖 {Math.round(item.coverage * 100)}%</small>
      </div>)}</div>
    </details>
  </section>;
}
