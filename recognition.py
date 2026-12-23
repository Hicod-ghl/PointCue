"""Offline inference. Only the selected stills are sent to our local OCR engine."""

from math import gcd, hypot

import numpy as np

from timeline import Word, align


def mono_16k(audio, rate):
    data = np.frombuffer(audio, dtype="<i2").astype(np.float32) / 32768
    if rate != 16000:
        from scipy.signal import resample_poly
        factor = gcd(rate, 16000)
        data = resample_poly(data, 16000 // factor, rate // factor)
    return data


def phrase_end(audio, rate, start):
    """Find a sample inside the first pause that closes a long enough phrase after start.

    Noise that hides the pauses only means no early cut. The audio is then
    transcribed in one piece after the recording stops.
    """
    size = round(rate * .03)
    pcm = np.frombuffer(audio, dtype="<i2")
    frames = pcm[:len(pcm) // size * size].reshape(-1, size).astype(np.float32) / 32768
    if not len(frames):
        return None
    level = np.sqrt((frames ** 2).mean(axis=1))
    first = start // size
    quiet = level[first:] < max(.004, np.percentile(level, 95) * .1)
    voiced = np.flatnonzero(~quiet)
    if not len(voiced):
        return None
    edges = np.flatnonzero(np.diff(np.r_[False, quiet, False]))
    for begin, end in edges.reshape(-1, 2):
        spoken, pause = (begin - voiced[0]) * .03, (end - begin) * .03
        # Wait for a sentence-like pause at first, settle for a breath later.
        if spoken >= 5 and pause >= (.6 if spoken < 12 else .3):
            return int(first + (begin + end) // 2) * size
    return None


def near_text(boxes, x, y):
    choices = []
    for corners, text, prob in boxes or ():
        if float(prob) < .62 or not text.strip() or text.strip() in ("+", "…", "·"):
            continue
        xs, ys = zip(*corners)
        dx = max(min(xs) - x, x - max(xs), 0)
        dy = max(min(ys) - y, y - max(ys), 0)
        # Adjacent rows are less likely than text on the same line.
        distance = hypot(dx, dy * 1.65)
        name = text.strip()[:64]
        if distance <= 24:
            choices.append((distance, -float(prob), name))
        elif dx < 245 and dy < 128:
            # A blank drop target has no name. Relate it to visible text
            # without claiming the nearest control is the target.
            horiz = ("左" if x < min(xs) else "右") if dx > 24 else ""
            vert = ("上" if y < min(ys) else "下") if dy > 14 else ""
            if horiz or vert:
                suffix = "方" if vert else "侧"
                choices.append((distance, -float(prob), f"「{name}」{horiz}{vert}{suffix}"))
    return min(choices)[2] if choices else ""


class LocalModels:
    def __init__(self):
        self.ocr = None
        self.qwen = None
        self.closed = False
        self.device = "cpu"

    def load_speech(self, cpu=False):
        if self.closed or self.qwen is not None:
            return
        from qwen_local import QwenLocal
        engine = QwenLocal(cpu)
        self.qwen = engine
        if self.closed:
            self.close()
            return
        self.device = engine.device
        self.model_name = "Qwen3-ASR 0.6B Q8"

    def drop_engine(self):
        engine, self.qwen = self.qwen, None
        if engine is not None:
            engine.close()

    def hear(self, rec, audio):
        """Append the words of the next stretch of the recording."""
        words = self.qwen.transcribe(mono_16k(audio, rec.rate), round(rec.heard * 1000 / rec.rate))
        if rec.words and not "".join(w.text for w in words).strip("嗯。"):
            # Qwen hears "嗯。" in the click or breath after the last phrase.
            words = []
        if rec.words and words and rec.words[-1].text.isascii() and words[0].text.isascii():
            rec.words.append(Word(words[0].start, words[0].start, " "))
        rec.words.extend(words)
        rec.heard += len(audio) // 2

    def listen(self, cap):
        """Transcribe finished phrases while the user is still talking."""
        rec = cap.rec
        try:
            self.load_speech()
            import scipy.signal  # a slow first import, better now than after stop
            while not cap.done.wait(.3):
                audio = b"".join(cap.chunks[:])
                cut = phrase_end(audio, rec.rate, rec.heard)
                if cut is not None:
                    self.hear(rec, audio[rec.heard*2:cut*2])
        except Exception:
            self.start_over(rec)

    def start_over(self, rec):
        rec.words.clear()
        rec.heard = 0
        self.drop_engine()

    def close(self):
        self.closed = True
        self.drop_engine()

    def load_ocr(self):
        if self.ocr is None:
            from rapidocr_onnxruntime import RapidOCR
            self.ocr = RapidOCR(use_angle_cls=False, det_model_path=None, det_limit_side_len=352)

    def transcribe(self, rec):
        rest = rec.audio[rec.heard*2:]
        pcm = np.frombuffer(rest, dtype="<i2")
        if len(pcm) < rec.rate / 4 or np.max(np.abs(pcm / 32768)) < .008:
            if not rec.words:
                rec.notes.append("没有检测到清晰语音，可直接填写指令。")
            return
        try:
            self.load_speech()
            self.hear(rec, rest)
        except Exception:
            if self.closed:
                return
            # A lost or crowded GPU must not cost the recording. Finish it with the
            # same model on the CPU. The next recording starts on the GPU again.
            self.start_over(rec)
            self.load_speech(cpu=True)
            try:
                self.hear(rec, rec.audio)
            finally:
                self.drop_engine()
        if not rec.words:
            rec.notes.append("未识别出指令，可直接填写。")

    def read_label(self, shot):
        self.load_ocr()
        from PySide6.QtGui import QImage
        region = shot.image.convertToFormat(QImage.Format.Format_BGR888)
        h, w = region.height(), region.width()
        arr = np.frombuffer(region.constBits(), np.uint8).reshape(h, region.bytesPerLine())
        boxes, _ = self.ocr(arr[:, :w*3].reshape(h, w, 3).copy())
        return near_text(boxes, *shot.local)

    def process(self, rec, progress=lambda msg: None):
        progress("在本机转写语音…")
        try:
            self.transcribe(rec)
        except Exception as exc:
            rec.notes.append(f"语音转写失败（{exc}）。可手动填写，录音仍可导出。")
        text, refs = align(rec)
        progress("匹配鼠标位置，读取附近文字…")
        try:
            seen = set()
            for r in refs:
                if r.index is not None:
                    shot = rec.shots[r.index]
                    if r.index not in seen and not shot.whole_window:
                        shot.label = self.read_label(shot)
                        seen.add(r.index)
                    r.label = shot.label
        except Exception as exc:
            rec.notes.append(f"局部文字识别失败（{exc}）。可直接用图或手动命名。")
        return text, refs
