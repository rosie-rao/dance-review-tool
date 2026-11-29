"""Local music alignment independent of pose and result scoring."""

import wave

import numpy as np

from .contracts import ReviewError

SAMPLE_RATE = 8000
MIN_SHARED_SECONDS = 3
MIN_CORRELATION = .28
MIN_PEAK_MARGIN = .08
PEAK_NEIGHBORHOOD_MS = 40
MIN_ACTIVE_SECONDS = 2


def match_offset(reference, practice):
    """Return practice minus reference in ms, or None for weak/ambiguous matches."""
    a, b = (np.diff(signal, prepend=0) for signal in (reference, practice))
    if min(len(a), len(b)) < MIN_SHARED_SECONDS * SAMPLE_RATE:
        return None
    if any(np.count_nonzero(np.abs(signal) > .003) < MIN_ACTIVE_SECONDS * SAMPLE_RATE
           for signal in (a, b)):
        return None

    size = 1 << (len(a) + len(b) - 2).bit_length()
    correlation = np.fft.irfft(np.fft.rfft(b, size) * np.fft.rfft(a, size).conj(), size)
    minimum = MIN_SHARED_SECONDS * SAMPLE_RATE
    lags = np.arange(minimum - len(a), len(b) - minimum + 1)
    a_start = np.maximum(-lags, 0)
    b_start = np.maximum(lags, 0)
    count = np.minimum(len(a) - a_start, len(b) - b_start)
    a_energy, b_energy = (np.r_[0, np.cumsum(signal ** 2)] for signal in (a, b))
    power = (a_energy[a_start + count] - a_energy[a_start]) * (b_energy[b_start + count] - b_energy[b_start])
    score = correlation[lags] / np.sqrt(np.maximum(power, (minimum * .003 ** 2) ** 2))
    best = int(np.argmax(score))
    neighborhood = PEAK_NEIGHBORHOOD_MS * SAMPLE_RATE // 1000
    runner_up = max(score[:max(0, best - neighborhood)].max(initial=0),
                    score[best + neighborhood + 1:].max(initial=0))
    if score[best] < MIN_CORRELATION or score[best] - runner_up < MIN_PEAK_MARGIN:
        return None
    return round(int(lags[best]) * 1000 / SAMPLE_RATE)


def prepare_music(folder, videos, cancel):
    from .media import INPUT_FLAGS, SIDES, ffmpeg, run_media

    signals = []
    for side in SIDES:
        meta = videos[side]
        origin = meta.pop("audio_origin_seconds", None)
        if origin is None or cancel.is_set():
            continue
        path = folder / f"{side}.audio.wav"
        try:
            run_media([
                ffmpeg(), "-nostdin", "-v", "error", "-y", "-threads", "2", *INPUT_FLAGS,
                "-i", str(folder / f"{side}.upload"), "-map", "0:a:0", "-vn", "-sn", "-dn",
                "-map_metadata", "-1", "-map_chapters", "-1", "-filter_threads", "1",
                "-af", f"asetpts=PTS-({origin})/TB,aresample={SAMPLE_RATE}:async=1:first_pts=0",
                "-t", str(meta["duration_ms"] / 1000), "-ac", "1", "-c:a", "pcm_s16le", str(path),
            ], cancel, timeout=15)
            with wave.open(str(path), "rb") as stream:
                signals.append(np.frombuffer(stream.readframes(SAMPLE_RATE * 120), dtype="<i2") / 32768)
        except (ReviewError, OSError, EOFError, wave.Error):
            path.unlink(missing_ok=True)
    return match_offset(*signals) if len(signals) == 2 else None
