"""One material coordinate field for mesh motion and qualitative machine observations."""

from dataclasses import dataclass
from math import ceil, cos, exp, pi

from pipeline.schema.parameters import require


def smooth(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


@dataclass(frozen=True)
class Frame:
    index: int
    progress: float
    neck: float
    neck_ratio: float
    low: float
    high: float
    slip: float
    strain: float
    load: float
    regime: str
    separated: bool
    release: float
    crack: float
    delamination: float
    degrip: float

    @property
    def sample(self):
        return self.high - self.low, self.strain, self.load, self.regime


def first_event(source, crack_frame):
    """E11 can precede G3 without changing the paired main crack or E8."""
    if source.fracture.event_order == "分层先于断裂":
        return crack_frame - max(1, round(0.2 * source.imaging.fps))
    return crack_frame


class Motion:
    """Pre-integrate the two basis fields once. Each evaluation is then O(1)."""

    subdivisions = 512

    def __init__(self, source):
        source.validate()
        self.s = source
        t = source.timeline
        self.fps = source.imaging.fps
        self.start = round(t.load_start_s * self.fps)
        self.post = None if t.final_separation_s is None else round(t.final_separation_s * self.fps)
        self.onset = None
        if self.post is not None:
            self.onset = self.post - source.fracture.progression_frames
        elif t.first_crack_s is not None:
            self.onset = round(t.first_crack_s * self.fps)
        self.crack_onset = self.onset
        self.onset = first_event(source, self.crack_onset)
        self.stop = self.post - 1 if self.post is not None else source.total_frames - 1
        if source.archetype == "A13":
            self.stop = round(0.75 * self.stop)
        require(self.stop > self.start and (self.onset is None or self.start < self.onset), "frame order")
        self.pullout = None
        if source.positive("A11"):
            self.pullout = self.onset - 1 + ceil((self.stop - self.onset + 1) / 1.08)
        self.half = source.geometry.free_length / 2
        self.step = 2 * self.half / self.subdivisions
        self.integrals = [(0.0, 0.0)]
        previous = (0.0, 0.0)
        for i in range(1, self.subdivisions + 1):
            values = self.basis(i * self.step - self.half)
            self.integrals.append(
                tuple(
                    acc + 0.5 * self.step * (x + y)
                    for acc, x, y in zip(self.integrals[-1], previous, values)
                )
            )
            previous = values
        # The load peak follows the first local 0.85 crossing, not uniform area loss.
        self.peak = None
        if source.loading.neck_amplitude:
            for i in range(self.start, self.stop + 1):
                p = self.progress(i)
                if self.neck_ratio(p, self.neck_weight(p)) <= 0.85:
                    self.peak = i
                    break
            require(self.peak is not None, "neck threshold never reached")

    def basis(self, z):
        d = self.s.loading
        if abs(z) >= self.half:
            return 0.0, 0.0
        mask = smooth((self.half - abs(z)) / (0.09 * self.half))
        return (
            mask * d.stretch_factor,
            mask * d.neck_amplitude * exp(-0.5 * ((z - d.neck_center) / d.neck_sigma) ** 2),
        )

    def integral(self, z, p, w):
        t = min(self.subdivisions, max(0.0, (z + self.half) / self.step))
        i = min(int(t), self.subdivisions - 1)
        a, b = self.integrals[i : i + 2]
        return sum(f * (x + (t - i) * (y - x)) for f, x, y in zip((p, w), a, b))

    def progress(self, i):
        p = min(1.0, max(0.0, (i - self.start) / (self.stop - self.start)))
        return p * p if self.s.loading.displacement_profile == "缓起加速" else p

    def neck_weight(self, p):
        return smooth((p - 0.64) / 0.36) if self.s.loading.neck_amplitude else 0.0

    def neck_ratio(self, p, w):
        if not w:
            return 1.0
        center = self.s.loading.neck_center
        reference = max(self.s.geometry.gauge_span, key=lambda z: abs(center - z))

        def stretch(z):
            u, v = self.basis(z)
            return 1 + p * u + w * v

        return min(1.0, stretch(reference) / stretch(center))

    def force(self, i, p):
        s = self.s
        if self.post is not None and i >= self.post:
            delta = i - self.post
            if s.positive("A10") and delta < 6:
                return (0.0, 0.038, 0.003, 0.013, 0.001, 0.004)[delta], "explosive_drop"
            return 0.0, "unloaded"
        if i <= self.start:
            return 0.0, "idle"
        if self.pullout is not None and i >= self.pullout:
            return 0.0, "pulled_out"
        if s.positive("A11") and i >= self.onset:
            f = (i - self.onset) / (self.stop - self.onset)
            return self.progress(self.onset) * (1 - f) * (
                0.72 + 0.16 * ((i - self.onset) % 9) / 9
            ), "stick_slip"
        if s.positive("A09") and i >= self.onset:
            at = self.progress(self.onset)
            return 0.84 * at + 0.32 * (p - at), "bridge"
        if s.archetype == "A07" and i >= self.onset:
            return p - 0.18 + 0.08 * (i - self.onset) / max(1, self.stop - self.onset), "delamination"
        if self.peak is not None:
            peak = self.progress(self.peak)
            if p <= peak:
                return 1 - (1 - p / peak) ** 2, "hardening"
            return 1 - 0.36 * smooth((p - peak) / (1 - peak)), "neck_softening"
        if s.archetype == "A13" and i >= self.stop:
            return 1.0, "hold"
        if s.archetype == "A03":
            return 0.65 * p + 0.35 * p**3, "nonlinear"
        return p, "elastic"

    def overtravel(self, i):
        """Short unloaded jaw travel, shared by all members of each round-rod group."""
        if self.s.post.machine_stop_rule != "延迟续行停止" or self.post is None or i <= self.post:
            return 0.0
        duration = self.fps * self.s.post.motion_damping
        return 0.029 * self.s.geometry.free_length * smooth((i - self.post) / duration)

    def frame(self, i):
        s = self.s
        require(type(i) is int and 0 <= i < s.total_frames, "frame index")
        # Continued crosshead travel after complete pullout has no load path.
        p = self.progress(min(i, self.pullout - 1) if self.pullout is not None else i)
        w = self.neck_weight(p)
        slip = 0.0
        if s.positive("A11") and i >= self.onset:
            slip = 1.08 * s.fixture.embed_length * (i - self.onset + 1) / (self.stop - self.onset + 1)
        stroke = self.integral(self.half, p, w) + slip + self.overtravel(i)
        low = -stroke * {"下定上动": 0.0, "双向对拉": 0.5, "上定下动": 1.0}[s.fixture.motion_mode]
        a, b = s.geometry.gauge_span
        gauge = (self.integral(b, p, w) - self.integral(a, p, w)) / (b - a)
        split = self.post is not None and i >= self.post
        release = degrip = crack = delam = 0.0
        if split:
            elapsed = (i - self.post + 1) / self.fps
            # Partial elastic recovery with a damped rebound. Keep irreversible strain.
            damping = s.post.motion_damping
            release = 0.84 * (1 - exp(-8 * elapsed / damping) * cos(3 * pi * elapsed / damping))
            if elapsed >= damping:
                release = 0.84
            if s.archetype == "A12" and i >= self.post + 5:
                degrip = min(1.0, ((i - self.post - 4) / (0.38 * self.fps)) ** 2)
        if self.onset is not None and i >= self.onset:
            if s.positive("A09"):
                crack = 0.34 + 0.66 * smooth((i - self.onset) / (0.55 * self.fps))
            elif self.post is not None and i >= self.crack_onset:
                crack = (i - self.crack_onset + 1) / (self.post - self.crack_onset + 1)
            if s.archetype == "A07":
                delam = 0.85 + 0.15 * smooth((i - self.onset) / (0.2 * self.fps))
        load, regime = self.force(i, p)
        return Frame(
            i,
            p,
            w,
            self.neck_ratio(p, w),
            low,
            low + stroke,
            slip,
            0.0 if split else gauge,
            load,
            regime,
            split,
            release,
            crack,
            delam,
            degrip,
        )

    def point(self, z, f, side=0):
        """Return deformed axial position and transverse scale. side = -1 or +1 after break."""
        u, v = self.basis(z)
        strain = f.progress * u + f.neck * v
        disp = self.integral(z, f.progress, f.neck)
        if f.separated:
            require(side in (-1, 1), "fragment side")
            # Keep each detached half rigidly attached to its jaw while it recovers.
            extra = self.overtravel(f.index) if side > 0 else 0.0
            anchor = 0 if side < 0 else f.high - f.low - extra
            disp += (anchor - disp) * f.release + extra
            strain *= 1 - f.release
        return z + f.low + disp, (1 + strain) ** -0.5

    def frames(self):
        return (self.frame(i) for i in range(self.s.total_frames))
