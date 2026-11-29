import { useEffect, useRef, useState } from "react";
import { seconds, seekMedia } from "./timeline";

export function MusicPreview({ offset, referenceUrl, practiceUrl, onPreview }: {
  offset: number | null | undefined;
  referenceUrl: string;
  practiceUrl: string;
  onPreview: (referenceMs: number, practiceMs: number) => void;
}) {
  const reference = useRef<HTMLAudioElement>(null);
  const practice = useRef<HTMLAudioElement>(null);
  const request = useRef<AbortController | null>(null);
  const [error, setError] = useState("");
  useEffect(() => () => request.current?.abort(), []);

  if (offset == null) return <p className="help">没有可用的共同音乐对齐建议。请继续手动对齐。</p>;
  const referenceMs = Math.max(0, -offset);
  const practiceMs = referenceMs + offset;

  async function listen(player: HTMLAudioElement | null, ms: number) {
    if (!player) return;
    request.current?.abort();
    reference.current?.pause();
    practice.current?.pause();
    const controller = new AbortController();
    request.current = controller;
    setError("");
    try {
      await seekMedia(player, ms, controller.signal);
      if (!controller.signal.aborted) await player.play();
    } catch {
      if (!controller.signal.aborted) setError("无法试听音轨，可以继续手动对齐。");
    }
  }

  return <div className="music-preview">
    <p className="help">共同音乐建议偏移 {offset >= 0 ? "+" : "−"}{seconds(Math.abs(offset))} 秒（练习相对示范）。</p>
    <button type="button" className="secondary" onClick={() => {
      request.current?.abort();
      reference.current?.pause();
      practice.current?.pause();
      onPreview(referenceMs, practiceMs);
    }}>载入音乐建议</button>
    <div className="music-tracks">
      <div>
        <button type="button" className="secondary" onClick={() => void listen(reference.current, referenceMs)}>从建议位置试听示范</button>
        <audio ref={reference} src={referenceUrl} controls preload="metadata" aria-label="示范音轨"
          onPlay={() => practice.current?.pause()} />
      </div>
      <div>
        <button type="button" className="secondary" onClick={() => void listen(practice.current, practiceMs)}>从建议位置试听练习</button>
        <audio ref={practice} src={practiceUrl} controls preload="metadata" aria-label="练习音轨"
          onPlay={() => reference.current?.pause()} />
      </div>
    </div>
    {error && <p role="status">{error}</p>}
  </div>;
}
