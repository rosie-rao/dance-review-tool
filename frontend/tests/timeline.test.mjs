import { after, test } from "node:test";
import assert from "node:assert/strict";
import { overlap, pairedTime, seekMedia, segmentLanes } from "../src/timeline.ts";

globalThis.window = globalThis;
after(() => { delete globalThis.window; });

class TestVideo extends EventTarget {
  readyState = 0;
  duration = NaN;
  seeking = false;
  error = null;
  time = 0;
  writes = 0;
  get currentTime() { return this.time; }
  set currentTime(value) { this.time = value; this.writes++; this.seeking = true; }
  loadMetadata() {
    this.readyState = 1;
    this.duration = 5;
    this.dispatchEvent(new Event("loadedmetadata"));
  }
  finishSeek() { this.seeking = false; this.dispatchEvent(new Event("seeked")); }
}

test("positive and negative offsets map the full shared timeline without leaving either clip", () => {
  assert.deepEqual(overlap(8000, 6200, 500), { start_ms: 0, end_ms: 5700 });
  assert.deepEqual(pairedTime(7200, 500, overlap(8000, 6200, 500)), [5699, 6199]);
  assert.deepEqual(pairedTime(0, -550, overlap(8000, 6200, -550)), [550, 0]);
});

test("overlapping segment markers remain individually clickable in separate lanes", () => {
  const segments = [{id: "a", reference_start_ms: 1500, reference_end_ms: 2100},
    {id: "b", reference_start_ms: 1900, reference_end_ms: 2300},
    {id: "c", reference_start_ms: 3400, reference_end_ms: 4100}];
  assert.deepEqual(segmentLanes(segments, overlap(8000, 8000, 0)).map(item => item.lane), [0, 1, 0]);
});

test("a segment finishes only after both videos finish seeking, even if metadata arrives late", async () => {
  const reference = new TestVideo(), practice = new TestVideo();
  reference.loadMetadata();
  const signal = new AbortController().signal;
  let selected = false;
  const both = Promise.all([seekMedia(reference, 2000, signal), seekMedia(practice, 2500, signal)])
    .then(() => { selected = true; });
  assert.equal(reference.currentTime, 2);
  assert.equal(practice.writes, 0);
  reference.finishSeek();
  practice.loadMetadata();
  await Promise.resolve();
  assert.equal(selected, false);
  assert.equal(practice.currentTime, 2.5);
  practice.finishSeek();
  await both;
  assert.equal(selected, true);
});

test("superseded seeks cannot apply an old position after metadata arrives", async () => {
  const video = new TestVideo(), old = new AbortController(), next = new AbortController();
  const first = seekMedia(video, 1000, old.signal);
  const aborted = assert.rejects(first, { name: "AbortError" });
  old.abort();
  const latest = seekMedia(video, 4100, next.signal);
  video.loadMetadata();
  assert.equal(video.writes, 1);
  assert.equal(video.currentTime, 4.1);
  video.finishSeek();
  await Promise.all([aborted, latest]);
});
