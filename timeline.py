"""All times are integer milliseconds from the start of the microphone stream."""

from dataclasses import dataclass, field
from math import atan2, hypot, tau
import re
from statistics import median
from typing import Any


@dataclass(frozen=True)
class Word:
    start: int
    end: int
    text: str


KINDS = {"circle": "画圈", "ink": "自由笔迹", "click": "左键单击", "drag": "左键拖动", "loop": "悬空画圈",
         "window": "整个窗口",
         "arrow": "箭头指向", "circle_arrow": "圈画＋箭头"}


@dataclass
class Action:
    kind: str
    points: list[tuple[int, int, int]]  # desktop t, x, y, including both endpoints
    alt: bool = False
    arrow_at: int | None = None  # index of the right press within the original stroke
    outline_count: int | None = None
    context: "Action | None" = field(default=None, repr=False, compare=False)
    tail: tuple[int, int] | None = None  # generated leader for a precise tap

    @property
    def start(self):
        return self.points[0][0]

    @property
    def end(self):
        return self.points[-1][0]

    @property
    def bounds(self):
        outline, arrow = self.drawing()
        xs, ys = zip(*outline, *arrow)
        return min(xs), min(ys), max(xs), max(ys)

    def drawing(self, until=None):
        """Resolve a replay frame without drawing the path used to aim the arrow."""
        points = [p[1:] for p in self.points if until is None or p[0] <= until]
        if self.arrow_at is None or len(points) <= self.arrow_at:
            return points[:self.outline_count], ()
        if self.context is not None:
            outline = self.context.drawing()[0]
            base = points[0]
        else:
            outline = points[:self.outline_count or self.arrow_at+1] if self.kind == "circle_arrow" else []
            base = outline[-1] if outline else points[0]
        return outline, (self.tail or base, points[-1])

    @property
    def target(self):
        if self.arrow_at is not None:
            return self.points[-1][1:]
        if self.kind in ("drag", "click"):
            return self.points[0][1:]
        l, t, r, b = self.bounds
        return (l+r)//2, (t+b)//2

    @property
    def title(self):
        return "移动" if self.transit else KINDS[self.kind]

    @property
    def transit(self):
        """Keep navigation in the timeline without making it a pointing target."""
        if not self.alt and self.kind in ("drag", "circle"):
            # Older recordings may already label a slider return as a circle.
            return horizontal_scrub(self.points)
        if self.kind != "loop":
            return False
        l, t, r, b = self.bounds
        short, long = sorted((r-l, b-t))
        _, x0, y0 = self.points[0]
        _, x1, y1 = self.points[-1]
        return long > 4*short and hypot(x0-x1, y0-y1) > .75*short

    @property
    def circles(self):
        if self.kind not in ("loop", "circle") or self.transit:
            return 0
        if self.kind == "loop":
            return 1   # passive movement was already cut into single loops
        # One continuous Alt stroke can wind around its target several times.
        x, y = self.target
        vectors = [(px-x, py-y) for _, px, py in self.points]
        angles = (atan2(ax*by-ay*bx, ax*bx+ay*by)
                  for (ax, ay), (bx, by) in zip(vectors, vectors[1:]))
        return max(1, round(abs(sum(angles))/tau))


def horizontal_scrub(points):
    """A narrow horizontal drag with substantial travel in both directions."""
    _, xs, ys = zip(*points)
    width = max(xs) - min(xs)
    if width < 64 or width < 4 * (max(ys) - min(ys)):
        return False
    # Ignore jitter on a one-way drag. Each retraced pixel adds two pixels
    # to the distance compared with a direct trip between the endpoints.
    travel = sum(abs(x - prev) for prev, x in zip(xs, xs[1:]))
    return travel - abs(xs[-1] - xs[0]) >= width / 2


def is_loop(points):
    """Accept a roughly closed oval, reject straight out-and-back strokes."""
    if len(points) < 7:
        return False
    _, xs, ys = zip(*points)
    w, h = max(xs)-min(xs), max(ys)-min(ys)
    if min(w, h) < 24 or hypot(xs[0]-xs[-1], ys[0]-ys[-1]) > .33*hypot(w, h):
        return False
    twice_area = sum(xs[i-1]*y - ys[i-1]*xs[i] for i, y in enumerate(ys))
    return abs(twice_area) > .80*w*h


def free_loop(points):
    """A passive circle needs one sustained turn. Explicit Alt strokes are unrestricted."""
    if not is_loop(points):
        return False
    _, xs, ys = zip(*points)
    w, h = max(xs)-min(xs), max(ys)-min(ys)
    if min(w, h) < 36 or max(w, h) > 3.8*min(w, h):
        return False
    diagonal = hypot(w, h)
    if hypot(xs[0]-xs[-1], ys[0]-ys[-1]) > .28*diagonal:
        return False
    cx, cy = (min(xs)+max(xs))/2, (min(ys)+max(ys))/2
    net = total = 0.
    for (a,x,y), (b,u,v) in zip(points, points[1:]):
        if b-a > 180 or hypot(u-x, v-y) > .56*diagonal:
            return False
        ax, ay, bx, by = x-cx, y-cy, u-cx, v-cy
        angle = atan2(ax*by-ay*bx, ax*bx+ay*by)
        net += angle
        total += abs(angle)
    return abs(net) >= .8*tau and abs(net) >= .82*total


def pen_region(points):
    """Find where an explicit pen stroke surrounded an area, even if the
    user then moved inward before pressing right. Leave passive loops strict."""
    if is_loop(points):
        return len(points)
    _, x0, y0 = points[0]
    x1 = x2 = prev_x = x0
    y1 = y2 = prev_y = y0
    length = area = 0.
    best, gap = None, .52
    for count, (_, x, y) in enumerate(points[1:], 2):
        x1, x2 = min(x1, x), max(x2, x)
        y1, y2 = min(y1, y), max(y2, y)
        length += hypot(x-prev_x, y-prev_y)
        area += (prev_x-x0)*(y-y0) - (prev_y-y0)*(x-x0)
        prev_x, prev_y = x, y
        w, h = x2-x1, y2-y1
        if count < 4 or min(w, h) < 24 or abs(area) < .75*w*h:
            continue
        diagonal = hypot(w, h)
        ratio = hypot(x-x0, y-y0)/diagonal
        if length >= 1.6*diagonal and ratio <= gap:
            best, gap = count, ratio
    return best


def classify(points, alt, arrow_at=None):
    """Ignore stationary Alt+left taps. Only a stroke or arrow makes a mark."""
    if alt and arrow_at is not None:
        count = pen_region(points[:arrow_at+1])
        return Action("circle_arrow" if count else "arrow", points, True, arrow_at, count)
    _, x0, y0 = points[0]
    if all(hypot(x-x0, y-y0) <= (12 if alt else 7) for _, x, y in points):
        return None if alt else Action("click", points)
    # A single mouse-up coordinate can be delivered after the pointer has
    # already left a closed circle. Keep the raw trace, trim only that outlier.
    if alt and len(points) >= 9 and points[-1][0]-points[-2][0] <= 50:
        path = points[:-1]
        _, xs, ys = zip(*path)
        jump = hypot(xs[-1]-points[-1][1], ys[-1]-points[-1][2])
        if jump > max(52, .65*hypot(max(xs)-min(xs), max(ys)-min(ys))) and is_loop(path):
            return Action("circle", path, True)
    if alt:
        count = pen_region(points)
        if count:
            return Action("circle", points, True, outline_count=count)
    elif is_loop(points) and not horizontal_scrub(points):
        return Action("circle", points)
    return Action("ink" if alt else "drag", points, alt)


@dataclass
class Sequence:
    frames: list[tuple[int, Any]]  # recording time in ms and a clean, fixed crop
    anchor: int  # frame that received the original mark
    offset: tuple[int, int]  # crop origin within the original still


@dataclass
class Shot:
    start: int
    end: int
    at: int
    x: int
    y: int
    left: int
    top: int
    image: Any  # QImage, without cursor decoration
    pin: int | None = None
    label: str = ""
    action: Action | None = None
    annotated: bool = False  # legacy v2 exports already contain the line and badge
    motion: Sequence | None = None

    @property
    def local(self):
        return self.x - self.left, self.y - self.top

    @property
    def explicit(self):
        return self.pin is not None and (self.action is None or self.action.alt)

    @property
    def whole_window(self):
        return self.action is not None and self.action.kind == "window"

    @property
    def deliberate(self):
        """Drawn on purpose, so it needs no spoken "this"."""
        return self.explicit or self.whole_window or (
            self.action is not None and self.action.kind == "loop" and not self.action.transit)


@dataclass
class Recording:
    audio: bytes = b""  # mono signed PCM16
    rate: int = 16000
    trace: list[tuple[int, int, int]] = field(default_factory=list)
    shots: list[Shot] = field(default_factory=list)
    words: list[Word] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    example: bool = False
    actions: list[Action] = field(default_factory=list)
    manual_only: bool = False
    heard: int = 0  # samples already transcribed into words while recording

    @property
    def duration(self):
        return max(round(500 * len(self.audio) / self.rate), self.actions[-1].end if self.actions else 0)


@dataclass
class Reference:
    key: str
    token: str
    time: int
    index: int | None
    uncertain: bool
    label: str = ""
    action_label: str = ""
    members: list[int] = field(default_factory=list)  # indices in the original shots
    mention_times: list[int] = field(default_factory=list)

    def __post_init__(self):
        if not self.members and self.index is not None:
            self.members = [self.index]
        if not self.mention_times and self.token:
            self.mention_times = [self.time]

    def describe(self, shots):
        actions = [shots[i].action for i in self.members]
        if actions and actions[-1] and actions[-1].context is not None:
            self.action_label = actions[-1].title
        elif actions and all(a and a.circles for a in actions):
            count = sum(a.circles for a in actions)
            self.action_label = f"圈画 {count} 次" if count > 1 else actions[0].title
        elif len(actions) > 1:
            self.action_label = f"合并 {len(actions)} 处"
        else:
            self.action_label = actions[0].title if actions and actions[0] else ""


class Tracker:
    """Turn cursor samples into stable intervals. A mark does not click the UI."""

    def __init__(self, recording, grab, changed):
        self.recording = recording
        self.grab = grab  # (x, y) -> image, left, top
        self.changed = changed
        self.anchor = None
        self.current = None
        self.checked = -1000

    def reset(self):
        self.anchor = self.current = None

    def action(self, act, region):
        self.reset()
        self.recording.actions.append(act)
        if region is None:
            return
        image, left, top = region
        at = act.end if act.arrow_at is not None or act.kind == "window" else (act.start + act.end)//2
        target = (left+image.width()//2, top+image.height()//2) if act.kind == "window" else act.target
        shot = Shot(act.start, act.end, at, *target, left, top, image, pin=at, action=act)
        self.recording.shots.append(shot)
        return shot

    def sample(self, t, x, y, pin=False):
        self.recording.trace.append((t, x, y))
        if self.anchor is None or hypot(x - self.anchor[1], y - self.anchor[2]) > 16:
            self.anchor = t, x, y
            self.current = None
        if not pin:
            if self.current is None and t - self.anchor[0] < 240:
                return
            if self.current is not None and t - self.checked < 480:
                self.current.end = t
                return
        if t - self.checked < 200 and not pin and self.current is None:
            return
        self.checked = t
        old = self.current
        # Refresh the same region to detect scrolling under an unmoving pointer.
        gx, gy = (old.x, old.y) if old and not pin else (x, y)
        image, left, top = self.grab(gx, gy)
        if old and not pin and (left, top) == (old.left, old.top) and not self.changed(old.image, image):
            old.end = t
            return
        if old and pin and old.pin is None and not self.changed(old.image, image):
            self.recording.shots.pop()
            start = old.start
        else:
            start = t if old else self.anchor[0]
        shot = Shot(start, t, t, gx, gy, left, top, image, t if pin else None)
        self.recording.shots.append(shot)
        self.current = shot
        return shot


DEICTIC = re.compile(
    r"(?P<whole>(?:[这那]?一?整个|整张|整幅|整块)(?:屏幕|画面|窗口|页面|图像|图|界面|构图)|全屏|整屏|整体|全局)"
    r"|[这那](?:个(?!时候)|里|儿|边|块|一块|一段|一行|一列|张|幅|项|处|一项|片|部分|一部分|一页|种|一栏|段|行|列|条|款|份|组|套|点位置)"
    r"|此处|(?<![a-z])(?:this|that|here|there)(?![a-z])", re.I
)


def spell(words):
    """The sentence and the start and end of each character, whatever units the recognizer used."""
    spans = []
    for w in words:
        n = len(w.text)
        spans.extend((w.start + (w.end-w.start)*i/n, w.start + (w.end-w.start)*(i+1)/n) for i in range(n))
    return "".join(w.text for w in words), spans


def mentions(words):
    """Locate mentions even when ASR split a Chinese word across tokens."""
    text, spans = spell(words)
    for match in DEICTIC.finditer(text):
        times = [(a+b)/2 for a, b in spans[match.start():match.end()]]
        yield match, round(sum(times) / len(times))


SHOWING = re.compile(r"[这那]样子?(?!的话|一来)")
STOPS = "，。！？；：、…,.!?;:\n"


def spot(words, start, end, low, high):
    """Find where a mark that nobody named belongs in the sentence.

    It goes behind a nearby "like this". Otherwise it goes to a pause close to the end of the
    stroke: behind the clause it was drawn in, or ahead of the next one if it was drawn in silence.
    """
    text, spans = spell(words)
    near = []
    for match in SHOWING.finditer(text):
        t = (spans[match.start()][0] + spans[match.end()-1][1])/2
        delta = max(start-t, t-end, 0)
        if low <= match.end() <= high and delta <= 900:
            near.append((delta, match.end()))
    if near:
        return min(near)[1]
    best = None
    for i in range(low, high+1):
        before, after = text[i-1:i], text[i:i+1]
        if before.isascii() and before.isalnum() and after.isascii() and after.isalnum():
            continue  # inside an English word or a number
        said, rest = text[:i].rstrip(STOPS), text[i:].lstrip(STOPS)
        head, tail = len(said), len(text)-len(rest)
        since = spans[head-1][1] if said else end
        until = spans[tail][0] if rest else end
        stop = not said or not rest or head < tail
        if stop and i != (tail if rest and (not said or start >= since-200) else head):
            continue  # Only one side of the punctuation is right for each mark.
        cost = max(since-end, end-until, 0) - (900 if stop else min(400, until-since))
        if best is None or cost < best[0]:
            best = cost, i
    return best[1] if best else high




def cue_strength(match):
    """Distinguish a location, an object in a command and a hesitation in speech."""
    token = match.group().lower()
    if token not in ("这个", "那个", "这种", "那种", "this", "that"):
        return 2
    before = match.string[:match.start()].rstrip()
    after = match.string[match.end():].lstrip()
    if re.match(r"(?:到底|怎么说|叫什么|就是说|就是|其实|好像|可能|应该|呃|嗯|啊)", after):
        return 0
    if re.search(r"(?:把|将|点|点击|改|移|看|选|选择|删|删除|换|去掉|保留|复制|比较|挪|用|放到|改成)$", before):
        return 2
    if re.match(r"(?:按[钮键]|图标|位置|[菜单选]项|菜单|区域|地方|控件|输入框|窗口|"
                r"标题|图片|颜色|节点|链接|文字|文件|单元格|表格|元素|字体|图层|页面|"
                r"不行|不要|不对|改成|移到|删掉|放到|往[上下来左右]|大一点|小一点)", after):
        return 2
    if before.endswith(("你", "我", "想", "说", "然后", "就是")) or (
            before and after.startswith(("，", ",", "…", "、"))):
        return 0
    return 1


def score(t, shot):
    # People often settle the pointer a little before speaking. A nearby explicit
    # mark outweighs passive dwell, but never wins from far away in the recording.
    delta = max(shot.start - t, t - shot.end, 0)
    if delta > 1300:
        return None
    cost = delta + max(0, shot.start - t) * .24
    cost -= min(shot.end - shot.start, 900) * .12
    if shot.pin is not None:
        cost -= max(0, 650 - abs(shot.pin - t) * .50)
    if shot.action and shot.start <= t <= shot.end:
        cost -= 360
    return cost


def key_for(i):
    return chr(65 + i) if i < 26 else str(i + 1)


def same_view(a, b):
    """Compare the same desktop pixels, not the centers of two moving crops."""
    if a.image is None or b.image is None or a.image is b.image:
        return True
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QImage
    import numpy as np
    l, t = max(a.left, b.left), max(a.top, b.top)
    w = min(a.left+a.image.width(), b.left+b.image.width()) - l
    h = min(a.top+a.image.height(), b.top+b.image.height()) - t
    if w <= 0 or h <= 0:
        return False

    def patch(s):
        crop = s.image.copy(l-s.left, t-s.top, w, h)
        small = crop.scaled(32, 24, Qt.AspectRatioMode.IgnoreAspectRatio,
                            Qt.TransformationMode.SmoothTransformation).convertToFormat(QImage.Format.Format_RGB888)
        return np.frombuffer(small.constBits(), np.uint8).astype(np.int16)
    return np.abs(patch(a)-patch(b)).mean() < 18


def geometry(shot):
    l, t, r, b = shot.action.bounds
    return shot.x, shot.y, max(1, r-l), max(1, b-t)


def separation(a, b):
    x, y, w, h = a
    X, Y, W, H = b
    return hypot(2*(x-X)/(w+W), 2*(y-Y)/(h+H))


def middle(shots, group):
    return tuple(median(values) for values in zip(*(geometry(shots[i]) for i in group)))


def follows(shots, group, new):
    prev = shots[group[-1]]
    if new.start - prev.end > 900:
        return False
    # Compare with both the latest circle and the group, so a series of small
    # steps across the screen cannot slowly drag a target to a different place.
    return (separation(geometry(new), geometry(prev)) <= .45
            and separation(geometry(new), middle(shots, group)) <= .55
            and same_view(prev, new))


def targets(shots):
    """Group deliberate repetitions before matching speech. Keep originals intact."""
    result, recent = [], None
    for i, shot in enumerate(shots):
        act = shot.action
        if act and act.transit:
            recent = None
            continue
        if act and act.context is not None and recent and shots[recent[-1]].action is act.context:
            recent.append(i)
            recent = None
            continue
        # A normal button drag can change the app even if it happens to be round.
        if act and (act.kind == "loop" or act.kind == "circle" and act.alt):
            if recent and follows(shots, recent, shot):
                recent.append(i)
            else:
                recent = [i]
                result.append(recent)
        else:
            if act or shot.pin is not None:
                recent = None
            result.append([i])
    return result


def representative(shots, group):
    if len(group) < 2:
        return group[0]
    if shots[group[-1]].action.context is not None:
        return group[-1]
    center = middle(shots, group)
    def quality(i):
        g = geometry(shots[i])
        size_error = sum(abs(g[k]-center[k])/center[k] for k in (2, 3))
        return separation(g, center) + .25*size_error
    moving = [i for i in group if shots[i].motion]
    return min(moving or group, key=quality)


def best_target(time, shots, groups, last, strength=2, whole=False):
    # Score each group once. Several neighboring circles for the same target
    # must not compete with one another and create artificial ambiguity.
    ranked = []
    for n in range(max(0, last), len(groups)):
        group = groups[n]
        costs = []
        for i in group:
            shot = shots[i]
            delta = max(shot.start-time, time-shot.end, 0)
            if whole and not shot.whole_window:
                continue
            if not shot.explicit and not shot.whole_window:
                if not strength:
                    continue
                if shot.action is None:
                    # Resting a cursor at the start of a long explanation isn't a point.
                    if strength < 2 or shot.end-shot.start < 450 or time-shot.start > 1600 or delta > 240:
                        continue
                elif strength == 1:
                    # Bare "这个" needs active evidence, not a nearby click or hover.
                    if shot.action.kind != "loop" or delta > 120:
                        continue
                elif delta > (600 if shot.action.kind == "loop" else 340):
                    continue
            cost = score(time, shot)
            if cost is not None:
                costs.append((cost, i))
        if not costs:
            continue
        cost, i = min(costs)
        if n == last and time > shots[group[-1]].end:
            cost += 360
        ranked.append((cost, n, i))
    if not ranked:
        return None, True
    ranked.sort()
    cost, n, i = ranked[0]
    shot = shots[i]
    unsure = (cost > 520 or max(shot.start-time, time-shot.end) > 450
              or len(ranked) > 1 and ranked[1][0]-cost < 220)
    return n, unsure


def places(shots, groups=None):
    """The marks to deliver, which are also the ones the capsule counts. One entry per place.

    Three or more places circled without Alt and without a break is a scan of the screen.
    Those circles only count for a word that names them.
    """
    groups = targets(shots) if groups is None else groups
    scans, run, last = [], [], None
    for group in groups:
        if not all(shots[i].action and shots[i].action.kind == "loop" for i in group):
            continue
        if last is None or shots[group[0]].start-last >= 350:
            run = []
            scans.append(run)
        run.append(group)
        last = shots[group[-1]].end
    scanned = [group for run in scans if len(run) > 2 for group in run]
    return [group for group in groups if any(shots[i].deliberate for i in group) and group not in scanned]


def align(recording):
    """Bind words to groups while retaining every original timestamp and image."""
    shots = recording.shots
    groups = targets(shots)
    if recording.manual_only:
        groups = [[i for i in g if shots[i].explicit] for g in groups]
        groups = [g for g in groups if g]
    text = "".join(w.text for w in recording.words)
    refs, links, used = [], [], {}
    # Removing a slider shot from the candidate list alone can reassign
    # "here" to an unrelated arrow just before or after the drag.
    scrubs = [(a.start, a.end) for a in recording.actions
              if a.kind in ("drag", "circle") and a.transit]
    last = -1
    for match, time in mentions(recording.words):
        if not recording.manual_only and any(start <= time <= end for start, end in scrubs):
            continue
        n, unsure = best_target(time, shots, groups, last, cue_strength(match), bool(match["whole"]))
        if n is None:
            # No ghost letters: leave the original words alone. All original
            # shots are still available under "添加指向" in the review window.
            continue
        if match.group() in ("这套", "那套"):
            # This may refer to the whole set instead of the part under the mouse.
            unsure = True
        group = groups[n]
        action = shots[group[-1]].action
        precise = action is not None and (action.arrow_at is not None or action.kind == "window")
        if n == last and used[n].token != match.group() and not precise:
            unsure = True
        if n in used and (precise or len(group) > 1 or used[n].token == match.group()):
            ref = used[n]
            ref.mention_times.append(time)
            ref.uncertain |= unsure
        else:
            i = representative(shots, group)
            ref = Reference("", match.group(), time, i, unsure, members=list(group))
            refs.append(ref)
        last = n
        used[n] = ref
        links.append((match.end(), ref))
    marked = places(shots, groups)
    for n, group in enumerate(groups):
        if n in used:
            continue
        deliberate = group in marked
        gesture_only = not text.strip() and shots[group[0]].action is not None
        if deliberate or gesture_only:
            i = representative(shots, group)
            ref = Reference("", "", shots[i].pin, i, False, members=list(group))
            refs.append(ref)
            if text.strip():
                low = max((at for at, r in links if r.time <= ref.time), default=0)
                high = min((at for at, r in links if r.time > ref.time), default=len(text))
                low, high = (low, high) if low <= high else (0, len(text))
                links.append((spot(recording.words, shots[group[0]].start, shots[group[-1]].end, low, high), ref))
                ref.mention_times = [ref.time]
    # Give unspoken gestures their real place in sequence, not a tail after the spoken ones.
    refs.sort(key=lambda r: shots[r.members[0]].start if r.members else r.time)
    for n, ref in enumerate(refs):
        ref.key = key_for(n)
        if ref.index is not None:
            ref.label = shots[ref.index].label
            ref.describe(shots)
    for offset, ref in sorted(links, key=lambda link: (link[0], link[1].time), reverse=True):
        text = text[:offset] + f"【{ref.key}】" + text[offset:]
    return text.strip(), refs


MARKER = re.compile(r"【([A-Z]|\d+)】")


def compact_markers(text):
    """Show a repeated target once per sentence, keeping each link for review."""
    previous, end = None, 0
    chunks = []
    for mark in MARKER.finditer(text):
        words = text[end:mark.start()]
        chunks.append(words)
        if mark[1] != previous or re.search(r"[。！？.!?\n]", words):
            chunks.append(mark[0])
        previous, end = mark[1], mark.end()
    chunks.append(text[end:])
    return "".join(chunks).strip()


def renumber(text, refs, shots):
    """Keep text, captions and the timeline in sync, including repeated tokens."""
    refs.sort(key=lambda ref: shots[ref.members[0]].start if ref.members else ref.time)
    keys = {}
    for i, ref in enumerate(refs):
        keys[ref.key] = key_for(i)
        ref.key = key_for(i)
        ref.describe(shots)
    return MARKER.sub(lambda m: f"【{keys.get(m[1], m[1])}】", text)


def merge_refs(text, refs, shots, source, dest):
    """Keep the destination's chosen picture and use it for every linked word."""
    if source is dest or source.index is None or dest.index is None:
        return text
    dest.members = sorted(set(source.members + dest.members), key=lambda i: shots[i].start)
    dest.mention_times = sorted(source.mention_times + dest.mention_times)
    dest.time = dest.mention_times[0] if dest.mention_times else shots[dest.members[0]].at
    dest.token = dest.token or source.token
    dest.label = dest.label or source.label
    dest.uncertain = False
    refs.remove(source)
    return renumber(text.replace(f"【{source.key}】", f"【{dest.key}】"), refs, shots)


def split_ref(text, refs, shots, ref):
    """Reattach each spoken mention to the closest original stroke."""
    if len(ref.members) < 2:
        return text
    by_index = {}
    existing = {r.key for r in refs}
    available = (key_for(i) for i in range(len(refs)+len(ref.members)) if key_for(i) not in existing)
    for i in ref.members:
        shot = shots[i]
        label = ref.label if i == ref.index else shot.label
        by_index[i] = Reference(next(available), "", shot.at, i, False, label)
    markers = []
    for time in ref.mention_times:
        i = min(ref.members, key=lambda j: (max(shots[j].start-time, time-shots[j].end, 0),
                                            abs(shots[j].at-time)))
        member = by_index[i]
        member.token = ref.token
        member.mention_times.append(time)
        member.time = member.mention_times[0]
        markers.append(member.key)
    linked = iter(markers)
    text = re.sub(re.escape(f"【{ref.key}】"), lambda _: f"【{next(linked, by_index[ref.index].key)}】", text)
    refs.remove(ref)
    refs.extend(by_index.values())
    return renumber(text, refs, shots)


def caption(ref):
    if ref.action_label == KINDS["window"] and not ref.label.strip():
        return ref.action_label
    label = ref.label.strip() or ("图中标记处" if ref.index is not None else "位置待确认")
    return f"{ref.action_label} · {label}" if ref.action_label else label


def prompt(text, refs):
    lines = [f"【{r.key}】{caption(r)}" for r in refs]
    return "\n\n".join(part for part in [compact_markers(text), "\n".join(lines)] if part)
