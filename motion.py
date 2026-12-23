"""Short, local bursts attached to an existing point. No background capture."""

import numpy as np
import win32gui
from PySide6.QtCore import QRect, Qt
from PySide6.QtGui import QImage, QRegion

from timeline import Sequence
from window_cue import visible_region, window_at


INTERVAL = 120
SPAN = 1200
MAX_BYTES = 64 * 1024 * 1024


def focus_box(shot):
    """Measure the indicated detail, not the entire screenshot or the arrow tail."""
    if shot.action and shot.action.kind in ("circle", "loop", "ink"):
        l, t, r, b = shot.action.bounds
        return QRect(l-6, t-6, r-l+13, b-t+13)
    return QRect(shot.x-120, shot.y-90, 240, 180)


def signature(image, roi):
    detail = image.copy(roi)
    if detail.width() > 180 or detail.height() > 120:
        detail = detail.scaled(180, 120, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)
    rgb = detail.convertToFormat(QImage.Format.Format_RGBA8888)
    return np.frombuffer(rgb.constBits(), np.uint8).reshape(rgb.height(), -1, 4)[:, :, :3].astype(np.int16)


def distinct(a, b):
    # A blink is small relative to a face. Count changed pixels near the
    # target instead of averaging the entire frame. Ignore noise and carets.
    changed = np.max(np.abs(a - b), axis=2) >= 22
    return (np.count_nonzero(changed) >= max(28, changed.size * .004) and
            changed.any(axis=0).sum() >= 4 and changed.any(axis=1).sum() >= 4)


def cut(a, b):
    """Reject abrupt changes across most of the crop, e.g. a cut to white."""
    def thumbnail(image):
        small = image.scaled(48, 27, Qt.AspectRatioMode.IgnoreAspectRatio,
                             Qt.TransformationMode.SmoothTransformation)
        rgb = small.convertToFormat(QImage.Format.Format_RGBA8888)
        return np.frombuffer(rgb.constBits(), np.uint8).reshape(-1, 4)[:, :3].astype(np.int16)
    delta = np.max(np.abs(thumbnail(a) - thumbnail(b)), axis=1)
    return np.mean(delta >= 65) > .55


def select_frames(samples, anchor, roi):
    """Keep changes in time order, including A → B → A, and the marked frame."""
    keep = []
    last = None
    for i, (_, image) in enumerate(samples):
        current = signature(image, roi)
        if last is None or distinct(last, current):
            keep.append(i)
            last = current
        elif i == anchor:
            keep[-1] = i
            last = current
    if len(keep) > 4:
        first, final = keep[0], keep[-1]
        chosen = {first, final, anchor}
        # Spread the remaining panels over the actual changes, not the
        # idle time before/after a short action.
        start, end = samples[first][0], samples[final][0]
        fractions = (1/3, 2/3)
        if len(chosen) == 3:
            fractions = (2/3,) if samples[anchor][0] < (start+end)/2 else (1/3,)
        for fraction in fractions:
            target = start + (end-start) * fraction
            chosen.add(min((i for i in keep if i not in chosen), key=lambda i: abs(samples[i][0]-target)))
        keep = sorted(chosen)
    return keep


class Burst:
    """One active gesture, advanced by the existing microphone sampling timer."""

    def __init__(self, read):
        self.read = read
        self.remaining = MAX_BYTES
        self.clear()

    def clear(self):
        self.area = self.rect = self.shot = None
        self.samples = []
        self.anchor = None

    def _safe(self):
        return (win32gui.GetForegroundWindow() == self.foreground and
                window_at(*self.point) == self.area and
                QRegion(self.rect).subtracted(visible_region(self.area)).isEmpty())

    def _open(self, point, rect):
        area = window_at(*point)
        if not area:
            return False
        l, t, r, b = area.rect
        rect = rect.intersected(QRect(l, t, r-l, b-t))
        if (not rect.contains(*point) or rect.width() < 64 or rect.height() < 48 or
                rect.width() * rect.height() * 4 > self.remaining or
                rect.width() > 1280 or rect.height() > 720):
            return False
        self.area, self.rect, self.point = area, rect, point
        self.foreground = win32gui.GetForegroundWindow()
        return self._safe()

    def stroke(self, t, x, y):
        """Begin only after an Alt gesture is under way. Never follow the pointer."""
        if self.area is None and self.remaining > 0:
            try:
                if not self._open((x, y), QRect(x-320, y-170, 640, 340)):
                    self.clear()
                    return
            except Exception:
                self.clear()
                return
        self.tick(t)

    def mark(self, shot, t):
        if self.shot is not None:
            self.finish()
        if (not shot or shot.whole_window or self.remaining <= 0 or
                not (shot.explicit or shot.action and shot.action.kind == "loop")):
            self.clear()
            return
        try:
            old_area, old_rect, old_samples = self.area, self.rect, self.samples
            if old_area and self.foreground != win32gui.GetForegroundWindow():
                old_samples = []
            self.clear()
            rect = shot.image.rect().translated(shot.left, shot.top)
            if not self._open((shot.x, shot.y), rect):
                self.clear()
                return
            # A drag may have ended far from its start. Only reuse samples
            # which show the same window and contain the final target.
            if old_area == self.area and old_samples and t - old_samples[0][0] <= SPAN:
                common = self.rect.intersected(old_rect)
                if common.contains(focus_box(shot).intersected(self.rect)):
                    self.rect = common
                    crop = common.translated(-old_rect.x(), -old_rect.y())
                    self.samples = [(at, im.copy(crop)) for at, im in old_samples if at < t-40]
            crop = self.rect.translated(-shot.left, -shot.top)
            image = shot.image if crop == shot.image.rect() else shot.image.copy(crop)
            if self.samples and cut(self.samples[-1][1], image):
                self.samples.clear()
            self.shot = shot
            self.anchor = len(self.samples)
            self.samples.append((t, image))
        except Exception:
            # Failure of this optional capture must not discard a valid still.
            self.clear()

    def tick(self, t):
        if self.area is None:
            return
        if self.samples:
            if t - self.samples[0][0] > SPAN:
                if self.shot is not None:
                    self.finish()
                return
            if t - self.samples[-1][0] < INTERVAL:
                return
        try:
            if not self._safe():
                self.finish()
                return
            image = self.read(self.rect)
            if image.size() != self.rect.size() or not self._safe():
                self.finish()
                return
            if self.samples and cut(self.samples[-1][1], image):
                if self.shot:
                    self.finish()
                    return
                self.samples.clear()
            self.samples.append((t, image))
        except Exception:
            self.finish()

    def finish(self):
        try:
            if self.shot is None or len(self.samples) < 2:
                return
            roi = focus_box(self.shot).intersected(self.rect)
            if roi.isEmpty():
                return
            keep = select_frames(self.samples, self.anchor, roi.translated(-self.rect.x(), -self.rect.y()))
            if len(keep) < 2:
                return
            frames = [self.samples[i] for i in keep]
            cost = sum(im.sizeInBytes() for _, im in frames if im is not self.shot.image)
            if cost <= self.remaining:
                offset = self.rect.x()-self.shot.left, self.rect.y()-self.shot.top
                self.shot.motion = Sequence(frames, keep.index(self.anchor), offset)
                self.remaining -= cost
        except (ValueError, MemoryError, RuntimeError):
            # Keep the original mark even when a frame cannot be decoded.
            pass
        finally:
            self.clear()
