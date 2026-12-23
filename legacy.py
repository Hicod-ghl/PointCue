"""Reconstruct the v2 PointCue export from its own local files. Never overwrite it."""

import json
from pathlib import Path
import wave

from PySide6.QtGui import QImage

from timeline import Action, Recording, Shot, Word


def read_v2(folder):
    folder = Path(folder).resolve(strict=True)
    if folder.is_file():
        folder = folder.parent
    data = json.loads((folder / "session.json").read_text(encoding="utf-8"))
    if data.get("version") != 2:
        raise ValueError("重新合并需要含有原始单张截图的第二版录制。")
    rec = Recording(example=data.get("example", False))
    with wave.open(str(folder / "voice.wav"), "rb") as f:
        if f.getnchannels() != 1 or f.getsampwidth() != 2:
            raise ValueError("不支持该录音格式。")
        rec.rate = f.getframerate()
        rec.audio = f.readframes(f.getnframes())
    rec.trace = [tuple(p) for p in data["cursor_t_x_y"]]
    rec.words = [Word(**w) for w in data["words"]]
    rec.actions = [Action(a["kind"], [tuple(p) for p in a["path_t_x_y"]], a["alt"])
                   for a in data["actions"]]
    # v2 put references in speech order, followed by unspoken marks. Restore
    # chronological order from the actual source shots, never the A–Z labels.
    frames = {}
    for ref in data["references"]:
        if "frame" not in ref or ref["index"] in frames:
            continue
        f = ref["frame"]
        path = (folder / f["file"]).resolve(strict=True)
        if path.parent != folder or path.suffix.lower() != ".png":
            raise ValueError("录制中的截图路径无效。")
        image = QImage(str(path))
        if image.isNull():
            raise ValueError(f"无法读取截图 {path.name}")
        x, y = f["screen_xy"]
        u, v = f["pixel_xy"]
        action = rec.actions[f["action_index"]] if "action_index" in f else None
        frames[ref["index"]] = Shot(f["start"], f["end"], f["at"], x, y, x-u, y-v,
                                    image, f["pin"], ref["label"], action, annotated=True)
    rec.shots = [frames[i] for i in sorted(frames)]
    return rec
