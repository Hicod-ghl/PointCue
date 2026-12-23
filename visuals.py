"""Draw the tutorial screens and the image a user can paste into a chat."""

import json
from math import cos, hypot, pi, sin
import wave
from dataclasses import asdict
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QPointF, QRect, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath, QPen

from appearance import FAMILIES
from face import REACH, UP_RIGHT, VERMILION, pin, pin_spot
from timeline import Action, Recording, Tracker, Word, caption, compact_markers, prompt

INK, ACCENT = "#141816", VERMILION
CENTER = Qt.AlignmentFlag.AlignCenter
WRAP = Qt.TextFlag.TextWrapAnywhere | Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop
ROUND = Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin


HEAVY = 2


@lru_cache(maxsize=64)
def font(px, bold=False):
    """Shared between frames. Resolving a font costs more than drawing with it."""
    result = QFont(FAMILIES)
    result.setPixelSize(px)
    result.setWeight(QFont.Weight.Bold if bold == HEAVY else QFont.Weight.Medium if bold else QFont.Weight.Normal)
    result.setFeature(QFont.Tag("tnum"), 1)
    return result


def box(p, x, y, w, h, color, radius=12, stroke=None):
    p.setBrush(QColor(color))
    p.setPen(QPen(QColor(stroke), 1) if stroke else Qt.PenStyle.NoPen)
    p.drawRoundedRect(QRectF(x, y, w, h), radius, radius)


def write(p, text, x, y, w, h, px, color=INK, bold=False, align=CENTER):
    p.setPen(QColor(color))
    p.setFont(font(px, bold))
    p.drawText(QRect(x, y, w, h), align, text)


def lake_cover(p):
    """An original, layered lake illustration for the local publishing example."""
    from random import Random
    from PySide6.QtGui import QLinearGradient
    rand = Random(12)
    p.setClipRect(0, 0, 640, 185)
    sky = QLinearGradient(0, 0, 0, 185)
    for at, color in ((0, "#6288A4"), (.45, "#F1C1AC"), (.70, "#FFDEB6"), (1, "#5E99AB")):
        sky.setColorAt(at, QColor(color))
    p.fillRect(0, 0, 640, 185, sky)
    p.setPen(Qt.PenStyle.NoPen)
    for radius, tint in [(73, "#0BFFECBC"), (54, "#1FFFF5CB"), (32, "#FFF0C7")]:
        p.setBrush(QColor(tint))
        p.drawEllipse(QPointF(392, 80), radius, radius)
    for i in range(22):
        box(p, rand.randint(-50, 600), rand.randint(8, 80), rand.randint(18, 132),
            rand.uniform(.45, 2), "#3BFFF4D9", 1)
    for layer, color in enumerate(("#908E9E", "#6A8293", "#466C82", "#255367")):
        ridge = QPainterPath(QPointF(-5, 134))
        for x in range(-5, 649, 3):
            depth = min(1., abs(x-391)/298)
            noise = (9*sin(x*.034+layer*2.5)+4*sin(x*.073)+2*sin(x*.21+layer)+rand.uniform(-1.5, 1.5))
            y = 106+layer*10-depth*(71-10*layer)+noise*(depth+.15)
            ridge.lineTo(x, min(132, y))
        ridge.lineTo(648, 134)
        p.fillPath(ridge, QColor(color))
    for i in range(160):
        x = rand.randint(0, 640)
        y = rand.randint(134, 184)
        box(p, x, y, rand.uniform(4, 52), .65, "#50FBE5D0" if i%3 else "#24386075", .3)
    for y in range(135, 185, 3):
        length = rand.uniform(7, 24)
        box(p, 392-length+rand.uniform(-9, 9), y, length*2, .9, "#CCFFF2C6", .4)
    for x, y, size in [(226, 35, 6), (252, 26, 4), (264, 45, 3.5)]:
        bird = QPainterPath(QPointF(x-size, y))
        bird.quadTo(x-2, y, x, y+size*.55)
        bird.quadTo(x+2, y, x+size, y-1)
        p.strokePath(bird, QPen(QColor("#263E51"), 1.3))
    sail = QPainterPath(QPointF(464, 117))
    sail.lineTo(464, 146)
    sail.lineTo(446, 146)
    sail.closeSubpath()
    p.fillPath(sail, QColor("#FFF8E9"))
    box(p, 445, 148, 25, 2, "#183845", 1)
    for x in range(0, 158, 3):
        ground = 147+x*.27
        ht = rand.uniform(.3, 1.)*(1-x/160)*105
        tree = QPainterPath(QPointF(x, ground-ht))
        for side in (1, -1):
            for j in range(1, 15):
                i = j if side > 0 else 15-j
                tree.lineTo(x+side*ht*i*.009*rand.uniform(.7, 1.3), ground-ht*(1-i/14))
                tree.lineTo(x+side*ht*i*.004, ground-ht*(1-i/14)-2)
        p.fillPath(tree, QColor("#163E4C"))
    land = QPainterPath(QPointF(0, 141))
    land.cubicTo(78, 145, 145, 178, 265, 185)
    land.lineTo(0, 185)
    p.fillPath(land, QColor("#143947"))


def tutorial_panel(source):
    """Two invented UI regions. Neither uses the real desktop."""
    im = QImage(640, 340, QImage.Format.Format_RGB32)
    im.fill(QColor("#FAFBFB"))
    with QPainter(im) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.save()
        if not source:
            p.translate(0, -109)
        lake_cover(p)
        p.restore()
        if source:
            write(p, "湖畔来信", 39, 221, 260, 41, 28, "#172D37", True, Qt.AlignmentFlag.AlignVCenter)
            write(p, "旅行随笔    /    公开可见", 40, 265, 260, 29, 15, "#647581", False, Qt.AlignmentFlag.AlignVCenter)
            box(p, 397, 231, 180, 57, "#325AE0", 28)
            write(p, "发布文章", 397, 231, 180, 57, 23, "#FFFFFF", True)
        else:
            for x, name in [(58, "预览"), (239, "分享")]:
                box(p, x, 118, 162, 118, "#EDF2F6", 14)
                write(p, name, x, 171, 162, 46, 20, "#314C61")
            p.setPen(QPen(QColor("#466779"), 2.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(139, 155), 13, 9)
            p.drawEllipse(QPointF(139, 155), 3, 3)
            p.drawPath(arrow_path(QPointF(311, 164), QPointF(329, 146), 15))
            p.setPen(QPen(QColor("#93AABC"), 1.6, Qt.PenStyle.DashLine))
            p.drawRoundedRect(QRectF(420, 118, 162, 118), 14, 14)
            write(p, "+", 420, 114, 162, 118, 40, "#647F95")
            write(p, "快捷操作", 58, 257, 530, 40, 16, "#70808E")
    return im


def demo(prepared=True):
    rec = Recording(example=True)
    with wave.open(str(Path(__file__).parent / "tests" / "demo.wav"), "rb") as f:
        rec.audio, rec.rate = f.readframes(f.getnframes()), f.getframerate()
    left, right = tutorial_panel(True), tutorial_panel(False)
    def grab(x, y):
        return (left, 0, 0) if x < 640 else (right, 640, 0)
    tracker = Tracker(rec, grab, lambda a, b: a != b)
    for t in range(0, rec.duration, 40):
        ratio = min(max((t-1360)/520, 0), 1)
        tracker.sample(t, round(554 + 620*ratio), round(267 - 87*ratio))
    if prepared:
        rec.words = [Word(0, 340, "把"), Word(340, 660, "这个"), Word(660, 1320, "按钮"),
                     Word(1320, 2140, "移到"), Word(2140, 2500, "这里，"), Word(3080, 4500, "颜色保持不变。")]
        rec.shots[0].label, rec.shots[1].label = "发布文章", "「分享」右侧"
        arc = [(160+20*i, round(487+113*cos(i*pi/24)), round(258+48*sin(i*pi/24))) for i in range(49)]
        click = [(2280, 1174, 180), (2410, 1174, 180)]
        rec.actions = [Action("circle", arc, True), Action("click", click)]
        rec.trace = arc + [p for p in rec.trace if p[0] > arc[-1][0]]
        for shot, act in zip(rec.shots, rec.actions):
            shot.action = act
            shot.x, shot.y = act.target
            shot.start, shot.end = act.start, act.end
            shot.pin = shot.at = (act.start + act.end)//2
    return rec


def arrow_path(base, tip, size):
    """An open arrowhead with its apex at the exact release coordinate."""
    path = QPainterPath()
    delta = base - tip
    distance = hypot(delta.x(), delta.y())
    if distance < size*.55:
        path.addEllipse(tip, size*.55, size*.55)
        return path
    arm = delta * min(.45, size/distance)
    side = QPointF(-arm.y(), arm.x())*.52
    path.moveTo(base)
    path.lineTo(tip)
    path.moveTo(tip+arm+side)
    path.lineTo(tip)
    path.lineTo(tip+arm-side)
    return path


def smooth(coords, passes=2, keep=False):
    """Relax the pixel steps of a hand-drawn stroke. Both ends stay where they were."""
    points = list(coords[:1])
    for pt in coords[1:]:
        if keep or (pt-points[-1]).manhattanLength() >= 2.5:
            points.append(pt)
    if coords and points[-1] != coords[-1]:
        points.append(coords[-1])
    for _ in range(passes):
        points = [*points[:1], *((a+b*2+c)/4 for a, b, c in zip(points, points[1:], points[2:])), *points[1:][-1:]]
    return points


def knots(points):
    """Bezier controls of a curve that passes through every point."""
    last = len(points)-1
    for i in range(last):
        a, b, c, d = (points[max(0, min(last, i+k))] for k in (-1, 0, 1, 2))
        yield b, b+(c-a)/6, c-(d-b)/6, c


def stroke_path(coords):
    path = QPainterPath()
    if coords:
        path.moveTo(coords[0])
        for _, a, b, end in knots(smooth(coords)):
            path.cubicTo(a, b, end)
    return path


def spline(points, values, steps=4):
    """Sample the same curve, carrying one value along it."""
    result, carried = [points[0]], [values[0]]
    for i, (a, b, c, d) in enumerate(knots(points)):
        for k in range(1, steps+1):
            t = k/steps
            s = 1-t
            result.append(a*s**3+b*(3*s*s*t)+c*(3*s*t*t)+d*t**3)
            carried.append(values[i]*s+values[i+1]*t)
    return result, carried


def arrow_badge(base, tip, radius, bounds):
    """Label the tail so the text or small control at the tip stays visible."""
    delta = base-tip
    length = hypot(delta.x(), delta.y())
    if length < 1:
        delta, length = QPointF(1, -1), 2**.5
    pos = tip+delta*(max(length+REACH*radius, 2.5*radius)/length)
    r = bounds.adjusted(radius+2, radius+2, -radius-2, -radius-2)
    pos = QPointF(max(r.left(), min(pos.x(), r.right())), max(r.top(), min(pos.y(), r.bottom())))
    if (pos-tip).manhattanLength() < 2*radius:
        pos = tip+QPointF(2*radius if tip.x() < r.center().x() else -2*radius,
                          2*radius if tip.y() < r.center().y() else -2*radius)
    return pos


def letter(p, key, center, r, toward=QPointF(-1, -1), casing=0., edge="#FFFFFF"):
    """The mark itself. Its tip touches the thing, its letter matches the sentence."""
    body = pin(center, r, toward)
    if casing:
        p.strokePath(body, QPen(QColor(edge), casing*2, *ROUND))
    p.setPen(Qt.PenStyle.NoPen)
    p.fillPath(body, QColor(ACCENT))
    p.setPen(QColor("#FFFFFF"))
    p.setFont(font(max(1, round(r*(1.2 if len(key) < 2 else .92))), HEAVY))
    p.drawText(QRectF(center.x()-1.5*r, center.y()-r*1.03, 3*r, 2*r), CENTER, key)


def marked(shot, key, until=None):
    """Point at the target from outside, so the thing being discussed stays visible."""
    if shot.whole_window:
        # The whole image is the subject. Keep both the pointer trace and
        # the letter off the pixels the user is discussing.
        src = shot.image
        scale = max(1., src.width()/1300)
        band = round(46*scale)
        image = QImage(src.width(), src.height()+band, QImage.Format.Format_RGB32)
        image.fill(QColor("#EDF0EE"))
        with QPainter(image) as p:
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.drawImage(0, band, src)
            letter(p, key, QPointF(26, 23)*scale, 15*scale)
            write(p, shot.action.title, round(54*scale), 0, src.width(), band, round(19*scale),
                  INK, True, Qt.AlignmentFlag.AlignVCenter)
        return image
    im = shot.image.copy()
    x, y = shot.local
    act = shot.action
    if shot.annotated:
        # Older exports only have annotated stills. Keep the original stroke
        # and cover its existing label with the new key at the identical spot.
        until = None
    if act and until is not None and until < act.start:
        return im
    with QPainter(im) as p:
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        scale = max(1., im.width()/740, im.height()/450)
        d = int(19*scale)
        spot = QPointF(x, y)
        coords, arrow = (), ()
        if act and act.kind != "click":
            coords, arrow = act.drawing(until)
            offset = QPointF(shot.left, shot.top)
            coords = [QPointF(*xy)-offset for xy in coords]
            if arrow:
                base, tip = (QPointF(*xy)-offset for xy in arrow)
                delta = base-tip
                length = hypot(delta.x(), delta.y())
                if length > 140*scale and (not coords or act.context is not None):
                    base = tip+delta*(140*scale/length)
            if not shot.annotated:
                paths = [(stroke_path(coords), 5*scale)]
                if arrow:
                    paths.append((arrow_path(base, tip, 16*scale), 3*scale))
                for extra, color in ((3*scale, "#F2FFFFFF"), (0, ACCENT)):
                    for path, width in paths:
                        p.strokePath(path, QPen(QColor(color), width+extra, *ROUND))
        else:
            # A click is an exact point. Ring it and leave the middle open.
            p.setBrush(Qt.BrushStyle.NoBrush)
            for width, color in ((7.5, "#F2FFFFFF"), (4, ACCENT)):
                p.setPen(QPen(QColor(color), width*scale))
                p.drawEllipse(spot, 19*scale, 19*scale)
            if act:
                p.setPen(QPen(QColor("#FFFFFF"), 1.5*scale))
                p.setBrush(QColor(ACCENT))
                p.drawEllipse(spot, 5*scale, 5*scale)
        if shot.annotated:
            # Older labels are discs at a fixed offset from the stroke.
            if arrow:
                center = arrow_badge(base, tip, d, im.rect())
            else:
                x, y = (coords[-1].x(), coords[-1].y()) if coords else (x, y)
                center = QPointF(x+(d+12 if x < im.width()-3*d else -d-12), y+(-d-12 if y > d*3 else d+12))
            box(p, center.x()-d-1, center.y()-d-1, 2*d+2, 2*d+2, ACCENT, d+1, "#FFFFFF")
            write(p, key, round(center.x())-d, round(center.y())-d-1, d*2, d*2, int(d*1.1), "#FFFFFF", True)
            return im
        if not key:
            return im
        if arrow:
            anchor, center = base, arrow_badge(base, tip, d, im.rect())
        elif coords:
            anchor = coords[-1]
            center = pin_spot(anchor, stroke_path(coords).boundingRect().center(), d, im.rect())
        else:
            anchor = spot+UP_RIGHT*19*scale
            center = pin_spot(anchor, spot, d, im.rect())
        letter(p, key, center, d, anchor-center, 1.8*scale)
    return im


def sequence_frame(shot, key, index):
    """Show the annotation once. The other panels keep the detail unobscured."""
    seq = shot.motion
    image = seq.frames[index][1]
    if index == seq.anchor:
        return marked(shot, key).copy(*seq.offset, image.width(), image.height())
    return image


def sequence_layout(seq, width):
    n = len(seq.frames)
    cols = 2 if n == 4 and width < 1800 else n
    cell = (width - (cols-1)*12) // cols
    source = seq.frames[0][1]
    size = source.size().scaled(cell, 340, Qt.AspectRatioMode.KeepAspectRatio)
    return cols, cell, size, (size.height()+40)*(n//cols)


def sequence_image(shot, key, width=1316):
    seq = shot.motion
    cols, cell, size, height = sequence_layout(seq, width)
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("#FFFFFF"))
    with QPainter(image) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        for i, (at, _) in enumerate(seq.frames):
            x = i % cols * (cell+12)
            y = i // cols * (size.height()+40)
            anchor = i == seq.anchor
            dt = at - seq.frames[0][0]
            label = f"{dt/1000:.2f} 秒" + ("   ·   标记" if anchor else "")
            box(p, x, y+3, cell, 31, "#FCE1D9" if anchor else "#EDF0EE", 8)
            write(p, label, x, y+2, cell, 31, 18, "#BE3A1D" if anchor else INK, True)
            dest = QRect(x+(cell-size.width())//2, y+38, size.width(), size.height())
            p.drawImage(dest, sequence_frame(shot, key, i))
    return image


def board(text, refs, rec):
    """Pass None for the single visual attachment that accompanies editable text."""
    if text is None and len(refs) == 1 and refs[0].index is not None:
        shot = rec.shots[refs[0].index]
        if not shot.motion:
            return marked(shot, refs[0].key)
    columns = 1 if len(refs) <= 1 else 2 if len(refs) <= 8 else 3 if len(refs) <= 16 else 4
    if any(r.index is not None and rec.shots[r.index].motion for r in refs):
        columns = max(2, columns)
    width = columns * 676 + 36
    head = (compact_markers(text) or "请看图中标记的位置。") if text is not None else ""
    size = 31
    metrics = QFontMetrics(font(size, True))
    if "\n" not in head and metrics.horizontalAdvance(head) < (width-80)*1.2:
        while size > 26 and metrics.horizontalAdvance(head) >= width-80:
            size -= 1
            metrics = QFontMetrics(font(size, True))
    title_height = metrics.boundingRect(QRect(0, 0, width-80, 100000), WRAP, head).height() + 22
    top = 36 + title_height if head else 26
    # A sequence owns one full row. All other cards keep their original size.
    cards = []
    col, y = 0, top
    for ref in refs:
        seq = rec.shots[ref.index].motion if ref.index is not None else None
        if seq:
            if col:
                y, col = y+438, 0
            h = 76 + sequence_layout(seq, width-92)[3]
            cards.append((30, y, width-60, h))
            y += h+22
        else:
            cards.append((30+col*676, y, 652, 416))
            col += 1
            if col == columns:
                y, col = y+438, 0
    height = y + (438 if col else 0) + 26
    if height > 24000:
        raise ValueError("内容太长，请减少指向数量或复制文字。")
    im = QImage(width, height, QImage.Format.Format_RGB32)
    im.fill(QColor("#E9EDEB"))
    with QPainter(im) as p:
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        if head:
            write(p, head, 40, 31, width-80, title_height, size, INK, True, WRAP)
        for ref, (x, y, w, h) in zip(refs, cards):
            box(p, x, y, w, h, "#FFFFFF", 18)
            letter(p, ref.key, QPointF(x+36, y+31), 16)
            label = caption(ref)
            if len(ref.members) > 1:
                begin, end = rec.shots[ref.members[0]].start, rec.shots[ref.members[-1]].end
                label = f"{ref.action_label}   {begin/1000:.1f} – {end/1000:.1f} 秒"
                if ref.label.strip():
                    label += f"   ·   {ref.label.strip()}"
            seq = rec.shots[ref.index].motion if ref.index is not None else None
            if seq:
                if not ref.label.strip() and len(ref.members) <= 1:
                    label = ref.action_label
                label = f"连拍 {len(seq.frames)} 帧" + (f"   ·   {label}" if label else "")
            label = QFontMetrics(font(22, True)).elidedText(label, Qt.TextElideMode.ElideRight, w-102)
            write(p, label, x+68, y+6, w-87, 49, 22, INK, True, Qt.AlignmentFlag.AlignVCenter)
            if ref.index is not None:
                shot = rec.shots[ref.index]
                if seq:
                    p.drawImage(x+16, y+61, sequence_image(shot, ref.key, w-32))
                    continue
                pic = shot.image if shot.whole_window else marked(shot, ref.key)
                pic = pic.scaled(640, 340, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                p.drawImage(x+(652-pic.width())//2, y+61+(340-pic.height())//2, pic)
            else:
                write(p, "未关联截图", x, y+61, 652, 340, 24, "#61706A")
    return im


def export(parent, rec, text, refs):
    path = Path(parent) / datetime.now().strftime("PointCue-%Y%m%d-%H%M%S-%f")
    path.mkdir()
    (path / "prompt.txt").write_text(prompt(text, refs), encoding="utf-8")
    if not board(text, refs, rec).save(str(path / "context.png")):
        raise OSError("无法保存图文。")
    with wave.open(str(path / "voice.wav"), "wb") as f:
        f.setparams((1, 2, rec.rate, 0, "NONE", "not compressed"))
        f.writeframes(rec.audio)
    data = {"version": 3, "time_unit": "ms", "example": rec.example,
            "duration": rec.duration, "text": text, "words": [asdict(w) for w in rec.words],
            "cursor_t_x_y": rec.trace, "references": [],
            "actions": [dict(kind=a.kind, start=a.start, end=a.end, alt=a.alt, transit=a.transit,
                             button=None if a.kind in ("loop", "window") and not a.alt else
                             "right" if a.arrow_at == 0 else "left",
                             path_t_x_y=a.points)
                        for a in rec.actions]}
    for entry, action in zip(data["actions"], rec.actions):
        if action.arrow_at is not None:
            entry["arrow_at"] = action.arrow_at
        if action.context is not None:
            entry["context_action_index"] = rec.actions.index(action.context)
        if action.outline_count is not None:
            entry["outline_count"] = action.outline_count
        if action.tail is not None:
            entry["arrow_tail_xy"] = action.tail
    for ref in refs:
        entry = asdict(ref)
        entry["action_indices"] = [rec.actions.index(rec.shots[i].action) for i in ref.members
                                   if rec.shots[i].action is not None]
        if ref.index is not None:
            shot = rec.shots[ref.index]
            name = ref.key + ".png"
            if not marked(shot, ref.key).save(str(path / name)):
                raise OSError(f"无法保存 {name}")
            entry["frame"] = dict(file=name, at=shot.at, start=shot.start, end=shot.end,
                                  pin=shot.pin, screen_xy=[shot.x, shot.y],
                                  pixel_xy=None if shot.whole_window else shot.local)
            if shot.whole_window:
                entry["frame"]["window_xywh"] = [shot.left, shot.top, shot.image.width(), shot.image.height()]
            if shot.motion:
                seq = shot.motion
                im = seq.frames[0][1]
                entry["frame"]["sequence"] = dict(times_ms=[t for t, _ in seq.frames],
                    anchor_index=seq.anchor, crop_xywh=[*seq.offset, im.width(), im.height()])
            if shot.action:
                entry["frame"]["action_index"] = rec.actions.index(shot.action)
        data["references"].append(entry)
    (path / "session.json").write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    return path
