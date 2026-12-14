"""Plan expensive scene evaluations separately from the per-frame motion and curve clock."""

from dataclasses import dataclass

from pipeline.schema.parameters import require


@dataclass(frozen=True)
class Schedule:
    indices: tuple[int, ...]
    dynamic_start: int
    static_start: int | None


def slow_prefix(m):
    """Also allow subpixel loading on short, rigid coupons before the protected interval."""
    return m.s.timeline.duration_s >= 60 or (
        m.s.archetype not in ("A11", "A12", "A14") and m.s.loading.stretch_factor <= 0.03
    )


def schedule(m, pixels_per_unit, *, settled_from=None):
    """A positive settled_from is external, measured evidence, never assumed for Bullet."""
    s = m.s
    n = s.total_frames
    require(0 < pixels_per_unit < 1e6, "projection scale")
    first = min(i for i in (m.onset, m.peak, m.post, m.stop) if i is not None)
    dynamic = max(0, first - 3 * m.fps)
    if settled_from is not None:
        require(type(settled_from) is int and max(m.stop, m.post or 0) < settled_from < n, "static range")
        require(not s.positive("A14") or settled_from > m.post + 4 * m.fps, "anomaly still active")
    last = settled_from if settled_from is not None else n - 1
    indices = [0]
    while indices[-1] < dynamic:
        i = indices[-1]
        j = min(dynamic, i + 10)
        if not slow_prefix(m):
            j = i + 1
        else:
            # At most one projected pixel of jaw travel in a slow span. If even
            # four frames exceed the budget, fall back to every frame.
            start = m.frame(i)
            while j > i + 1:
                end = m.frame(j)
                if max(abs(end.high - start.high), abs(end.low - start.low)) * pixels_per_unit <= 1:
                    break
                j -= 1
            if j - i < 4 and j != dynamic:
                j = i + 1
        indices.append(j)
    indices.extend(range(dynamic + 1, last + 1))
    return Schedule(tuple(indices), dynamic, settled_from)


def observation_frames(m, pair_frames=()):
    anchor = m.post if m.post is not None else m.onset
    end = m.s.total_frames - 1
    cuts = {end // 3, end}
    if anchor is not None:
        cuts.update((anchor - 1, anchor))
    if m.s.archetype == "A07":
        cuts.update((m.onset - 1, m.onset, m.crack_onset))
    if m.peak is not None:
        cuts.add(m.peak)
    cuts.update(pair_frames)
    require(all(type(i) is int and 0 <= i <= end for i in cuts), "cut frame")
    return sorted(cuts)
