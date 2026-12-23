"""No microphone, clipboard writes or desktop pixels are used by these tests."""

import json
import math
from math import cos, sin, tau
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic, sleep
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QRegion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit, QTextEdit
import numpy as np
import sounddevice as sd
import win32api
import win32gui

import capture
import floating
import window_cue
from window_cue import WindowArea, covers_window
from main import Window
from legacy import read_v2
from insertion import Editor, Focus, Inserter, as_mime, parts, paste_once
from qwen_local import align_chars
from recognition import LocalModels, near_text, phrase_end
from timeline import Action, Recording, Shot, Tracker, Word, align, classify, free_loop, merge_refs, prompt, split_ref, targets
from visuals import board, demo, export, marked, sequence_frame, sequence_image
from widgets import STYLE


app = QApplication.instance() or QApplication([])
app.setStyle("Fusion")
app.setStyleSheet(STYLE)


def ring(t, x=250, y=160, w=140, h=110, kind="loop", turns=1):
    n = 24*turns
    return Action(kind, [(t+i*16, x+round(w*cos(tau*i/24)/2), y+round(h*sin(tau*i/24)/2))
                         for i in range(n+1)], kind == "circle")


def slider_paths():
    # Reconstructed from the two comparison handles. H makes several passes,
    # K encloses enough area on the return pass to fool the oval detector.
    for start, path in [
        (200, [(35, 4), (183, 19), (326, 12), (194, 29), (17, 23), (230, 34),
               (390, 30), (218, 36), (0, 3), (126, 4), (308, 16), (167, 17), (32, 2)]),
        (1700, [(76, 2), (117, 2), (204, 4), (301, 11), (400, 19), (423, 21),
                (375, 32), (261, 31), (153, 22), (62, 19), (30, 16), (0, 15)]),
    ]:
        yield [(start + i*45, 110+x, 145+y) for i, (x, y) in enumerate(path)]


def repetitions():
    rec = Recording(words=[Word(50, 210, "这里"), Word(450, 680, "这里"), Word(1460, 1520, "那边")])
    source = demo().shots[0].image
    tr = Tracker(rec, None, None)
    for act in (ring(0), ring(410, 254, 151), ring(825, 244, 164), ring(1300, 474, 188)):
        tr.action(act, (source, 0, 0))
    return rec


class GroupTests(unittest.TestCase):
    def test_pen_keeps_the_completed_circle_if_hand_moves_inward_before_right(self):
        loop = ring(0, x=450, y=230, w=400, h=240, kind="circle").points
        raw = loop+[(480, 540, 222), (500, 460, 223), (580, 415, 222)]
        act = classify(raw, True, len(raw)-2)
        self.assertEqual(act.kind, "circle_arrow")
        self.assertEqual(act.points, raw)
        self.assertEqual(act.drawing()[0], [p[1:] for p in loop])
        self.assertEqual(act.drawing()[1], ((650, 230), (415, 222)))
        self.assertEqual(classify(loop[:5], True).kind, "ink")
        self.assertEqual(classify(loop[:5], True, 3).kind, "arrow")
        self.assertFalse(free_loop(loop[:-5]))
        self.assertEqual(classify(loop[:-5], True).kind, "circle")

    def test_refinement_needs_same_scene_time_and_actual_circle_interior(self):
        source = demo().shots[0].image
        changed = source.copy()
        changed.fill(0xff111111)
        for reason, endpoint, ms, frame in (
            ("outside oval", (316, 210), 900, source),
            ("late", (251, 160), 6100, source),
            ("new scene", (251, 160), 900, changed),
            ("intervening click", (251, 160), 900, source),
        ):
            cap = capture.Capture()
            cap.tracker.action(ring(0, kind="circle"), (source, 0, 0))
            if reason == "intervening click":
                cap.tracker.action(Action("click", [(460, 10, 50)]), (source, 0, 0))
            with self.subTest(reason=reason), patch.object(capture, "grab", return_value=(frame, 0, 0)):
                act = classify([(ms, *endpoint), (ms+52, *endpoint)], True, 0)
                shot = cap.add_action(act)
                self.assertIsNone(act.context)
                self.assertEqual(act.kind, "arrow")
                self.assertTrue(shot.explicit)
                self.assertIsNotNone(act.tail)
                self.assertEqual(shot.local, endpoint)

    def test_long_arrow_frames_and_labels_the_tip(self):
        cap = capture.Capture()
        image = demo().shots[0].image
        raw = [(0, 2498, 165), (500, 1800, 194), (900, 320, 170)]
        act = classify(raw, True, 0)
        with patch.object(capture, "grab", return_value=(image, 0, 0)) as grab:
            shot = cap.add_action(act)
        grab.assert_called_once_with(320, 170)
        self.assertEqual(shot.local, (320, 170))
        self.assertEqual(act.points, raw)
        output = marked(shot, "A")
        self.assertEqual(output.copy(510, 0, 130, 340), image.copy(510, 0, 130, 340))
        self.assertNotEqual(output.pixelColor(320, 170), image.pixelColor(320, 170))

    def test_arrow_uses_release_for_target_and_discards_aiming_detour(self):
        raw = [(5, 15, 20), (65, 90, 40), (110, 990, 910), (205, 255, 126)]
        act = classify(raw, True, 1)
        self.assertEqual(act.kind, "arrow")
        self.assertEqual(act.points, raw)
        self.assertEqual(act.target, (255, 126))
        self.assertEqual(act.bounds, (15, 20, 255, 126))
        self.assertEqual(act.drawing(50), ([(15, 20)], ()))
        self.assertEqual(act.drawing(110), ([], ((15, 20), (990, 910))))
        self.assertEqual(act.drawing(), ([], ((15, 20), (255, 126))))
        self.assertEqual(classify([(0, 90, 40)]*3, True, 1).kind, "arrow")
        self.assertEqual(classify(raw, False, 1).kind, "drag")

    def test_circle_and_arrow_share_one_reference_and_replay_in_order(self):
        rec = Recording(words=[Word(50, 210, "这里"), Word(475, 620, "这个按钮")])
        arc = ring(0, kind="circle").points
        raw = arc + [(385, 320, 160), (410, 610, 10), (630, 242, 145)]
        act = classify(raw, True, len(arc))
        source = demo().shots[0].image
        shot = Tracker(rec, None, None).action(act, (source, 0, 0))
        self.assertEqual(act.kind, "circle_arrow")
        self.assertEqual(shot.local, (242, 145))
        self.assertEqual(shot.pin, 630)
        self.assertEqual(act.bounds, (180, 105, 320, 215))
        self.assertFalse(act.drawing(300)[1])
        self.assertEqual(act.drawing()[1], ((320, 160), (242, 145)))
        self.assertEqual(marked(shot, "A", -1), source)
        self.assertNotEqual(marked(shot, "A", 300), marked(shot, "A"))
        self.assertEqual(marked(shot, "A").pixelColor(610, 10), source.pixelColor(610, 10))
        text, refs = align(rec)
        self.assertEqual(len(refs), 1)
        self.assertEqual(len(refs[0].mention_times), 2)
        self.assertEqual(parts(text, refs, rec)[0], "这里【A】这个按钮")
        with tempfile.TemporaryDirectory() as dest:
            folder = export(dest, rec, text, refs)
            data = json.loads((folder / "session.json").read_text(encoding="utf-8"))
            self.assertEqual(data["actions"][0]["arrow_at"], len(arc))
            self.assertEqual(data["references"][0]["frame"]["pixel_xy"], [242, 145])
            self.assertEqual(len(data["actions"][0]["path_t_x_y"]), len(raw))

    def test_repeated_mentions_share_a_target_and_keep_raw_strokes(self):
        rec = repetitions()
        text, refs = align(rec)
        self.assertEqual(text, "这里【A】这里【A】那边【B】")
        self.assertEqual([r.members for r in refs], [[0, 1, 2], [3]])
        self.assertEqual(refs[0].mention_times, [130, 565])
        self.assertEqual(refs[0].action_label, "圈画 3 次")
        self.assertEqual((len(rec.shots), len(rec.actions)), (4, 4))
        self.assertEqual(ring(0, kind="circle", turns=3).circles, 3)

    def test_time_scene_click_and_pin_are_boundaries(self):
        rec = repetitions()
        rec.shots[1].image = rec.shots[1].image.copy()
        rec.shots[1].image.fill(0xFF000000)
        self.assertEqual(len(targets(rec.shots)), 4)
        rec = Recording()
        tr = Tracker(rec, None, None)
        for act in [ring(0), ring(2240), Action("click", [(2700, 250, 160), (2750, 250, 160)]), ring(2800)]:
            tr.action(act, (None, 0, 0))
        self.assertEqual(len(align(rec)[1]), 4)
        rec.shots.insert(1, Shot(390, 390, 390, 250, 160, 0, 0, None, pin=390))
        rec.shots[2].start = 410
        self.assertEqual(len(targets(rec.shots)), 5)

    def test_horizontal_travel_is_retained_but_not_an_automatic_card(self):
        rec = repetitions()
        tr = Tracker(rec, None, None)
        act = Action("loop", [(1700, 551, 152), (1890, 61, 130), (2140, 466, 165)])
        tr.action(act, (None, 0, 0))
        self.assertTrue(act.transit)
        self.assertEqual((len(rec.actions), len(align(rec)[1])), (5, 2))
        self.assertFalse(ring(2600, w=590, h=50, kind="circle").transit)

    def test_slider_motion_does_not_reassign_speech_to_nearby_arrows(self):
        h, k = slider_paths()
        rec = Recording(words=[Word(40, 130, "这块"), Word(295, 460, "地方，这块地方"),
                               Word(1500, 1630, "这里"), Word(1800, 1920, "，这里也是")])
        tracker = Tracker(rec, None, None)
        # Also accept old recordings in which the return was classified as a circle.
        for path, kind in [(h, "drag"), (k, "circle")]:
            t = path[0][0]
            tracker.action(Action("arrow", [(t-170, 85, 120), (t-45, 230, 155)], True, 0), (None, 0, 0))
            tracker.action(Action(kind, path), (None, 0, 0))
        text, refs = align(rec)
        self.assertEqual(text, "这块【A】地方，这块地方这里【B】，这里也是")
        self.assertEqual([r.members for r in refs], [[0], [2]])

    def test_slider_filter_keeps_explicit_strokes_and_ordinary_drags(self):
        h, k = slider_paths()
        self.assertEqual(classify(k, True).kind, "circle")
        for act in (classify(h, True), classify(k, True), classify(k, True, 0),
                    classify(ring(0).points, False),
                    classify([(0, 5, 5), (100, 120, 7), (200, 310, 8)], False)):
            self.assertFalse(act.transit)

    def test_split_and_merge_keep_edited_words_and_relink_each_occurrence(self):
        rec = repetitions()
        text, refs = align(rec)
        text = split_ref("改一下" + text, refs, rec.shots, refs[0])
        self.assertEqual(text, "改一下这里【A】这里【B】那边【D】")
        text = merge_refs(text, refs, rec.shots, refs[0], refs[1])
        self.assertEqual(text, "改一下这里【A】这里【A】那边【C】")
        self.assertEqual(refs[0].index, 1)

    def test_export_contains_all_members_and_single_representative(self):
        rec = repetitions()
        text, refs = align(rec)
        with tempfile.TemporaryDirectory() as dest:
            folder = export(dest, rec, text, refs)
            data = json.loads((folder / "session.json").read_text(encoding="utf-8"))
            self.assertEqual(data["references"][0]["action_indices"], [0, 1, 2])
            self.assertEqual(len(data["actions"]), 4)
            self.assertFalse((folder / "C.png").exists())

    def test_v2_import_uses_shot_order_and_preserves_input(self):
        rec = repetitions()
        text, refs = align(rec)
        text = split_ref(text, refs, rec.shots, refs[0])
        with tempfile.TemporaryDirectory() as dest:
            folder = export(dest, rec, text, refs)
            path = folder / "session.json"
            data = json.loads(path.read_text(encoding="utf-8"))
            data["version"] = 2
            data["references"].reverse()
            path.write_text(json.dumps(data), encoding="utf-8")
            before = path.read_bytes()
            loaded = read_v2(folder)
            self.assertEqual(len(align(loaded)[1]), 2)
            self.assertEqual(before, path.read_bytes())


class DeliveryTests(unittest.TestCase):
    def test_repeated_cues_in_one_sentence_keep_the_words_and_one_marker(self):
        rec = repetitions()
        _, refs = align(rec)
        spoken = "看这里【A】，看这里【A】，右下角这个【A】。"
        expected = "看这里【A】，看这里，右下角这个。"
        self.assertEqual(parts(spoken, refs, rec)[0], expected)
        self.assertEqual(prompt(spoken, refs).splitlines()[0], expected)
        self.assertEqual(board(spoken, refs, rec), board(expected, refs, rec))
        revisit = "这个【A】移到这里【B】，再看这里【A】。还有这里【A】"
        self.assertEqual(parts(revisit, refs, rec)[0], revisit)
        self.assertEqual(refs[0].mention_times, [130, 565])

    def test_text_and_one_board_even_for_many_targets(self):
        rec = repetitions()
        text, refs = align(rec)
        payload = parts(text, refs, rec)
        self.assertEqual(len(payload), 2)
        self.assertEqual(payload[0], "这里【A】这里那边【B】")
        self.assertEqual(as_mime(payload[0]).formats(), ["text/plain"])
        picture = payload[1]
        data = as_mime(picture)
        self.assertTrue(data.hasImage())
        self.assertFalse(data.hasText())
        self.assertTrue(data.data("image/png").startsWith(b"\x89PNG"))
        self.assertGreater(picture.width(), sum(rec.shots[r.index].image.width() for r in refs))
        self.assertEqual(picture, parts("另一段指令", refs, rec)[1])
        self.assertLess(picture.height(), board(text, refs, rec).height())
        self.assertEqual(parts("", refs, rec), [picture])
        self.assertEqual(parts("一个", refs[:1], rec)[1].size(), rec.shots[0].image.size())
        self.assertEqual(parts("纯文字", [], rec), ["纯文字"])

    def test_editor_caret_and_focus_change(self):
        # A private in-process clipboard and editor, never the real foreground window.
        target = Editor(41, 42, (7, 44))
        other = Editor(41, 42, (7, 45))
        editor = QTextEdit()
        editor.setPlainText("前后")
        cursor = editor.textCursor()
        cursor.setPosition(1)
        editor.setTextCursor(cursor)
        insert = Inserter()
        states = []
        insert.finished.connect(lambda ok, sent: states.append((ok, sent)))
        rec = repetitions()
        text, refs = align(rec)
        payload = parts(text, refs, rec)
        with patch.object(QApplication, "clipboard") as system, \
             patch.object(insert.focus, "current", return_value=target) as focused, \
             patch("insertion.keys_held", return_value=False), \
             patch("insertion.paste_once") as paste:
            clip = system.return_value
            clip.ownsClipboard.return_value = True
            def receive():
                data = clip.setMimeData.call_args.args[0]
                if data.hasText():
                    editor.insertPlainText(data.text())
                else:
                    editor.textCursor().insertImage(data.imageData())
                return True
            paste.side_effect = receive
            insert.begin(target, payload)
            self.assertEqual(editor.toPlainText(), "前这里【A】这里那边【B】后")
            focused.return_value = other
            insert.advance()
            self.assertFalse(insert.active)
            self.assertEqual(paste.call_count, 1)
            self.assertEqual(states, [(False, 1)])
            insert.resume(other)
            insert.advance()
            insert.advance()
            self.assertEqual(editor.toPlainText(), "前这里【A】这里那边【B】\ufffc后")
            self.assertEqual(states[-1], (True, 2))

    def test_no_target_and_busy_keys_never_paste(self):
        insert = Inserter()
        target = Editor(35, 40, (45,))
        with patch("insertion.paste_once") as paste, patch.object(QApplication, "clipboard") as system, \
             patch.object(insert.focus, "current", return_value=target), \
             patch("insertion.keys_held", return_value=True):
            insert.begin(None, ["test"])
            self.assertFalse(insert.active)
            insert.resume(target)
            self.assertTrue(insert.active)
            insert.clear()
            paste.assert_not_called()
            system.assert_not_called()

    def test_plain_editor_pastes_only_clean_text_at_caret(self):
        target = Editor(41, 42, (7, 46), text_only=True)
        rec = repetitions()
        text, refs = align(rec)
        payload = parts(text, refs, rec)
        editor = QPlainTextEdit("前后")
        cursor = editor.textCursor()
        cursor.setPosition(1)
        editor.setTextCursor(cursor)
        insert = Inserter()
        states = []
        insert.finished.connect(lambda ok, sent: states.append((ok, sent)))
        with patch.object(QApplication, "clipboard") as system, \
             patch.object(insert.focus, "current", return_value=target), \
             patch("insertion.keys_held", return_value=False), \
             patch("insertion.paste_once") as paste:
            clip = system.return_value
            clip.ownsClipboard.return_value = True
            def receive():
                data = clip.setMimeData.call_args.args[0]
                self.assertTrue(data.hasText())
                self.assertFalse(data.hasImage())
                editor.insertFromMimeData(data)
                return True
            paste.side_effect = receive
            insert.begin(target, payload)
            insert.advance()
            self.assertEqual(editor.toPlainText(), "前这里这里那边后")
            self.assertEqual(states, [(True, 1)])
            self.assertFalse(insert.pending)
            self.assertTrue(insert.dropped)
            self.assertEqual(len(payload), 2)
            paste.assert_called_once()
            clip.setMimeData.assert_called_once()

    def test_rich_editor_accepts_one_inline_picture_without_extra_text(self):
        image = demo().shots[0].image
        mime = as_mime(image, inline_image=True)
        self.assertTrue(mime.hasImage())
        self.assertFalse(mime.hasText())
        rich = QTextEdit()
        rich.insertPlainText("文字")
        self.assertTrue(rich.canInsertFromMimeData(mime))
        rich.insertFromMimeData(mime)
        self.assertEqual(rich.toPlainText(), "文字\ufffc")
        self.assertFalse(QPlainTextEdit().canInsertFromMimeData(mime))

    def test_image_only_waits_for_an_image_editor(self):
        rec = repetitions()
        _, refs = align(rec)
        payload = parts("", refs, rec)
        plain = Editor(10, 11, (10,), True)
        rich = Editor(10, 11, (11,))
        insert = Inserter()
        with patch.object(QApplication, "clipboard") as system, \
             patch.object(insert.focus, "current", return_value=plain) as focused, \
             patch("insertion.keys_held", return_value=False), \
             patch("insertion.paste_once", return_value=True) as paste:
            insert.begin(plain, payload)
            self.assertTrue(insert.needs_image_editor)
            self.assertEqual(insert.pending, payload)
            paste.assert_not_called()
            system.assert_not_called()
            focused.return_value = rich
            insert.resume(rich)
            insert.advance()
            paste.assert_called_once()
            self.assertFalse(insert.needs_image_editor)
            self.assertFalse(insert.pending)

    def test_held_alt_does_not_lose_target_and_changed_clipboard_stops_picture(self):
        target = Editor(41, 42, (7, 48))
        insert = Inserter()
        rec = repetitions()
        with patch.object(QApplication, "clipboard") as system, \
             patch.object(insert.focus, "current", return_value=target) as focused, \
             patch("insertion.keys_held", return_value=True) as keys, \
             patch("insertion.paste_once", return_value=True) as paste:
            insert.begin(target, parts(*align(rec), rec))
            focused.assert_not_called()
            self.assertTrue(insert.active)
            keys.return_value = False
            system.return_value.ownsClipboard.return_value = True
            insert.advance()
            system.return_value.ownsClipboard.return_value = False
            insert.advance()
            paste.assert_called_once()
            self.assertEqual(len(insert.pending), 1)
            self.assertFalse(insert.active)

    def test_password_fields_are_skipped(self):
        focus = Focus()
        focus.automation = SimpleNamespace(GetFocusedElement=lambda:
            SimpleNamespace(CurrentProcessId=30, CurrentIsPassword=True))
        with patch("insertion.win32gui.GetForegroundWindow", return_value=42), \
             patch("insertion.win32process.GetWindowThreadProcessId", return_value=(30, 30)):
            self.assertIsNone(focus.current())

    def test_qq_group_and_t3_textbox_use_the_focused_composer(self):
        import comtypes.client
        api = comtypes.client.GetModule("UIAutomationCore.dll")
        focus = Focus()
        focus.api = api
        props = {api.UIA_LegacyIAccessibleStatePropertyId: 1048580,
                 api.UIA_IsTextEditPatternAvailablePropertyId: True}
        control = SimpleNamespace(CurrentProcessId=30, CurrentIsPassword=False,
            CurrentHasKeyboardFocus=True, CurrentIsEnabled=True, CurrentNativeWindowHandle=None,
            CurrentFrameworkId="Chrome", GetRuntimeId=lambda: (1, 2),
            GetCurrentPropertyValue=lambda key: props.get(key, 0))
        focus.automation = SimpleNamespace(GetFocusedElement=lambda: control)
        with patch("insertion.native_editor", return_value=None), \
             patch.object(focus, "_text_state", return_value=(False, False)) as state:
            for kind, role, name, value in [
                (api.UIA_GroupControlTypeId, "group", "ProseMirror ExEditor-qq-msg-editor is-empty", False),
                (api.UIA_EditControlTypeId, "textbox", "tiptap ProseMirror composer-tiptap", True),
                (api.UIA_ComboBoxControlTypeId, "combobox", "max-h-[300px] rounded-md cursor-text", True),
            ]:
                control.CurrentControlType = kind
                control.CurrentAriaRole = role
                control.CurrentClassName = name
                props[api.UIA_IsValuePatternAvailablePropertyId] = value
                props[api.UIA_ValueIsReadOnlyPropertyId] = not value
                self.assertEqual(focus._editor(42, 30, 42), Editor(42, 30, (1, 2)))
                control.CurrentHasKeyboardFocus = False
                self.assertIsNone(focus._editor(42, 30, 42))
                control.CurrentHasKeyboardFocus = True
            # A menu button is also a combobox, but nothing can be typed into it.
            props[api.UIA_IsTextEditPatternAvailablePropertyId] = False
            state.return_value = (None, False)
            self.assertIsNone(focus._editor(42, 30, 42))
            props[api.UIA_IsTextEditPatternAvailablePropertyId] = True
            control.CurrentControlType = api.UIA_GroupControlTypeId
            control.CurrentAriaRole = "group"
            props[api.UIA_IsValuePatternAvailablePropertyId] = False
            state.return_value = (True, False)
            self.assertIsNone(focus._editor(42, 30, 42))
            state.return_value = (False, False)
            control.CurrentClassName = "group-user"
            self.assertIsNone(focus._editor(42, 30, 42))

    def test_delay_until_editor_returns_then_paste_text_and_one_image(self):
        target = Editor(10, 20, (30,))
        insert = Inserter()
        with patch("insertion.keys_held", return_value=False), \
             patch("insertion.win32gui.GetForegroundWindow", return_value=10), \
             patch.object(insert.focus, "current", return_value=None) as focus, \
             patch("insertion.paste_once", return_value=True) as paste, \
             patch.object(QApplication, "clipboard") as system:
            insert.begin(None, ["看这里【A】", demo().shots[0].image], origin=10)
            self.assertTrue(insert.active)
            paste.assert_not_called()
            system.assert_not_called()
            system.return_value.ownsClipboard.return_value = True
            focus.return_value = target
            insert.advance()
            paste.assert_called_once()
            self.assertEqual(system.return_value.setMimeData.call_args.args[0].text(), "看这里【A】")
            insert.advance()
            insert.advance()
            self.assertEqual(paste.call_count, 2)
            self.assertTrue(system.return_value.setMimeData.call_args.args[0].hasImage())
            self.assertEqual(insert.sent, 2)

    def test_unresolved_target_cannot_follow_a_window_switch(self):
        insert = Inserter()
        with patch("insertion.keys_held", return_value=False), \
             patch.object(insert.focus, "current", return_value=Editor(11, 20, (30,))), \
             patch("insertion.paste_once") as paste, patch.object(QApplication, "clipboard") as system:
            insert.begin(None, ["private"], origin=10)
            self.assertFalse(insert.active)
            self.assertEqual(insert.pending, ["private"])
            paste.assert_not_called()
            system.assert_not_called()

    def test_busy_clipboard_can_recover_before_paste_but_cannot_replace_a_new_copy(self):
        import ctypes
        target = Editor(10, 20, (30,))
        insert = Inserter()
        with patch("insertion.keys_held", return_value=False), \
             patch.object(insert.focus, "current", return_value=target), \
             patch.object(ctypes.windll.user32, "GetClipboardSequenceNumber", return_value=5) as seq, \
             patch("insertion.paste_once", return_value=True) as paste, \
             patch.object(QApplication, "clipboard") as system:
            clip = system.return_value
            clip.ownsClipboard.return_value = False
            insert.begin(target, ["测试"])
            self.assertTrue(insert.active)
            paste.assert_not_called()
            clip.ownsClipboard.return_value = True
            insert.advance()
            insert.advance()
            paste.assert_called_once()
            self.assertFalse(insert.pending)
            clip.ownsClipboard.return_value = False
            insert.begin(target, ["下一条"])
            seq.return_value = 6
            insert.advance()
            self.assertFalse(insert.active)
            self.assertEqual(insert.pending, ["下一条"])
            self.assertEqual(clip.setMimeData.call_count, 3)
            paste.assert_called_once()

    def test_clipboard_change_during_final_focus_check_blocks_paste(self):
        target = Editor(10, 20, (30,))
        insert = Inserter()
        with patch("insertion.keys_held", return_value=False), \
             patch.object(insert.focus, "current", return_value=target), \
             patch("insertion.paste_once") as paste, patch.object(QApplication, "clipboard") as system:
            system.return_value.ownsClipboard.side_effect = [True, False]
            insert.begin(target, ["测试"])
            self.assertFalse(insert.active)
            self.assertEqual(insert.pending, ["测试"])
            paste.assert_not_called()

    def test_paste_commits_one_unicode_item_without_sending_return(self):
        import ctypes
        text = "测试【A】🐾\n语音"
        self.assertEqual(as_mime(text).text(), text)
        def receive(n, events, size):
            self.assertEqual([(e.data.keyboard.vk, e.data.keyboard.flags) for e in events],
                             [(17, 0), (86, 0), (86, 2), (17, 2)])
            return n
        with patch.object(ctypes.windll.user32, "SendInput", side_effect=receive) as send:
            self.assertTrue(paste_once())
            send.assert_called_once()

    def test_embedded_editors_require_positive_editing_evidence(self):
        import comtypes.client
        api = comtypes.client.GetModule("UIAutomationCore.dll")
        focus = Focus()
        focus.api = api
        props = {api.UIA_IsValuePatternAvailablePropertyId: False,
                 api.UIA_ValueIsReadOnlyPropertyId: True}
        control = SimpleNamespace(CurrentProcessId=51, CurrentIsPassword=False,
            CurrentHasKeyboardFocus=True, CurrentIsEnabled=True, CurrentNativeWindowHandle=45,
            CurrentControlType=api.UIA_DocumentControlTypeId, CurrentFrameworkId="Chrome",
            CurrentClassName="editor", CurrentAriaRole="textbox",
            GetRuntimeId=lambda: (1, 2), GetCurrentPropertyValue=lambda key: props.get(key, 0))
        focus.automation = SimpleNamespace(GetFocusedElement=lambda: control)
        with patch("insertion.win32gui.GetForegroundWindow", return_value=42), \
             patch("insertion.win32gui.IsChild", return_value=True) as is_child, \
             patch("insertion.win32process.GetWindowThreadProcessId", side_effect=lambda h: (8, 30 if h==42 else 51)), \
             patch("insertion.focused_child", return_value=45), patch("insertion.native_editor", return_value=None), \
             patch.object(focus, "_text_state", return_value=(False, True)) as state:
            self.assertEqual(focus.current(), Editor(42, 51, (1, 2)))
            is_child.return_value = False
            self.assertIsNone(focus.current())
            is_child.return_value = True
            control.CurrentAriaRole = ""
            control.CurrentControlType = api.UIA_CustomControlTypeId
            self.assertIsNotNone(focus.current())
            state.return_value = (True, True)
            self.assertIsNone(focus.current())
            state.return_value = (None, False)
            control.CurrentControlType = api.UIA_DocumentControlTypeId
            props[api.UIA_IsValuePatternAvailablePropertyId] = True
            props[api.UIA_ValueIsReadOnlyPropertyId] = False
            self.assertIsNone(focus.current())  # a page, no editor
            control.CurrentControlType = api.UIA_ButtonControlTypeId
            self.assertIsNone(focus.current())
            control.CurrentControlType = api.UIA_EditControlTypeId
            control.CurrentClassName = "QLineEdit"
            self.assertTrue(focus.current().text_only)
            control.CurrentClassName = "QTextEdit"
            self.assertTrue(focus.current().inline_image)
            props[api.UIA_IsValuePatternAvailablePropertyId] = False
            props[api.UIA_LegacyIAccessibleRolePropertyId] = 42
            props[api.UIA_LegacyIAccessibleStatePropertyId] = 4
            self.assertIsNotNone(focus.current())
            props[api.UIA_LegacyIAccessibleStatePropertyId] = 4 | 0x40
            self.assertIsNone(focus.current())
            props[api.UIA_LegacyIAccessibleStatePropertyId] = 4
            props[api.UIA_IsValuePatternAvailablePropertyId] = True
            props[api.UIA_ValueIsReadOnlyPropertyId] = True
            self.assertIsNone(focus.current())
            props[api.UIA_ValueIsReadOnlyPropertyId] = False
            control.CurrentIsPassword = True
            self.assertIsNone(focus.current())

    def test_native_edit_fallback_checks_control_style_and_input_mode(self):
        import win32con
        focus = Focus()
        focus.automation = SimpleNamespace(GetFocusedElement=lambda: None)
        with patch("insertion.win32gui.GetForegroundWindow", return_value=42), \
             patch("insertion.win32process.GetWindowThreadProcessId", return_value=(5, 30)), \
             patch("insertion.focused_child", return_value=45), \
             patch("insertion.win32gui.GetClassName", return_value="Edit") as name, \
             patch("insertion.win32gui.IsWindowVisible", return_value=True), \
             patch("insertion.win32gui.IsWindowEnabled", return_value=True), \
             patch("insertion.win32gui.GetWindowLong", return_value=0) as style, \
             patch("insertion.win32gui.SendMessageTimeout", return_value=(1, 0)) as query:
            self.assertTrue(focus.current().text_only)
            for flag in (win32con.ES_PASSWORD, win32con.ES_READONLY):
                style.return_value = flag
                self.assertIsNone(focus.current())
            style.return_value = 0
            query.return_value = (1, 42)
            self.assertIsNone(focus.current())
            name.return_value = "RICHEDIT50W"
            query.side_effect = lambda h, m, *args: (1, 42 if m == win32con.WM_USER+90 else 0)
            self.assertFalse(focus.current().text_only)
            query.side_effect = lambda h, m, *args: (1, 41 if m == win32con.WM_USER+90 else 0)
            self.assertTrue(focus.current().text_only)
            name.return_value = "Button"
            self.assertIsNone(focus.current())

    def test_ctc_alignment_preserves_new_text_without_spreading_pauses(self):
        times = [("这", 310), ("里", 520), ("这", 6400), ("太", 6730)]
        text = "这里，这里太胖。"
        words = align_chars(text, times, 7300)
        self.assertEqual("".join(w.text for w in words), text)
        self.assertEqual(words[3].start, 6400)
        self.assertLess(words[1].end, 850)
        self.assertTrue(all(0 <= w.start <= w.end <= 7300 for w in words))
        self.assertEqual([w.start for w in words], sorted(w.start for w in words))


def speech(*spans, rate=16000):
    """PCM16 with a tone for every (voiced, silent) pair of seconds."""
    parts = []
    for voiced, silent in spans:
        t = np.arange(round(voiced*rate))
        parts += [(9000*np.sin(t*.2)).astype("<i2"), np.zeros(round(silent*rate), "<i2")]
    return np.concatenate(parts).tobytes()


class ListenTests(unittest.TestCase):
    def engine(self, *texts):
        """Stand in for the model process. Record what it was asked to transcribe."""
        calls, texts = [], list(texts)
        def transcribe(audio, offset=0):
            calls.append((offset, round(len(audio)/16)))
            text = texts.pop(0)
            if isinstance(text, Exception):
                raise text
            return [Word(offset+i*100, offset+i*100+90, c) for i, c in enumerate(text)]
        return SimpleNamespace(transcribe=transcribe, close=lambda: None, calls=calls)

    def record(self, models, audio):
        cap = capture.Capture()
        cap.rec.rate = 16000
        cap.chunks = [audio[i:i+3200] for i in range(0, len(audio), 3200)]
        waits = iter([False]*6)
        with patch.object(cap, "done", SimpleNamespace(wait=lambda s: next(waits, True), set=lambda: None)):
            models.listen(cap)
            return cap.finish()

    def test_phrase_ends_inside_a_pause_long_enough_for_its_length(self):
        at = lambda audio, start=0: phrase_end(audio, 16000, start)
        self.assertIsNone(at(b""))
        self.assertIsNone(at(bytes(16000*2*9)))
        self.assertIsNone(at(speech((3, 1), (.5, .9))))
        self.assertIsNone(at(speech((6, .4), (5, .4))))
        cut = at(speech((3, 1), (3, .8), (6, 1)))
        self.assertTrue(7 < cut/16000 < 7.8, cut/16000)
        # A new phrase starts counting at its first sound, not at the cut.
        self.assertIsNone(at(speech((3, 1), (3, 4), (3, 1)), cut))
        # After a long stretch without a real pause, a breath is enough.
        self.assertTrue(13 < at(speech((13, .4), (2, 0)))/16000 < 13.4)

    def test_finished_phrases_are_transcribed_before_stop(self):
        models = LocalModels()
        models.qwen = self.engine("把这个。", "移到这里", "嗯。")
        audio = speech((6, 1), (6, 1), (.05, .4))
        rec = self.record(models, audio)
        self.assertEqual(rec.audio, audio)
        self.assertEqual("".join(w.text for w in rec.words), "把这个。移到这里")
        self.assertEqual(len(models.qwen.calls), 2)
        self.assertEqual(models.qwen.calls[0][0], 0)
        self.assertEqual(models.qwen.calls[1][0], models.qwen.calls[0][1])
        self.assertTrue(6000 < rec.words[4].start < 7000)
        # Only the rest is left. The click at the end does not become a word.
        models.transcribe(rec)
        self.assertEqual("".join(w.text for w in rec.words), "把这个。移到这里")
        self.assertEqual(models.qwen.calls[2][0], sum(models.qwen.calls[1]))
        self.assertLess(models.qwen.calls[2][1], 1100)
        self.assertEqual(rec.notes, [])

    def test_failure_while_listening_starts_over_with_the_whole_recording(self):
        models = LocalModels()
        models.qwen = self.engine("把这个。", RuntimeError("gone"))
        fresh = self.engine("把这个移到这里")
        audio = speech((6, 1), (6, 1))
        rec = self.record(models, audio)
        self.assertEqual((rec.words, rec.heard, models.qwen), ([], 0, None))
        with patch.object(models, "load_speech", side_effect=lambda: setattr(models, "qwen", fresh)):
            models.transcribe(rec)
        self.assertEqual("".join(w.text for w in rec.words), "把这个移到这里")
        self.assertEqual(fresh.calls, [(0, 14000)])

    def test_cpu_finishes_a_recording_the_gpu_lost_and_the_next_one_returns_to_the_gpu(self):
        models, loads = LocalModels(), []
        def start(cpu):
            loads.append("cpu" if cpu else "gpu")
            engine = self.engine(RuntimeError("lost device") if loads == ["gpu"] else "移到这里")
            engine.device = loads[-1]
            return engine
        with patch("qwen_local.QwenLocal", start):
            for expected in (["gpu", "cpu"], ["gpu", "cpu", "gpu"]):
                rec = Recording(audio=speech((1, 0)))
                models.transcribe(rec)
                self.assertEqual("".join(w.text for w in rec.words), "移到这里")
                self.assertEqual(loads, expected)

    def test_missing_model_keeps_the_recording_and_explains(self):
        models, rec = LocalModels(), Recording(audio=speech((1, 0)))
        with patch("qwen_local.QwenLocal", side_effect=FileNotFoundError("缺少本地 Qwen 或时间戳模型")):
            text, refs = models.process(rec)
        self.assertEqual((text, refs), ("", []))
        self.assertIn("语音转写失败", rec.notes[0])

    def test_english_phrases_keep_a_space_between_them(self):
        models = LocalModels()
        models.qwen = self.engine("Fix this.", "Then run")
        rec = Recording()
        models.hear(rec, speech((1, 0)))
        models.hear(rec, speech((1, 0)))
        self.assertEqual("".join(w.text for w in rec.words), "Fix this. Then run")


class TimelineTests(unittest.TestCase):
    def test_separate_targets_and_split_tokens(self):
        rec = demo()
        rec.words[1:2] = [Word(340, 470, "这"), Word(470, 660, "个")]
        text, refs = align(rec)
        self.assertEqual(text, "把这个【A】按钮移到这里【B】，颜色保持不变。")
        self.assertEqual([r.index for r in refs], [0, 1])
        self.assertFalse(any(r.uncertain for r in refs))
        self.assertIn("发布文章", prompt(text, refs))

    def test_ambiguity_gap_and_no_mouse(self):
        rec = demo()
        rec.words = [Word(1500, 1740, "这里")]
        self.assertTrue(align(rec)[1][0].uncertain)
        rec.words = [Word(9000, 9150, "那边")]
        self.assertEqual(align(rec)[0], "【A】那边")
        self.assertFalse(any(r.token for r in align(rec)[1]))
        rec.shots.clear()
        self.assertEqual(align(rec), ("那边", []))

    def test_hesitations_and_scanning_do_not_create_letters(self):
        rec = Recording()
        tracker = Tracker(rec, None, None)
        # Exercise 24 detected actions including groups exactly under the three fillers.
        for n in range(24):
            tracker.action(ring(n*700, x=110 if n % 2 else 520), (None, 0, 0))
        rec.words = [Word(3700, 4100, "瞄两下"), Word(4200, 4450, "这个"),
                     Word(4500, 5000, "，叫什么屏幕。"), Word(13200, 13900, "我在想，"),
                     Word(14000, 14200, "这个"), Word(14200, 14700, "到底是我的问题，"),
                     Word(15400, 16090, "我发现你"), Word(16100, 16300, "这个"),
                     Word(16400, 16700, "圈画了有点问题。")]
        text, refs = align(rec)
        self.assertFalse(refs)
        self.assertEqual(parts(text, refs, rec), ["".join(w.text for w in rec.words)])
        self.assertEqual(len(rec.actions), 24)

    def test_every_counted_mark_is_delivered_with_its_letter(self):
        from floating import Capsule
        from timeline import places
        # Spoken by the user, who circled three places without Alt and never said "这个" or "这里".
        words, t, begin = [], 0, []
        for token in "我一般都是|这样|画了个圈以后，|然后再指明它是我需要改的区域，|你像|这样。|或者|这样，|你们看到了。".split("|"):
            if token.startswith("这样"):
                begin.append(t-150)
            for c in token:
                stop = c in "，。"
                words.append(Word(t, t+(0 if stop else 170), c))
                t += 400 if stop else 180
        image = demo().shots[0].image
        for kind in ("loop", "circle"):
            rec = Recording(words=words)
            tracker, capsule = Tracker(rec, None, None), Capsule()
            capsule.state("live")
            for n, at in enumerate(begin):
                tracker.action(ring(at, x=200+n*400, kind=kind), (image, n*400, 0))
                capsule.meter(at+400, .2, rec.shots)
                self.assertEqual(capsule.mark_count, n+1)
            text, refs = align(rec)
            self.assertEqual(text, "我一般都是这样【A】画了个圈以后，然后再指明它是我需要改的区域，"
                                   "你像这样【B】。或者这样【C】，你们看到了。")
            self.assertEqual(len(refs), capsule.mark_count)
            written, picture = parts(text, refs, rec)
            self.assertEqual(written, text)
            self.assertFalse(picture.isNull())
        # A scan of the screen neither counts nor consumes letters, a circled target counts once.
        rec = Recording(words=words)
        tracker = Tracker(rec, None, None)
        for n in range(5):
            tracker.action(ring(n*700, x=110 if n % 2 else 520), (None, 0, 0))
        self.assertEqual((places(rec.shots), align(rec)[1]), ([], []))
        self.assertEqual(len(places(repetitions().shots)), 2)

    def test_unnamed_mark_goes_to_the_nearest_pause(self):
        def said(*tokens):
            words, t = [], 0
            for token in tokens:
                if isinstance(token, int):
                    t += token
                    continue
                for c in token:
                    stop = c in "，。"
                    words.append(Word(t, t+(0 if stop else 170), c))
                    t += 0 if stop else 180
            return words
        def where(words, *times):
            rec = Recording(words=words)
            tracker = Tracker(rec, None, None)
            for n, t in enumerate(times):
                tracker.action(ring(t, x=200+n*400, kind="circle"), (None, 0, 0))
            return align(rec)[0]
        words = said("背景太暗了，", 1500, "标题再放大一点。")
        self.assertEqual(where(words, 300), "背景太暗了【A】，标题再放大一点。")
        self.assertEqual(where(words, 1700), "背景太暗了，【A】标题再放大一点。")
        self.assertEqual(where(words, 2900), "背景太暗了，标题再放大一点【A】。")
        self.assertEqual(where(words, 300, 1700, 9000), "背景太暗了【A】，【B】标题再放大一点【C】。")
        # Inside one long clause the letters keep the order and the short gaps in speech.
        words = said("左边的按钮", 300, "右边的图标", 300, "还有上面的标题全都换成蓝色")
        self.assertEqual(where(words, 500, 1700), "左边的按钮【A】右边的图标【B】还有上面的标题全都换成蓝色")
        english = [Word(n*300, n*300+280, c) for n, c in enumerate("Make the header a little taller")]
        for t in range(1500, 7500, 170):
            placed = where(english, t)
            self.assertNotRegex(placed, r"[A-Za-z]【A】[A-Za-z]")
            self.assertEqual(placed.replace("【A】", ""), "Make the header a little taller")
        self.assertEqual(where([], 300), "")

    def test_only_deliberate_targets_consume_letters(self):
        rec = Recording(words=[Word(500, 680, "这个"), Word(700, 940, "到底"),
                               Word(2580, 2870, "移动到这里")])
        tracker = Tracker(rec, None, None)
        for n in range(4):
            tracker.action(ring(450+n*720, x=110 if n % 2 else 530), (None, 0, 0))
        text, refs = align(rec)
        self.assertEqual(text, "这个到底移动到这里【A】")
        self.assertEqual([r.index for r in refs], [3])
        rec.manual_only = True
        self.assertEqual(align(rec), ("这个到底移动到这里", []))
        tracker.action(ring(3300, kind="circle"), (None, 0, 0))
        self.assertEqual(align(rec)[1][0].members, [4])

    def test_hover_needs_a_recent_stop_and_a_clear_cue(self):
        rec = Recording(words=[Word(3500, 3800, "这里")])
        rec.shots = [Shot(0, 4000, 300, 55, 55, 0, 0, None)]
        self.assertFalse(align(rec)[1])
        rec.shots[0].start = 3500
        self.assertEqual(align(rec)[0], "这里【A】")
        rec.words = [Word(3500, 3800, "这个")]
        self.assertFalse(align(rec)[1])
        rec.words.append(Word(3800, 4200, "按钮"))
        self.assertEqual(align(rec)[0], "这个【A】按钮")

    def test_sweeps_and_release_flick(self):
        self.assertTrue(free_loop(ring(0).points))
        self.assertFalse(free_loop(ring(0, w=550, h=48).points))
        samples = ring(0).points
        gap = [(t if i < 12 else t+720, x,y) for i,(t,x,y) in enumerate(samples)]
        self.assertFalse(free_loop(gap))
        flick = samples + [(samples[-1][0]+13, 890, 590)]
        self.assertEqual(classify(flick, True).points, samples)
        self.assertEqual(classify(flick, False).points, flick)
        self.assertEqual(classify([(0, 100, 50), (45, 500, 70)], True).kind, "ink")

    def test_pin_without_speech_and_scroll(self):
        rec = Recording()
        state = [0]
        tr = Tracker(rec, lambda x, y: (state[0], 0, 0), lambda a, b: a != b)
        for t in range(0, 560, 40):
            tr.sample(t, 55, 99)
        tr.sample(580, 55, 99, pin=True)
        state[0] = 1
        tr.sample(1160, 55, 99)
        self.assertEqual(len(rec.shots), 2)
        self.assertEqual(align(rec)[1][0].index, 0)
        self.assertEqual(rec.shots[1].start, 1160)

    def test_fast_motion_is_not_a_target(self):
        rec = Recording()
        tr = Tracker(rec, lambda x, y: self.fail("grabbed during transit"), None)
        for t in range(0, 2000, 40):
            tr.sample(t, t, t)
        self.assertEqual(len(rec.trace), 50)
        self.assertFalse(rec.shots)

    def test_alt_left_tap_is_ignored(self):
        pts = [(320, 95, 25), (410, 96, 26)]
        self.assertIsNone(classify(pts, True))
        self.assertEqual(classify(pts, False).kind, "click")
        pts.insert(1, (390, 400, 900))
        self.assertEqual(classify(pts, True).kind, "ink")
        self.assertEqual(classify(pts, False).kind, "drag")

    def test_unpressed_loop(self):
        cap = capture.Capture()
        frame = demo().shots[0].image
        with patch.object(capture, "grab", return_value=(frame, 0, 0)):
            for n in range(26):
                cap.detect_free_circle(40*n, 300+round(80*cos(tau*n/25)), 140+round(50*sin(tau*n/25)))
        self.assertEqual([a.kind for a in cap.rec.actions], ["loop"])

    def test_manual_mode_skips_passive_crops_and_accepts_f9(self):
        frame = demo().shots[0].image
        with patch.object(capture, "grab", return_value=(frame, 0, 0)) as grab:
            cap = capture.Capture()
            cap.rec.manual_only = True
            cap.origin = monotonic()
            for t, x, y in ring(0).points:
                with patch.object(win32api, "GetCursorPos", return_value=(x, y)):
                    cap.elapsed = lambda: t
                    cap.tick()
            cap.add_action(Action("click", [(500, 30, 50), (570, 30, 50)]))
            self.assertFalse(cap.rec.shots)
            self.assertFalse(grab.called)
            self.assertTrue(cap.rec.trace)
            with patch.object(win32api, "GetCursorPos", return_value=(200, 125)):
                cap.elapsed = lambda: 760
                cap.tick(mark=True)
            self.assertEqual(len(align(cap.rec)[1]), 1)
            self.assertEqual(cap.rec.shots[0].local, (200, 125))

    def test_inactive_sweep_does_not_record_a_loop(self):
        cap = capture.Capture()
        for t in range(0, 700, 40):
            cap.detect_free_circle(t, 150+t, 300)
        self.assertFalse(cap.rec.actions)

    def test_explicit_beats_passive(self):
        rec = Recording(words=[Word(1000, 1200, "这里")])
        rec.shots = [Shot(0, 950, 300, 0, 0, 0, 0, None, pin=940),
                     Shot(1020, 1700, 1230, 0, 0, 0, 0, None)]
        self.assertEqual(align(rec)[1][0].index, 0)

    def test_two_different_mentions_on_one_still_are_flagged(self):
        rec = demo()
        rec.shots = rec.shots[:1]
        rec.shots[0].end = rec.duration
        self.assertTrue(align(rec)[1][1].uncertain)

    def test_relative_label(self):
        box = [[10, 10], [40, 10], [40, 25], [10, 25]]
        self.assertEqual(near_text([(box, "分享", .90)], 30, 20), "分享")
        self.assertEqual(near_text([(box, "分享", .90)], 175, 20), "「分享」右侧")
        self.assertFalse(near_text([(box, "分享", .32)], 30, 20))
        self.assertFalse(near_text([(box, "分享", .90)], 616, 180))

    def test_export_keeps_audio_and_only_chosen_frames(self):
        rec = demo()
        text, refs = align(rec)
        with tempfile.TemporaryDirectory() as dest:
            folder = export(dest, rec, text.replace("【B】", ""), refs[:1])
            self.assertEqual({p.name for p in folder.iterdir()},
                             {"voice.wav", "session.json", "A.png", "context.png", "prompt.txt"})
            data = json.loads((folder / "session.json").read_text(encoding="utf-8"))
            self.assertEqual(data["references"][0]["frame"]["pixel_xy"], list(rec.shots[0].local))
            self.assertEqual(len(data["cursor_t_x_y"]), len(rec.trace))
            self.assertEqual([a["kind"] for a in data["actions"]], ["circle", "click"])
            self.assertEqual(data["actions"][1]["button"], "left")
            self.assertEqual(data["actions"][0]["path_t_x_y"][0], list(rec.actions[0].points[0]))
            with wave.open(str(folder / "voice.wav")) as f:
                self.assertEqual(f.readframes(f.getnframes()), rec.audio)

    def test_black_window_is_read_from_the_screen(self):
        # A page in Chrome came out as a black rectangle: its own DC had nothing to give.
        area = WindowArea(42, (100, 50, 740, 410))
        black, page = (QImage(640, 360, QImage.Format.Format_RGB32) for _ in range(2))
        black.fill(0xFF000000)
        page.fill(0xFF0D1117)                 # GitHub's dark ground is dark, but not nothing
        for own, reads in ((black, [42, 0]), (page, [42])):
            with self.subTest(reads=reads), patch("capture.window_at", return_value=area), \
                    patch("capture.visible_region", return_value=QRegion(100, 50, 640, 360)), \
                    patch.object(win32gui, "ScreenToClient", return_value=(0, 0)), \
                    patch.object(win32gui, "GetDC", side_effect=lambda h: h) as dc, patch.object(win32gui, "ReleaseDC") as done, \
                    patch("capture.copy_region", side_effect=lambda h, *_: own if h else page) as copy:
                image, left, top = capture.grab_window(area, 300, 200)
            self.assertEqual([c.args[0] for c in dc.call_args_list], reads)
            self.assertEqual([c.args[0] for c in done.call_args_list], reads)
            self.assertEqual((left, top, image.pixelColor(9, 9).name()), (100, 50, "#0d1117"))
            self.assertEqual(copy.call_args.args[1:3], (100, 50) if len(reads) > 1 else (0, 0))

    def test_gdi_real_bitmap_orientation(self):
        # Screen DC provides only a pixel format. All pixels are from an empty
        # in-memory compatible bitmap painted here, including an asymmetric dot.
        fmt = win32gui.GetDC(0)
        dc = win32gui.CreateCompatibleDC(fmt)
        bm = win32gui.CreateCompatibleBitmap(fmt, 640, 340)
        old = win32gui.SelectObject(dc, bm)
        brush = win32gui.CreateSolidBrush(win32api.RGB(24, 48, 133))
        try:
            win32gui.FillRect(dc, (0, 0, 640, 340), brush)
            win32gui.SetPixel(dc, 71, 30, win32api.RGB(174, 90, 212))
            img = capture.copy_region(dc, 10, 10, 200, 130)
            self.assertEqual(img.pixelColor(61, 20).getRgb(), (174, 90, 212, 255))
            self.assertEqual(img.pixelColor(0, 0).getRgb(), (24, 48, 133, 255))
            self.assertFalse(capture.changed(img, img))
        finally:
            win32gui.SelectObject(dc, old)
            win32gui.DeleteObject(bm)
            win32gui.DeleteObject(brush)
            win32gui.DeleteDC(dc)
            win32gui.ReleaseDC(0, fmt)


class MotionTests(unittest.TestCase):
    """Real capture timer logic with a private, synthetic window and clock."""

    def setUp(self):
        self.frame = QImage(640, 340, QImage.Format.Format_RGB32)
        self.frame.fill(0xFF18242F)
        self.t = 0
        self.view = WindowArea(42, (0, 0, 1280, 720))
        self.front = self.enterContext(patch.object(win32gui, "GetForegroundWindow", return_value=42))
        self.hit = self.enterContext(patch("motion.window_at", return_value=self.view))
        self.visible = self.enterContext(patch("motion.visible_region", return_value=QRegion(0, 0, 1280, 720)))
        self.cursor = self.enterContext(patch.object(win32api, "GetCursorPos", return_value=(500, 290)))
        self.enterContext(patch("capture.grab", side_effect=lambda *args: (self.frame.copy(), 180, 120)))
        self.read = self.enterContext(patch("capture.desktop_crop", side_effect=lambda *args: self.frame.copy()))
        self.cap = capture.Capture(motion=True)
        self.cap.elapsed = lambda: self.t
        self.cap.origin = 1

    def change(self, x=280, y=158, w=80, h=24, color="#D6F9F1"):
        with QPainter(self.frame) as p:
            p.fillRect(x, y, w, h, QColor(color))

    def tick(self, t):
        self.t = t
        self.cap.tick()

    def arrow(self):
        return self.cap.add_action(Action("arrow", [(self.t, 500, 290)], True, 0))

    def test_no_read_before_mark_or_for_navigation_and_opt_out(self):
        self.tick(0)
        self.cap.add_action(Action("drag", next(slider_paths())))
        self.tick(120)
        self.cap.add_action(Action("click", [(240, 500, 290)]))
        self.tick(320)
        self.cap.watch_mark(Shot(0, 0, 0, 500, 290, 0, 0, self.frame,
                                 action=Action("window", [(0, 500, 290)])))
        self.tick(440)
        self.assertIsNone(capture.Capture(motion=False).burst)
        self.read.assert_not_called()
        self.hit.assert_not_called()

    def test_static_noise_caret_and_distant_change_stay_single(self):
        shot = self.arrow()
        self.change(15, 10, 135, 54)
        self.change(300, 160, 2, 31)
        self.change(326, 150, 100, 80, "#202D39")
        for t in range(40, 1720, 40):
            self.tick(t)
        self.assertEqual(self.read.call_count, 10)
        self.assertFalse(self.cap.burst.samples)
        self.assertIsNone(shot.motion)
        self.assertEqual(board(None, align(self.cap.rec)[1], self.cap.rec), marked(shot, "A"))

    def test_blink_in_fixed_crop_one_reference_and_one_png(self):
        shot = self.arrow()
        self.tick(120)
        self.change()
        self.tick(240)
        self.frame.fill(0xFF18242F)
        self.tick(360)
        self.tick(1240)
        rec = self.cap.finish()
        self.assertEqual(len(rec.shots), 1)
        self.assertEqual(len(rec.actions), 1)
        self.assertEqual([t for t, _ in shot.motion.frames], [0, 240, 360])
        self.assertEqual(sequence_frame(shot, "A", 0), marked(shot, "A"))
        self.assertNotEqual(sequence_frame(shot, "A", 1), shot.image)
        self.assertEqual(sequence_frame(shot, "A", 2), shot.image)
        rec.words = [Word(0, 200, "看这里")]
        text, refs = align(rec)
        self.assertEqual(text, "看这里【A】")
        self.assertEqual(len(refs), 1)
        value, image = parts(text, refs, rec)
        self.assertEqual(value, text)
        self.assertGreater(image.width(), shot.image.width())
        self.assertTrue(as_mime(image).data("image/png").startsWith(b"\x89PNG"))
        with tempfile.TemporaryDirectory() as folder:
            path = export(folder, rec, text, refs)
            data = json.loads((path/"session.json").read_text(encoding="utf-8"))
            self.assertEqual(data["references"][0]["frame"]["sequence"]["times_ms"], [0, 240, 360])
            self.assertEqual(len(list(path.glob("*.png"))), 2)

    def test_fixed_view_f9_early_finish_and_no_delayed_capture(self):
        self.cap.rec.manual_only = True
        shot = self.cap.tick(mark=True)
        self.cursor.return_value = (635, 355)
        self.change()
        self.tick(120)
        self.cap.finish()
        self.cap.burst.tick(600)
        self.read.assert_called_once_with(180, 120, 640, 340)
        self.assertEqual(len(shot.motion.frames), 2)
        self.assertEqual(shot.motion.offset, (0, 0))
        self.assertEqual(self.cap.rec.trace[-1], (120, 635, 355))

    def test_cuts_and_changed_windows_never_mix_sources(self):
        shot = self.arrow()
        self.change()
        self.tick(120)
        self.frame.fill(0xFFFFFFFF)
        self.tick(240)
        self.assertEqual([t for t, _ in shot.motion.frames], [0, 120])
        self.assertIsNone(self.cap.burst.shot)
        other = self.arrow()
        self.read.reset_mock()
        self.hit.return_value = WindowArea(43, self.view.rect)
        self.tick(360)
        self.read.assert_not_called()
        self.assertIsNone(other.motion)

    def test_new_obstruction_during_read_discards_that_frame(self):
        shot = self.arrow()
        self.change()
        self.visible.side_effect = [QRegion(0, 0, 1280, 720), QRegion(0, 0, 420, 600)]
        self.tick(120)
        self.assertIsNone(shot.motion)
        self.assertIsNone(self.cap.burst.shot)
        self.assertFalse(self.cap.screens_failed)

    def test_focus_switch_or_copy_failure_keeps_the_original_point(self):
        shot = self.arrow()
        self.front.return_value = 43
        self.tick(120)
        self.read.assert_not_called()
        self.assertIsNone(shot.motion)
        second = self.arrow()
        self.read.side_effect = OSError("unavailable")
        self.tick(240)
        self.assertIsNone(second.motion)
        self.assertIsNone(self.cap.burst.shot)
        self.assertFalse(self.cap.screens_failed)
        self.assertEqual(len(align(self.cap.rec)[1]), 2)

    def test_review_replays_frames_and_restores_one_cover(self):
        shot = self.arrow()
        self.change()
        self.tick(120)
        self.cap.finish()
        rec = self.cap.rec
        ui = VirtualWindow(False)
        self.addCleanup(ui.close)
        ui.display(rec, *align(rec))
        card, = ui.cards
        self.assertIn("连拍 2 帧", card.title.text())
        self.assertEqual(card.prev.image, sequence_image(shot, "A"))
        card.show_time(0)
        self.assertEqual(card.prev.image, marked(shot, "A"))
        card.show_time(120)
        self.assertEqual(card.prev.image, self.frame)
        card.show_time()
        self.assertEqual(card.prev.image, sequence_image(shot, "A"))

    def test_alt_right_hold_and_release_are_one_live_action(self):
        ui = VirtualWindow(False)
        self.addCleanup(ui.close)
        cap = self.cap
        cap.stream = SimpleNamespace(active=True)
        with patch.object(ui, "capture", cap), patch("main.QCursor.pos", return_value=QPoint(500, 290)):
            ui.mouse_event(5, True, 1, 500, 290)
            self.t = 40
            ui.tick()
            self.change()
            self.t = 160
            ui.tick()
            self.t = 300
            ui.mouse_event(6, True, 1.30, 500, 290)
            self.frame.fill(0xFF18242F)
            self.t = 420
            ui.tick()
        cap.end_burst()
        shot, = cap.rec.shots
        self.assertEqual([t for t, _ in shot.motion.frames], [40, 300, 420])
        self.assertEqual(shot.motion.anchor, 1)
        self.assertEqual(len(cap.rec.actions), 1)

    def test_mark_during_motion_keeps_anchor_and_only_four_frames(self):
        self.cap.burst.stroke(0, 500, 290)
        for t in (120, 240, 360):
            self.change(x=245+t//5, w=30)
            self.cap.burst.stroke(t, 500, 290)
        self.t = 480
        self.change(x=340, w=35)
        shot = self.arrow()
        for t in range(600, 1320, 120):
            self.frame.fill(0xFF18242F)
            self.change(x=225+(t-600)//5, w=25)
            self.tick(t)
        self.cap.finish()
        seq = shot.motion
        self.assertEqual(len(seq.frames), 4)
        self.assertEqual(seq.frames[seq.anchor][0], 480)
        self.assertEqual((seq.frames[0][0], seq.frames[-1][0]), (0, 1200))
        self.assertEqual(sequence_frame(shot, "C", seq.anchor), marked(shot, "C"))

    def test_far_drag_discards_aiming_frames_and_limits_memory(self):
        self.cap.burst.stroke(0, 950, 290)
        self.change()
        self.t = 250
        shot = self.arrow()
        self.assertEqual([t for t, _ in self.cap.burst.samples], [250])
        self.cap.burst.remaining = 20
        self.frame.fill(0xFF18242F)
        self.tick(380)
        self.cap.finish()
        self.assertIsNone(shot.motion)
        self.assertEqual(len(align(self.cap.rec)[1]), 1)

    def test_loop_and_mixed_board(self):
        rec = self.cap.rec
        self.cap.add_action(Action("click", [(0, 200, 220)]))
        self.t = 600
        shot = self.cap.add_action(ring(195, 500, 290))
        self.change()
        self.tick(720)
        self.cap.finish()
        self.assertEqual(len(shot.motion.frames), 2)
        _, refs = align(rec)
        self.assertEqual([r.key for r in refs], ["A", "B"])
        self.assertEqual(len(parts("", refs, rec)), 1)
        self.assertGreater(board(None, refs, rec).height(), board(None, refs[1:], rec).height())


class WindowGestureTests(unittest.TestCase):
    area = WindowArea(88, (0, 0, 1280, 720))

    def sweep(self, turns=1.65):
        return [(40*i, round(640+510*cos(i*tau*turns/25)), 280+2*i) for i in range(26)]

    def test_relative_size_and_travel_boundaries(self):
        rect = self.area.rect
        path = self.sweep()
        self.assertTrue(covers_window(path, rect, False))
        self.assertTrue(covers_window([(t, y, x) for t, x, y in path], (0, 0, 720, 1280), False))
        self.assertTrue(covers_window([(t, 3*x-3840, 3*y) for t, x, y in path],
                                      (-3840, 0, 0, 2160), False))
        self.assertFalse(covers_window(self.sweep(.5), rect, False))
        self.assertFalse(covers_window(self.sweep(1), rect, False))
        self.assertFalse(covers_window([(t+(600 if i > 12 else 0), x, y)
                                        for i, (t, x, y) in enumerate(path)], rect, False))
        self.assertFalse(covers_window([(t, x-250, y) for t, x, y in path], rect, False))
        self.assertFalse(covers_window([(t, x//3, y) for t, x, y in path], rect, False))
        self.assertFalse(covers_window([(t, 0 if i % 2 else 1100, y)
                                        for i, (t, x, y) in enumerate(path)], rect, False))

    def test_big_loop_and_sweep_give_one_clean_frame(self):
        img = demo().shots[0].image
        for path in [self.sweep(), ring(0, 640, 360, 1040, 620).points]:
            cap = capture.Capture(window_gestures=True)
            with patch("capture.window_at", return_value=self.area), \
                 patch("capture.grab_window", return_value=(img, 0, 0)) as wide, patch("capture.grab") as local:
                for t, x, y in path:
                    cap.detect_free_circle(t, x, y)
                wide.assert_called_once()
                local.assert_not_called()
            rec = cap.rec
            self.assertEqual([a.kind for a in rec.actions], ["window"])
            rec.words = [Word(230, 470, "看这一整个屏幕")]
            text, refs = align(rec)
            self.assertEqual(text, "看这一整个屏幕【A】")
            self.assertEqual(prompt(text, refs).splitlines()[-1], "【A】整个窗口")
            value, pic = parts(text, refs, rec)
            self.assertEqual(pic.copy(0, pic.height()-img.height(), img.width(), img.height()), img)
            rec.words = [Word(230, 470, "开头特别好")]
            self.assertEqual(len(align(rec)[1]), 1)
            rec.manual_only = True
            self.assertFalse(align(rec)[1])

    def test_skip_fallback_for_desktop_unavailable_or_crossing_windows(self):
        for target in (None, self.area, WindowArea(99, (250, 0, 960, 720))):
            cap = capture.Capture(window_gestures=True)
            with patch("capture.window_at", return_value=target), \
                 patch("capture.grab_window", return_value=None), patch("capture.grab") as local:
                cap.add_action(ring(0, 640, 360, 1040, 620, "circle"))
                local.assert_not_called()
                self.assertFalse(cap.rec.shots)

    def test_small_markers_and_manual_only(self):
        cap = capture.Capture(window_gestures=True)
        img = demo().shots[0].image
        with patch("capture.window_at", return_value=self.area), \
             patch("capture.grab_window", return_value=(img, 0, 0)) as wide, \
             patch("capture.grab", return_value=(img, 0, 0)) as local:
            self.assertFalse(cap.add_action(ring(0, 660, 340, 410, 185, "circle")).whole_window)
            local.assert_called_once()
            cap.rec.manual_only = True
            for t, x, y in self.sweep():
                cap.detect_free_circle(t, x, y)
            wide.assert_not_called()
            self.assertTrue(cap.add_action(ring(1300, 640, 360, 1040, 620, "circle")).whole_window)
            self.assertEqual(align(cap.rec)[1][-1].action_label, "整个窗口")

    def test_work_area_clips_client_and_excludes_shell_and_obstructions(self):
        with patch.object(win32gui, "WindowFromPoint", return_value=44), \
             patch.object(win32gui, "GetAncestor", return_value=88), \
             patch.object(win32gui, "GetDesktopWindow", return_value=3), \
             patch.object(win32gui, "GetClassName", return_value="Player") as kind, \
             patch.object(window_cue.win32process, "GetWindowThreadProcessId", return_value=(1, -1)), \
             patch.object(win32gui, "IsWindowVisible", return_value=True), \
             patch.object(win32gui, "IsIconic", return_value=False), \
             patch.object(window_cue, "cloaked", return_value=False), \
             patch.object(win32gui, "GetWindowLong", return_value=0), \
             patch.object(win32api, "MonitorFromPoint", return_value=2), \
             patch.object(win32api, "GetMonitorInfo", return_value={"Work": (-1280, 0, 0, 670)}), \
             patch.object(win32gui, "GetClientRect", return_value=(0, 0, 1500, 800)), \
             patch.object(win32gui, "ClientToScreen", side_effect=lambda h,p: (p[0]-1400, p[1]+10)), \
             patch.object(win32gui, "GetWindow", side_effect=[102, 0]), \
             patch.object(win32gui, "GetWindowRect", return_value=(-460, 60, -70, 300)):
            area = window_cue.window_at(-500, 400)
            self.assertEqual(area.rect, (-1280, 10, 0, 670))
            self.assertFalse(area.composited)
            for cls in ("ApplicationFrameWindow", "Windows.UI.Core.CoreWindow"):
                kind.return_value = cls
                self.assertTrue(window_cue.window_at(-500, 400).composited)
            region = window_cue.visible_region(area)
            self.assertTrue(region.contains(QPoint(-500, 400)))
            self.assertFalse(region.contains(QPoint(-200, 200)))
            self.assertFalse(region.contains(QPoint(-600, 705)))
            self.assertIsNone(window_cue.window_at(-600, 705))
            for name in ("Shell_TrayWnd", "WorkerW", "Progman"):
                kind.return_value = name
                self.assertIsNone(window_cue.window_at(-500, 400))

    def test_composited_player_samples_only_the_verified_visible_region(self):
        area = WindowArea(77, (-780, 30, -180, 330), True)
        exposed = QRegion(-780, 30, 600, 300)-QRegion(-600, 60, 80, 125)
        image = demo().shots[0].image
        with patch("capture.window_at", return_value=area) as at, \
             patch("capture.visible_region", return_value=exposed), \
             patch("capture.copy_region", return_value=image) as read, \
             patch.object(win32gui, "GetDC", return_value=25) as acquire, \
             patch.object(win32gui, "ReleaseDC") as release:
            frame = capture.grab_window(area, -265, 90)
            self.assertEqual(frame[1:], (-780, 30))
            acquire.assert_called_once_with(0)
            read.assert_called_once_with(25, -780, 30, 600, 300, exposed.translated(780, -30))
            release.assert_called_once_with(0, 25)
            at.return_value = None
            self.assertIsNone(capture.grab_window(area, -265, 90))
            self.assertEqual(read.call_count, 1)

    def test_repeating_without_pause_reuses_the_same_window_frame(self):
        cap = capture.Capture(window_gestures=True)
        img = demo().shots[0].image
        with patch("capture.window_at", return_value=self.area), \
             patch("capture.grab_window", return_value=(img, 0, 0)) as wide:
            for start in (0, 450):
                cap.add_action(ring(start, 635, 354, 930, 580, "circle"))
            self.assertEqual(len(cap.rec.actions), 1)
            self.assertEqual(cap.rec.shots[0].end, 834)
            wide.assert_called_once()
            cap.add_action(ring(2400, 635, 354, 930, 580, "circle"))
            self.assertEqual(len(cap.rec.actions), 2)
            self.assertEqual(wide.call_count, 2)

    def test_only_visible_pixels_from_client_dc(self):
        fmt = win32gui.GetDC(0)
        dc = win32gui.CreateCompatibleDC(fmt)
        bm = win32gui.CreateCompatibleBitmap(fmt, 640, 340)
        old = win32gui.SelectObject(dc, bm)
        brush = win32gui.CreateSolidBrush(win32api.RGB(37, 122, 168))
        try:
            win32gui.FillRect(dc, (0, 0, 640, 340), brush)
            clipped = QRegion(0, 0, 600, 300)-QRegion(90, 90, 40, 80)
            view = WindowArea(99, (0, 0, 600, 300))
            with patch("capture.window_at", return_value=view), \
                 patch("capture.visible_region", return_value=clipped), \
                 patch.object(win32gui, "ScreenToClient", return_value=(10, 10)), \
                 patch.object(win32gui, "GetDC", return_value=dc) as get_dc, \
                 patch.object(win32gui, "ReleaseDC"):
                image, x, y = capture.grab_window(view, 240, 150)
                get_dc.assert_called_once_with(99)
                self.assertEqual((x, y, image.width(), image.height()), (0, 0, 600, 300))
                self.assertEqual(image.pixelColor(115, 120).name(), "#000000")
                self.assertEqual(image.pixelColor(144, 120).getRgb()[:3], (37, 122, 168))
                with patch("capture.window_at", return_value=None):
                    self.assertIsNone(capture.grab_window(view, 240, 150))
        finally:
            win32gui.SelectObject(dc, old)
            win32gui.DeleteObject(bm)
            win32gui.DeleteObject(brush)
            win32gui.DeleteDC(dc)
            win32gui.ReleaseDC(0, fmt)


class VirtualWindow(Window):
    def __init__(self, *args):
        super().__init__(*args)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.hud.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        self.ink.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)

    def raise_window(self):
        self.show()


class WindowTests(unittest.TestCase):
    def setUp(self):
        self.ui = VirtualWindow(False)
        self.ui.f8 = True
        self.ui.display(self.ui.rec, *align(self.ui.rec))
        self.ui.raise_window()
        app.processEvents()

    def tearDown(self):
        self.ui.close()
        app.processEvents()

    def test_comparison_slider_moves_stay_in_timeline_only(self):
        ui, cap = self.ui, capture.Capture(window_gestures=True)
        cap.origin = 10
        image = demo().shots[0].image
        paths = list(slider_paths())
        with patch.object(ui, "capture", cap), patch("capture.grab", return_value=(image, 0, 0)), \
             patch("capture.grab_window") as whole:
            for path in paths:
                for i, (t, x, y) in enumerate(path):
                    phase = 1 if not i else 3 if i == len(path)-1 else 2
                    ui.mouse_event(phase, False, 10+t/1000, x, y)
            whole.assert_not_called()
        rec = cap.rec
        self.assertEqual(rec.trace, paths[0] + paths[1])
        self.assertEqual([a.kind for a in rec.actions], ["drag", "drag"])
        self.assertEqual([a.title for a in rec.actions], ["移动", "移动"])
        self.assertEqual(len(rec.shots), 2)  # still recoverable in review
        self.assertEqual(align(rec), ("", []))
        rec.words = [Word(310, 435, "这块地方"), Word(1800, 1910, "这里也是")]
        text, refs = align(rec)
        self.assertEqual(parts(text, refs, rec), ["这块地方这里也是"])

    def test_release_then_alt_right_tap_inside_circle_is_one_cue(self):
        ui, cap = self.ui, capture.Capture()
        cap.origin = 10
        cap.rec.words = [Word(50, 260, "这里"), Word(540, 695, "这个按钮")]
        image = demo().shots[0].image
        with patch.object(ui, "capture", cap), patch("capture.grab", return_value=(image, 0, 0)):
            arc = ring(0, kind="circle").points
            for i, (t, x, y) in enumerate(arc):
                phase = 1 if not i else 3 if i == len(arc)-1 else 2
                ui.mouse_event(phase, True, 10+t/1000, x, y)
            self.assertFalse(ui.path)
            self.assertEqual(len(ui.ink.marks), 1)
            ui.mouse_event(5, True, 10.6, 241, 149)
            ui.mouse_event(6, True, 10.65, 242, 150)
            self.assertIs(ui.capture, cap)
            self.assertFalse(ui.path)
            self.assertIsNone(ui.ink.aim)
            self.assertEqual(len(ui.ink.marks), 1)
            self.assertTrue(ui.ink.marks[0].confirmed)
        first, second = cap.rec.actions
        self.assertIs(second.context, first)
        self.assertEqual(second.kind, "circle_arrow")
        self.assertEqual(second.drawing()[0], first.drawing()[0])
        self.assertEqual(second.target, (242, 150))
        self.assertNotEqual(second.tail, second.target)
        text, refs = align(cap.rec)
        self.assertEqual(len(refs), 1)
        self.assertEqual(refs[0].index, 1)
        self.assertEqual(refs[0].members, [0, 1])
        self.assertEqual(refs[0].action_label, "圈画＋箭头")
        self.assertEqual(parts(text, refs, cap.rec)[0], "这里【A】这个按钮")
        with tempfile.TemporaryDirectory() as dest:
            folder = export(dest, cap.rec, text, refs)
            data = json.loads((folder / "session.json").read_text(encoding="utf-8"))
            self.assertEqual(data["actions"][1]["button"], "right")
            self.assertEqual(data["actions"][1]["context_action_index"], 0)
            self.assertEqual(data["references"][0]["action_indices"], [0, 1])
            self.assertFalse((folder/"B.png").exists())

    def test_live_refine_latches_until_left_up_and_confirms_only_with_a_frame(self):
        ui = self.ui
        cap = capture.Capture()
        cap.origin = 10
        image = demo().shots[0].image
        fx = ui.ink
        with patch.object(ui, "capture", cap), patch("capture.grab", return_value=(image, 0, 0)) as grab, \
             patch("floating.perf_counter", return_value=11.) as clock:
            arc = ring(0, kind="circle").points
            for i, (t, x, y) in enumerate(arc):
                ui.mouse_event(2 if i else 1, True, 10+t/1000, x, y)
            ui.mouse_event(4, True, 10.39, 320, 160)
            self.assertIsNotNone(fx.aim)
            self.assertFalse(fx.aim[0].isEmpty())
            fx.aim_at(QPoint(225, 150))
            fx.advance()
            self.assertTrue(fx.isVisible())
            self.assertFalse(fx.marks)
            self.assertFalse(fx.grab().isNull())
            ui.mouse_event(4, True, 10.46, 300, 140)
            ui.mouse_event(3, True, 10.61, 257, 119)
            self.assertIsNone(fx.aim)
            self.assertIsNone(ui.arrow_at)
            self.assertEqual(len(cap.rec.actions), 1)
            self.assertEqual(cap.rec.actions[0].arrow_at, len(arc))
            self.assertEqual(cap.rec.actions[0].kind, "circle_arrow")
            self.assertEqual(grab.call_args.args[:2], (257, 119))
            self.assertTrue(fx.marks[0].confirmed)
            self.assertEqual(fx.marks[0].opacity(11.34), 1)
            self.assertAlmostEqual(fx.marks[0].opacity(11.6), .5)
            self.assertFalse(fx.grab().isNull())
            clock.return_value = 11.9
            fx.advance()
            self.assertFalse(fx.isVisible())
            grab.side_effect = RuntimeError("no frame")
            ui.mouse_event(1, True, 11.9, 320, 160)
            ui.mouse_event(4, True, 11.92, 320, 160)
            ui.mouse_event(3, True, 12.0, 320, 160)
            self.assertIs(ui.capture, cap)
            self.assertFalse(fx.marks)
            self.assertEqual(len(cap.rec.shots), 1)
            self.assertEqual(cap.rec.actions[-1].kind, "arrow")

    def test_repeated_candidates_extend_one_mark_and_f9_confirms(self):
        ui, cap = self.ui, capture.Capture()
        cap.origin = 1
        image = demo().shots[0].image
        cap.tracker.grab = lambda x, y: (image, 0, 0)
        cap.elapsed = lambda: 1080
        with patch.object(ui, "capture", cap), patch("capture.grab", return_value=(image, 0, 0)), \
             patch("floating.perf_counter", return_value=1.) as clock:
            fx = ui.ink
            fx.feedback(cap.add_action(ring(0)))
            first = fx.marks[0]
            self.assertFalse(first.confirmed)
            clock.return_value = 1.52
            fx.feedback(cap.add_action(ring(500, 258)))
            self.assertEqual(len(fx.marks), 1)
            self.assertIs(fx.marks[0], first)
            clock.return_value = 1.9
            fx.advance()
            self.assertTrue(fx.isVisible())
            with patch("main.QCursor.pos", return_value=QPoint(300, 100)), \
                 patch.object(win32api, "GetCursorPos", return_value=(300, 100)):
                ui.mark()
            self.assertTrue(fx.marks[-1].confirmed)
            fx.clear()
            self.assertFalse(fx.marks)
            self.assertFalse(fx.isVisible())

    def test_covered_capsule_reclaims_z_order_without_focus_even_if_flag_is_set(self):
        import win32con
        with patch.object(win32gui, "IsIconic", return_value=False), \
             patch.object(win32gui, "IsWindowVisible", return_value=True), \
             patch.object(win32gui, "GetWindowRect", return_value=(10, 10, 110, 50)), \
             patch.object(win32gui, "WindowFromPoint", return_value=99) as hit, \
             patch.object(win32gui, "GetWindowLong", return_value=win32con.WS_EX_TOPMOST), \
             patch.object(win32gui, "SetWindowPos") as promote:
            floating.restore_topmost(17)
            hit.assert_called_once_with((60, 30))
            args = promote.call_args.args
            self.assertEqual(args[:2], (17, win32con.HWND_TOPMOST))
            for flag in (win32con.SWP_NOACTIVATE, win32con.SWP_NOMOVE, win32con.SWP_NOSIZE):
                self.assertTrue(args[-1] & flag)
            hit.return_value = 17
            floating.restore_topmost(17)
            promote.assert_called_once()

    def test_status_recall_preserves_mic_state_and_pending_result(self):
        ui, hud = self.ui, self.ui.hud
        with patch.object(ui, "tray") as tray, patch.object(ui, "toggle") as toggle, \
             patch.object(QApplication, "clipboard") as clip:
            hud.idle()
            idle_icon = tray.setIcon.call_args.args[0].cacheKey()
            self.assertIn("待机", tray.setToolTip.call_args.args[0])
            hud.state("live")
            self.assertNotEqual(idle_icon, tray.setIcon.call_args.args[0].cacheKey())
            self.assertIn("录音中", tray.setToolTip.call_args.args[0])
            hud.hide()
            hud.ensure_visible()
            self.assertTrue(hud.isVisible())
            hud.level = .4
            hud.pinned = True
            hud.reveal()
            self.assertTrue(hud.locator.isActive())
            self.assertFalse(hud.pinned)
            self.assertEqual(hud.mode, "live")
            self.assertEqual(hud.level, .4)
            self.assertTrue(hud.anim.isActive())
            hud.state("busy")
            self.assertIn("处理中", tray.setToolTip.call_args.args[0])
            self.assertFalse(hud.locator.isActive())
            hud.state("ready", "点击填入")
            hud.reveal()
            self.assertEqual(hud.status, "点击填入")
            self.assertFalse(hud.locator.isActive())
            hud.state("done", "已填入", 2200)
            hud.reveal()
            self.assertTrue(hud.back.isActive())
            toggle.assert_not_called()
            clip.assert_not_called()

    def test_status_shortcut_is_separate_from_f8(self):
        import ctypes
        import win32con
        keys = self.ui.keys
        with patch.object(ctypes.windll.user32, "RegisterHotKey", return_value=1) as register, \
             patch.object(ctypes.windll.user32, "UnregisterHotKey") as unregister:
            self.assertTrue(keys.register(keys.RECALL))
            register.assert_called_once_with(None, keys.RECALL, 0x4000 | win32con.MOD_CONTROL |
                                             win32con.MOD_SHIFT, win32con.VK_F8)
            self.ui.hud.idle()
            msg = ctypes.wintypes.MSG(message=win32con.WM_HOTKEY, wParam=keys.RECALL)
            self.assertTrue(keys.nativeEventFilter(b"windows_dispatcher_MSG", ctypes.addressof(msg))[0])
            app.processEvents()
            self.assertTrue(self.ui.hud.locator.isActive())
            self.assertEqual(self.ui.hud.mode, "idle")
            self.assertIsNone(self.ui.capture)
            keys.remove(keys.RECALL)
            unregister.assert_called_once_with(None, keys.RECALL)

    def test_capsule_lifecycle_does_not_show_review_or_copy_on_start(self):
        ui = self.ui
        ui.hide()
        with patch("main.QSystemTrayIcon.isSystemTrayAvailable", return_value=False), \
             patch.object(QApplication, "clipboard") as clipboard:
            ui.start_shell()
            try:
                self.assertFalse(ui.isVisible())
                self.assertTrue(ui.hud.isVisible())
                self.assertEqual(ui.hud.mode, "idle")
                self.assertTrue(ui.visibility_timer.isActive())
                self.assertTrue(ui.hud.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
                self.assertLess(ui.hud.width(), 80)
                clipboard.assert_not_called()
                ui.build_menu()
                self.assertIn("查看示例", [a.text() for a in ui.menu.actions()])
                ui.raise_window()
                self.assertTrue(ui.isVisible())
                ui.close()
                self.assertFalse(ui.isVisible())
                self.assertTrue(ui.hud.isVisible())
                self.assertFalse(ui.closed)
            finally:
                ui.shutdown()
            self.assertFalse(ui.visibility_timer.isActive())

    def test_stop_with_transient_missing_editor_pastes_once_after_recognition(self):
        ui = self.ui
        ui.delivery = "paste"
        ui.hide()
        rec = Recording(words=[Word(0, 700, "测试。")])
        ui.capture = SimpleNamespace(finish=lambda: rec)
        with patch("main.win32gui.GetForegroundWindow", return_value=98), \
             patch.object(ui.pool, "submit"), patch.object(QApplication, "clipboard") as system, \
             patch("insertion.keys_held", return_value=False), \
             patch.object(ui.inserter.focus, "current", return_value=None) as focus, \
             patch("insertion.paste_once", return_value=True) as paste:
            ui.stop()
            self.assertIsNone(ui.target)
            self.assertEqual(ui.input_window, 98)
            ui.completed(rec, *align(rec))
            self.assertTrue(ui.inserter.active)
            system.assert_not_called()
            focus.return_value = Editor(98, 77, (45,))
            system.return_value.ownsClipboard.return_value = True
            ui.inserter.advance()
            ui.inserter.advance()
            self.assertEqual(system.return_value.setMimeData.call_args.args[0].text(), "测试")
            paste.assert_called_once()
            self.assertEqual(ui.hud.message, "已填入")

    def test_auto_clipboard_selects_text_unless_there_is_a_real_target(self):
        ui = self.ui
        ui.delivery = "auto"
        ui.hide()
        with patch.object(QApplication, "clipboard") as system:
            clip = system.return_value
            rec = demo(False)
            rec.words = [Word(0, 1000, "请总结会议内容。")]
            rec.shots[0].label = "鼠标恰好停留的控件"
            ui.completed(rec, *align(rec))
            clip.setText.assert_called_once_with("请总结会议内容")
            clip.setImage.assert_not_called()
            self.assertFalse(ui.isVisible())
            self.assertEqual(ui.hud.message, "已复制文字")
            rec = repetitions()
            ui.completed(rec, *align(rec))
            clip.setImage.assert_called_once()
            self.assertFalse(clip.setImage.call_args.args[0].isNull())
            self.assertFalse(ui.isVisible())
            self.assertEqual(ui.hud.message, "已复制图文")
            ui.completed(Recording(), "", [])
            self.assertEqual(ui.hud.mode, "error")
            self.assertEqual(clip.setImage.call_count, 1)
            self.assertEqual(clip.setText.call_count, 1)

    def test_dictation_omits_only_the_final_period_before_review(self):
        ui = self.ui
        ui.delivery = "click"
        for raw, expected in [("第一句。第二句。", "第一句。第二句"), ("OK.", "OK"),
                              ("版本 1.2", "版本 1.2"), ("等一下...", "等一下..."),
                              ("然后呢？", "然后呢？"), ("好的！", "好的！")]:
            with self.subTest(raw=raw):
                rec = Recording(words=[Word(0, 500, raw)])
                ui.completed(rec, *align(rec))
                self.assertEqual(ui.edit.toPlainText(), expected)
                self.assertEqual(rec.words[0].text, raw)
        rec = demo()
        rec.words = [Word(340, 660, "看这里"), Word(660, 700, "。")]
        ui.completed(rec, *align(rec))
        self.assertEqual(ui.edit.toPlainText(), "看这里【A】")
        ui.edit.setPlainText("看这里【A】。")
        self.assertEqual(parts(ui.edit.toPlainText(), ui.refs, rec)[0], "看这里【A】。")

    def test_delayed_copy_and_explicit_click(self):
        ui = self.ui
        ui.delivery = "click"
        ui.hide()
        rec = repetitions()
        with patch.object(QApplication, "clipboard") as system:
            ui.completed(rec, *align(rec))
            self.assertEqual(ui.hud.mode, "ready")
            system.assert_not_called()
            QTest.mouseClick(ui.hud, Qt.MouseButton.LeftButton)
            system.return_value.setImage.assert_called_once()
            self.assertEqual(ui.hud.mode, "done")
            self.assertFalse(ui.isVisible())

    def test_true_volume_and_pointer_fade(self):
        ui = self.ui
        ui.hud.state("live")
        ui.hud.target = 1
        for _ in range(6):
            ui.hud.last_sample -= .04
            ui.hud.advance()
        self.assertGreater(ui.hud.history[-1], .9)
        ui.hud.target = 0
        for _ in range(45):
            ui.hud.last_sample -= .04
            ui.hud.advance()
        self.assertLess(max(ui.hud.history), .01)
        fx = ui.ink
        self.assertTrue(fx.windowFlags() & Qt.WindowType.WindowTransparentForInput)
        pt = app.primaryScreen().geometry().center()
        t = monotonic()
        with patch("floating.perf_counter", return_value=t):
            fx.pulse(pt)
            fx.follow(pt)
            fx.follow(pt+QPoint(8, 7))
            self.assertTrue(fx.isVisible())
            self.assertFalse(fx.grab().isNull())
        with patch("floating.perf_counter", return_value=t+1.0):
            fx.advance()
            self.assertFalse(fx.isVisible())
            self.assertFalse(fx.timer.isActive())

    def test_feedback_avoids_fullscreen_and_still_reaches_the_taskbar(self):
        fx = self.ui.ink
        screen = app.primaryScreen().geometry()
        corner = screen.bottomRight()
        fx.pulse(corner, True)
        bounds = fx.geometry()
        self.assertFalse(bounds.contains(screen))
        self.assertTrue(bounds.contains(corner))
        self.assertTrue(fx.dirty.contains(corner - bounds.topLeft()))
        fx.clear()
        fx.follow(corner - QPoint(12, 9), True)
        fx.follow(corner, True)
        self.assertTrue(fx.isVisible())
        self.assertEqual(fx.geometry(), bounds)
        fx.clear()

    def test_ten_free_circles_record_separately_without_blinking(self):
        ui = self.ui
        center = app.primaryScreen().geometry().center()
        ui.hud.move(0, 0)
        for poll in (12, 24):
            ui.ink.clear()
            cap = capture.Capture()
            cap.origin = 10
            cap.stream = SimpleNamespace(active=True)
            cap.elapsed = lambda: ms
            with self.subTest(poll=poll), patch.object(ui, "capture", cap), \
                 patch.object(ui, "pointer", SimpleNamespace(poll=lambda: [])), \
                 patch("main.QCursor.pos", side_effect=lambda: pos), \
                 patch.object(win32api, "GetCursorPos", side_effect=lambda: (x, y)), \
                 patch.object(capture, "grab", return_value=(None, 0, 0)), \
                 patch("floating.perf_counter", side_effect=lambda: 10+ms/1000):
                for ms in range(0, 5001, 4):
                    angle = ms*tau/500
                    x, y = round(506*cos(angle)), round(387*sin(angle))
                    pos = center + QPoint(round(x/2.5), round(y/2.5))
                    if ms % 40 == 0:
                        ui.tick()
                    if ms % poll == 0:
                        ui.poll_mouse()
                    if ms % 16 == 0 and ui.ink.timer.isActive():
                        ui.ink.advance()
                    if ms >= 200:
                        self.assertTrue(ui.ink.isVisible(), ms)
                        self.assertGreaterEqual(len(ui.ink.stroke), 2, ms)
                        if ms % poll == 0:
                            self.assertEqual(ui.ink.stroke[-1][1].toPoint(), pos)
                self.assertEqual([a.kind for a in cap.rec.actions], ["loop"]*10)
                ms += 250
                ui.ink.advance()
                self.assertFalse(ui.ink.isVisible())

    def test_passive_trail_ignores_sweeps_and_breaks_at_a_jump(self):
        fx = self.ui.ink
        center = app.primaryScreen().geometry().center()
        with patch("floating.perf_counter", side_effect=lambda: ms/1000):
            for ms in range(0, 360, 12):
                fx.follow(center+QPoint(ms, 0))
                self.assertFalse(fx.isVisible())
            for ms in range(600, 1800, 12):
                angle = ms*tau/1600
                fx.follow(center+QPoint(round(95*cos(angle)), round(85*sin(angle))))
                if ms >= 940:
                    self.assertTrue(fx.isVisible(), ms)
            ms += 12
            fx.follow(center-QPoint(260, 200))
            self.assertFalse(fx.stroke)
            self.assertFalse(fx.isVisible())

    def test_leaving_a_circle_in_a_straight_line_only_cuts_passive_ink(self):
        fx = self.ui.ink
        center = app.primaryScreen().geometry().center()
        for alt in (False, True):
            fx.clear()
            with patch("floating.perf_counter", side_effect=lambda: ms/1000):
                for ms in range(0, 601, 12):
                    angle = ms*tau/600
                    tip = center+QPoint(round(140*sin(angle)), round(-115*cos(angle)))
                    fx.follow(tip, alt)
                self.assertTrue(fx.isVisible())
                for dx in range(40, 241, 40):
                    ms += 12
                    fx.follow(tip+QPoint(dx, 0), alt)
                self.assertEqual(fx.isVisible(), alt)
                fx.end_stroke()
                self.assertFalse(fx.isVisible())

    def test_trail_has_fixed_origin_and_never_joins_a_jump_or_mouseup(self):
        fx = self.ui.ink
        center = app.primaryScreen().geometry().center()
        t = monotonic()
        with patch("floating.perf_counter", return_value=t):
            for n in range(9):
                fx.follow(center+QPoint(n*21, n), True)
                if fx.timer.isActive():
                    fx.advance()
                if n == 1:
                    self.assertTrue(fx.isVisible())
                    bounds = fx.geometry()
                if n > 1:
                    self.assertEqual(fx.geometry(), bounds)
            fx.follow(center-QPoint(110,15), True)
            self.assertEqual(len(fx.points), 1)
            self.assertFalse(fx.isVisible())
            fx.end_stroke()
            self.assertFalse(fx.points)
            fx.follow(center, False)
            self.assertFalse(fx.isVisible())

    def test_edit_and_reassign(self):
        ui = self.ui
        self.assertEqual(ui.scroll.verticalScrollBar().maximum(), 0)
        ui.cards[1].select(1)
        self.assertEqual(ui.refs[1].index, 0)
        ui.cards[1].name.setText("新位置")
        self.assertEqual(ui.refs[1].label, "新位置")
        ui.remove_ref(ui.refs[0])
        self.assertNotIn("【A】", ui.edit.toPlainText())
        ui.add_ref()
        self.assertEqual(len(ui.refs), 2)
        ui.discard()
        self.assertTrue(ui.rec.example)
        self.assertEqual(len(ui.cards), 2)

    def test_themes_and_forms_keep_draft_and_selection(self):
        from appearance import THEMES, MODES
        ui = self.ui
        ui.pick(1)
        text = "🎧 " + ui.edit.toPlainText()
        ui.edit.setPlainText(text)
        ui.cards[1].name.setText("按钮位置")
        for key in THEMES:
            ui.apply_theme(key)
            for mode in MODES:
                ui.set_form(mode)
                self.assertEqual(ui.edit.toPlainText(), text)
                self.assertEqual(ui.cards[1].name.text(), "按钮位置")
                self.assertEqual(ui.selected, 1)
                self.assertEqual(ui.hud.form, mode)
                self.assertIs(ui.hud.theme, THEMES[key])
                self.assertEqual(len(ui.edit.extraSelections()), 2)
                ui.hud.state("live")
                ui.hud.meter(4750, .26, ui.rec.shots)
                self.assertEqual((ui.hud.seconds, ui.hud.mark_count), (4, 1))
                self.assertEqual(len(ui.hud.frames), int(mode == "timeline"))
                self.assertFalse(ui.hud.grab().isNull())
                ui.hud.idle()
                self.assertFalse(ui.hud.frames)

    def test_pick_by_token_change_frame_and_undo(self):
        ui = self.ui
        token = ui.edit.extraSelections()[1]
        cursor = token.cursor
        cursor.setPosition(cursor.selectionStart()+1)
        QTest.mouseClick(ui.edit.viewport(), Qt.MouseButton.LeftButton,
                         pos=ui.edit.cursorRect(cursor).center())
        self.assertEqual(ui.selected, 1)
        self.assertIs(ui.stack.currentWidget(), ui.cards[1])
        self.assertEqual(ui.wave.pos, ui.refs[1].time)
        ui.film.tiles[0].click()
        self.assertEqual(ui.refs[1].index, 0)
        ui.undo_change()
        self.assertEqual(ui.refs[1].index, 1)

    def test_preview_requires_click_and_replacement_only_sends_one_image(self):
        ui = self.ui
        ui.hide()
        ui.delivery = "preview"
        rec = demo()
        with patch.object(QApplication, "clipboard") as clip, patch.object(ui.inserter, "begin") as begin, \
             patch.object(ui.inserter.focus, "current", return_value=None), \
             patch("main.win32gui.GetForegroundWindow", return_value=72):
            ui.completed(rec, *align(rec))
            self.assertTrue(ui.peek.isVisible())
            self.assertFalse(ui.isVisible())
            self.assertTrue(ui.peek.windowFlags() & Qt.WindowType.WindowDoesNotAcceptFocus)
            ui.quick_adjust(0, 1)
            self.assertEqual(ui.refs[0].index, 1)
            begin.assert_not_called()
            ui.peek.send.click()
            self.assertEqual(len(begin.call_args.args[1]), 2)
            self.assertFalse(ui.peek.isVisible())
            ui.quick_review(True)
            ui.peek.send.click()
            payload = begin.call_args.args[1]
            self.assertEqual(len(payload), 1)
            self.assertIsInstance(payload[0], QImage)
            clip.assert_not_called()

    def test_capsule_can_change_mid_animation(self):
        h = self.ui.hud
        h.idle()
        with patch("floating.motion_enabled", return_value=True):
            h.state("live")
            h.morph.setCurrentTime(80)
            width = h.shell_size()[0]
            self.assertTrue(h.IDLE[0] < width < h.LIVE[0])
            h.state("busy")
            self.assertAlmostEqual(h.shell_size()[0], width)
            h.state("done", "已填入", 2000)
            # Wait for the animation itself. A fixed delay is too short on a busy machine.
            deadline = monotonic()+3
            while h.morph.state() != h.morph.State.Stopped and monotonic() < deadline:
                QTest.qWait(20)
            self.assertEqual(h.shell_size(), h.goal)
            self.assertTrue(h.back.isActive())
        with patch("floating.motion_enabled", return_value=False):
            h.idle()
            self.assertEqual(h.shell_size(), h.IDLE)

    def test_scrub_draws_only_completed_stroke(self):
        ui = self.ui
        first = ui.cards[0].prev
        whole = first.image.copy()
        ui.seek_to(680, False)
        self.assertNotEqual(first.image, whole)
        self.assertNotEqual(first.image, ui.rec.shots[0].image)
        self.assertEqual(ui.cards[1].prev.image, ui.rec.shots[1].image)
        ui.seek_to(2400, True)
        self.assertEqual(first.image, whole)
        self.assertEqual(ui.wave.pos, 2400)

    def test_group_edit_and_undo(self):
        rec = repetitions()
        ui = self.ui
        ui.display(rec, *align(rec))
        ui.seek_to(630, True)
        self.assertEqual(ui.cards[0].last_frame, (1, 630))
        ui.regroup(ui.refs[0], None)
        self.assertEqual(len(ui.cards), 4)
        ui.undo_change()
        self.assertEqual(len(ui.cards), 2)
        self.assertEqual(ui.wave.owners[id(rec.actions[2])], "A")
        ui.regroup(ui.refs[1], ui.refs[0])
        self.assertEqual(len(ui.cards), 1)
        self.assertEqual(ui.refs[0].members, [0, 1, 2, 3])

    def test_side_button_binding_updates_pointer_and_preference(self):
        ui = self.ui
        with patch.object(ui, "pointer") as pointer, patch.object(ui, "prefs") as prefs, \
             patch.object(ui, "running", True):
            ui.side_button = 2
            ui.build_menu()
            choices = ui.side_menu
            self.assertIn(choices.menuAction(), ui.menu.actions())
            self.assertEqual([a.isChecked() for a in choices.actions()], [True, False])
            choices.actions()[1].trigger()
            pointer.set_side_button.assert_called_once_with(1)
            prefs.setValue.assert_called_once_with("recordSide", 1)
            self.assertEqual(ui.side_button, 1)
            ui.build_menu()
            self.assertIn(choices.menuAction(), ui.menu.actions())
            self.assertEqual([a.isChecked() for a in choices.actions()], [False, True])

    def test_short_side_tap_stays_live_despite_second_down_up_pair(self):
        ui = self.ui
        with patch.object(capture.ctypes, "WinDLL"), patch.object(sd, "RawInputStream"), \
             patch.object(sd, "query_devices", return_value={"default_samplerate": 16000}), \
             patch.object(ui.keys, "register", return_value=True), patch.object(ui.pool, "submit"):
            pointer = capture.Pointer()
            def deliver(*times):
                for i, ms in enumerate(times):
                    pointer.buffer[i] = capture.PointerSample(ms, 0, 0, 7, 0)
                pointer.lib.readPointer.return_value = len(times)
                ui.poll_mouse()
            with patch.object(ui, "pointer", pointer):
                deliver(1000)
                active = ui.capture
                self.assertIsNotNone(active)
                self.assertEqual(ui.hud.mode, "live")
                # The microphone has started before the second event is drained.
                deliver(1203)
                self.assertIs(ui.capture, active)
                self.assertFalse(active.rec.actions)
                deliver(1700)
                self.assertIsNone(ui.capture)
                self.assertEqual(ui.hud.mode, "busy")
                ui.set_busy(False)
                deliver(1841)
                self.assertIsNone(ui.capture)
                # A new recording can also get both reports in one poll.
                deliver(2500, 2531)
                self.assertIsNotNone(ui.capture)
                self.assertEqual(ui.hud.mode, "live")
                ui.cancel()
            pointer.close()

    def test_side_debounce_leaves_strokes_and_next_press_alone(self):
        with patch.object(capture.ctypes, "WinDLL"):
            pointer = capture.Pointer(1)
            rows = [(0, 7), (31, 7), (80, 1), (90, 2), (110, 3), (140, 7), (299, 7), (300, 7)]
            for i, (ms, phase) in enumerate(rows):
                pointer.buffer[i] = capture.PointerSample(ms, 0, 0, phase, 0)
            pointer.lib.readPointer.return_value = len(rows)
            self.assertEqual([p[0] for p in pointer.poll()], [7, 1, 2, 3, 7])
            pointer.set_side_button(2)
            pointer.buffer[0] = capture.PointerSample(325, 0, 0, 7, 0)
            pointer.lib.readPointer.return_value = 1
            self.assertEqual([p[0] for p in pointer.poll()], [7])
            pointer.close()

    def test_side_button_toggles_while_alt_left_only_draws(self):
        ui = self.ui
        ui.ink.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen)
        image = demo().shots[0].image
        with patch.object(sd, "RawInputStream"), \
             patch.object(sd, "query_devices", return_value={"default_samplerate": 16000}), \
             patch.object(capture, "grab", return_value=(image, 0, 0)), \
             patch.object(ui.keys, "register", return_value=True), \
             patch.object(ui.pool, "submit") as submit:
            ui.mouse_event(1, True, monotonic(), 20, 620)
            ui.mouse_event(3, True, monotonic(), 20, 620)
            self.assertIsNone(ui.capture)
            submit.assert_not_called()
            ui.mouse_event(7, False, monotonic(), 0, 0)
            cap = ui.capture
            self.assertIsNotNone(cap)
            base = cap.start_time
            ui.mouse_event(1, True, base+.01, 20, 620)
            ui.mouse_event(3, True, base+.04, 20, 620)
            self.assertIs(ui.capture, cap)
            self.assertEqual(cap.rec.actions, [])
            self.assertFalse(cap.rec.trace)
            samples = demo().actions[0].points
            for i, (t, x, y) in enumerate(samples):
                phase = 1 if i == 0 else 3 if i == len(samples)-1 else 2
                ui.mouse_event(phase, True, base+t/1000, x, y)
            self.assertIs(ui.capture, cap)
            for phase, when in ((1, 1.50), (3, 1.54)):
                ui.mouse_event(phase, False, base+when, 180, 260)
            for phase, when in ((1, 2), (3, 2.1)):
                ui.mouse_event(phase, True, base+when, 50, 60)
            self.assertIs(ui.capture, cap)
            ui.mouse_event(7, False, base+2.2, 0, 0)
            self.assertIsNone(ui.capture)
            rec = submit.call_args.args[1]
            self.assertEqual([a.kind for a in rec.actions], ["circle", "click"])
            self.assertEqual(rec.actions[1].start, 1500)
            self.assertEqual(ui.hud.mode, "busy")
            self.assertFalse(ui.isVisible())
            ui.mouse_event(7, False, base+2.3, 0, 0)
            self.assertIsNone(ui.capture)

    @unittest.skipUnless(os.getenv("POINTCUE_TEST_MODELS"), "enable offline ASR + OCR integration test explicitly")
    def test_mocked_hardware_real_models(self):
        ui, fixture = self.ui, demo(False)
        pos = [0, 0]
        def grab(x, y):
            shot = fixture.shots[int(x >= 640)]
            return shot.image, shot.left, shot.top
        with patch.object(sd, "RawInputStream") as stream, \
             patch.object(sd, "query_devices", return_value={"default_samplerate": fixture.rate}), \
             patch.object(capture, "grab", side_effect=grab), \
             patch.object(win32api, "GetCursorPos", side_effect=lambda: tuple(pos)), \
             patch.object(ui.keys, "register", return_value=True), \
             patch("main.QMessageBox.information") as info, \
             patch.object(QApplication, "clipboard") as system:
            ui.delivery = "auto"
            ui.toggle()
            ui.sample.stop()
            self.assertTrue(ui.hud.isVisible())
            ui.cancel()
            self.assertTrue(ui.rec.example)
            self.assertFalse(ui.isVisible())
            self.assertEqual(ui.hud.mode, "idle")
            system.assert_not_called()
            ui.toggle()
            ui.sample.stop()
            callback = stream.call_args.kwargs["callback"]
            cap = ui.capture
            for t, x, y in fixture.trace:
                start = round(t*fixture.rate/1000)*2
                samples = fixture.audio[start:round((t+40)*fixture.rate/1000)*2]
                callback(samples, len(samples)//2, SimpleNamespace(currentTime=t/1000, inputBufferAdcTime=t/1000),
                         SimpleNamespace(input_overflow=False))
                cap.elapsed = lambda: t
                pos[:] = x, y
                cap.tick()
            ui.stop()
            self.assertFalse(ui.save.isEnabled())
            deadline = monotonic()+150
            while ui.busy and monotonic() < deadline:
                app.processEvents()
                sleep(.02)
            self.assertFalse(ui.busy)
            self.assertFalse(ui.isVisible())
            system.return_value.setImage.assert_called_once()
            self.assertFalse(info.called, str(info.call_args))
            self.assertTrue(ui.save.isEnabled())
            self.assertEqual(ui.rec.audio, fixture.audio)
            self.assertEqual([ref.index for ref in ui.refs], [0, 1])
            self.assertIn("这个【A】", ui.edit.toPlainText())
            self.assertIn("这里【B】", ui.edit.toPlainText())
            self.assertEqual(ui.refs[0].label, "发布文章")
            self.assertIn("分享", ui.refs[1].label)
            result = board(ui.edit.toPlainText(), ui.refs, ui.rec)
            self.assertFalse(result.isNull())
            print(ui.models.device, prompt(ui.edit.toPlainText(), ui.refs))
            if os.getenv("POINTCUE_SAMPLE"):
                self.assertTrue(result.save(os.environ["POINTCUE_SAMPLE"]))


class LookTests(unittest.TestCase):
    """The shape is shared by the logo, the capsule and every mark, so check it once."""
    def setUp(self):
        self.ui = VirtualWindow(False)
        self.ui.raise_window()
        app.processEvents()

    def tearDown(self):
        self.ui.close()
        app.processEvents()

    def test_pin_touches_the_stroke_from_outside_and_stays_in_the_picture(self):
        from face import REACH, pin, pin_spot
        bounds, middle = QRectF(0, 0, 640, 340), QPointF(320, 170)
        for degree in range(0, 360, 15):
            a = math.radians(degree)
            anchor = middle+QPointF(120*math.cos(a), 80*math.sin(a))
            center = pin_spot(anchor, middle, 19, bounds)
            away = anchor-center
            length = math.hypot(away.x(), away.y())
            self.assertAlmostEqual(length, REACH*19, 3)
            body = pin(center, 19, away)
            self.assertTrue(body.contains(center+away*.97))
            self.assertFalse(body.contains(center+away*1.05))
            self.assertFalse(body.contains(middle))
        for anchor in (QPointF(637, 3), QPointF(2, 338), QPointF(320, 1)):
            center = pin_spot(anchor, middle, 19, bounds)
            self.assertTrue(bounds.contains(pin(center, 19, anchor-center).boundingRect()))

    def test_smoothing_keeps_ends_and_the_original_path(self):
        from visuals import smooth, stroke_path
        raw = [QPointF(round(200+90*math.cos(i/9)), round(150+60*math.sin(i/9))) for i in range(50)]
        relaxed = smooth(raw)
        self.assertEqual((relaxed[0], relaxed[-1]), (raw[0], raw[-1]))
        for pt in relaxed:
            self.assertLess(min(math.hypot(pt.x()-q.x(), pt.y()-q.y()) for q in raw), 6)
        self.assertTrue(stroke_path([]).isEmpty())
        self.assertEqual(stroke_path(raw).currentPosition(), raw[-1])

    def test_eyes_follow_lean_and_sleep_without_repainting(self):
        h = self.ui.hud
        with patch("floating.motion_enabled", return_value=True), \
             patch("floating.QCursor.pos", return_value=QPoint(5, 5)) as pos, \
             patch("floating.perf_counter", return_value=50.) as clock:
            h.idle()
            h.morph.stop()
            h.blend = 1.
            home = h.frameGeometry().center()

            def settle(offset, seconds=1.):
                pos.return_value = home+QPoint(*offset)
                h.face.next_blink = 1e9
                for _ in range(round(seconds*30)):
                    clock.return_value += 1/30
                    moved = h.watch(clock.return_value)
                return moved

            self.assertFalse(settle((-600, -500)))
            self.assertLess(h.face.x, -.6)
            self.assertGreater(h.face.corners[0], .95)
            self.assertFalse(settle((600, -500)))
            self.assertGreater(h.face.x, .6)
            self.assertGreater(h.face.corners[1], .95)
            self.assertLess(h.face.corners[0], .05)
            self.assertFalse(settle((600, -500), 27))
            self.assertEqual(h.face.mood, "doze")
            settle((590, -500))
            self.assertEqual(h.face.mood, "open")
            h.state("done", "已填入")
            settle((590, -500))
            self.assertEqual(h.face.mood, "happy")
        self.ui.shutdown()
        self.assertFalse(h.life.isActive())

    def test_pins_never_enter_the_text_and_backspace_takes_a_whole_one(self):
        ui = self.ui
        text = ui.edit.toPlainText()
        self.assertEqual(text, "把这个【A】按钮移到这里【B】，颜色保持不变。")
        first = ui.edit.extraSelections()[0]
        cursor = first.cursor
        cursor.setPosition(cursor.selectionEnd())
        ui.edit.setTextCursor(cursor)
        QTest.keyClick(ui.edit, Qt.Key.Key_Backspace)
        self.assertEqual(ui.edit.toPlainText(), text.replace("【A】", ""))
        QTest.keyClick(ui.edit, Qt.Key.Key_Backspace)
        self.assertEqual(ui.edit.toPlainText(), text.replace("个【A】", ""))
        ui.edit.undo()
        ui.edit.undo()
        self.assertEqual(ui.edit.toPlainText(), text)

    def test_slime_wobbles_then_rests_and_only_changes_what_is_shown(self):
        ui, h = self.ui, self.ui.hud
        ui.apply_theme("slime")
        self.assertEqual((h.theme.material, ui.ink.theme.material), ("slime", "slime"))
        with patch("floating.motion_enabled", return_value=True), \
             patch("floating.QCursor.pos", return_value=QPoint(5, 5)), \
             patch("floating.perf_counter", return_value=90.) as clock:
            h.idle()
            h.morph.stop()
            h.blend = 1.
            self.assertLess(h.width(), 80)
            peak = 0.
            for i in range(120):
                clock.return_value += 1/30
                h.face.next_blink = 1e9
                moved = h.watch(clock.return_value)
                peak = max(peak, abs(h.squash[0]))
                self.assertFalse(h.grab().isNull())
            self.assertGreater(peak, .04)
            self.assertFalse(moved)
            self.assertLess(abs(h.squash[0]), .01)
            h.state("live")
            h.meter(900, .4, ui.rec.shots[:1])
            self.assertGreater(h.squash[1], 0)
            h.state("done", "已填入")
            # The state keeps its plain name. Only the wording on the body differs.
            self.assertEqual((h.message, h.status, h.words()), ("已填入", "已填入", "告。已填入"))
        ui.apply_theme("night")
        self.assertEqual(h.words(), "已填入")
        self.assertFalse(h.wobble(1.))

    def test_resting_capsule_moves_in_step_with_the_screen_and_then_idles(self):
        from floating import even_pace
        self.assertEqual([even_pace(r) for r in (50, 60, 75, 120, 143.98, 165, 240)], [20, 17, 13, 17, 14, 12, 12])
        h = self.ui.hud
        with patch.object(h, "watch", return_value=True):
            h.breathe()
            self.assertEqual(h.life.interval(), even_pace(h.screen().refreshRate()))
        with patch.object(h, "watch", return_value=False):
            for _ in range(20):
                h.breathe()
            self.assertLess(h.life.interval(), 33)
            h.breathe()
            self.assertEqual(h.life.interval(), 33)
        # The area around the body still catches a click after the shadow comes from the cache.
        h.blend = 1.
        shot = h.grab().toImage()
        self.assertGreater(shot.pixelColor(shot.width()//2, round(3.5*h.devicePixelRatioF())).alpha(), 0)

    def test_slime_hits_its_skin_and_the_edge_of_the_screen(self):
        from jelly import Jelly
        box, down = (40., 30., 1500., 830.), ((0., .85), [0., 0., 1., 1.])
        j, still = Jelly(), Jelly()
        skin, depth = [], []
        for _ in range(140):
            moving = j.advance(1/71, *down, box)
            skin.append(j.skin[2])
            depth.append(j.at[1])
        # It runs in too deep, bulges the side it hits, comes back and settles.
        self.assertGreater(max(depth), j.at[1]+.1)
        self.assertGreater(max(skin), 2.)
        self.assertLess(min(skin[skin.index(max(skin)):]), j.skin[2]-.1)
        self.assertFalse(moving)
        still.grab(QPointF(1080, 400), QPointF(1080, 400))
        for n in range(20):
            still.grab(QPointF(), QPointF(1080+n*20, 400))
            still.advance(1/71, (0., 0.), [0.]*4, box)
        self.assertLess(still.place[0], 1080+19*20-40)  # The body trails the hand.
        self.assertGreater(still.stretch[0], .05)
        still.release()
        seen = []
        while still.advance(1/71, (0., 0.), [0.]*4, box) and len(seen) < 300:
            seen.append(still.place[0] if still.place else seen[-1])
        self.assertLess(len(seen), 200)
        self.assertGreater(max(seen), 1492.)    # It reaches the edge
        self.assertLess(seen[-1], 1490.)        # and bounces off it.
        still.grab(QPointF(1400, 400), QPointF(1900, 400))  # Held past the edge it waits there and rests.
        self.assertFalse([still.advance(1/71, (0., 0.), [0.]*4, box) for _ in range(140)][-1])
        still.release()
        still.advance(1/71, (0., 0.), [0.]*4, box)
        self.assertIsNone(still.place)

    def test_a_dropped_picture_is_reported(self):
        for dropped, message in ((True, "只填了文字"), (False, "已填入")):
            self.ui.inserter.dropped = dropped
            self.ui.inserted(True, 1)
            self.assertEqual(self.ui.hud.message, message)

    def test_header_logo_follows_the_theme(self):
        from appearance import THEMES
        from face import MINT
        slime = THEMES["slime"]
        self.assertEqual({slime.shell, slime.primary, slime.accent, slime.trail}, {slime.shell})
        for key, body in (("slime", slime.shell), ("day", MINT), ("night", MINT)):
            self.ui.apply_theme(key)
            shot = self.ui.brand.grab().toImage()
            self.assertEqual(shot.width(), round(30*self.ui.brand.devicePixelRatioF()))
            self.assertEqual(shot.pixelColor(shot.width()//2, shot.height()*3//4).name(), QColor(body).name())

    def test_retired_look_falls_back_and_doubt_opens_the_frames(self):
        from appearance import THEMES
        ui = self.ui
        ui.apply_theme("paper")
        self.assertIs(ui.theme, THEMES["night"])
        self.assertIs(ui.hud.theme, THEMES["night"])
        ui.flip_theme()
        self.assertIs(ui.theme, THEMES["day"])
        self.assertTrue(ui.rail.isHidden())
        ui.refs[1].uncertain = True
        ui.rebuild()
        self.assertEqual(ui.selected, 1)
        self.assertFalse(ui.rail.isHidden())
        ui.select_ref(0)
        self.assertTrue(ui.rail.isHidden())
        ui.flip_frames()
        ui.select_ref(1)
        ui.select_ref(0)
        self.assertFalse(ui.rail.isHidden())


if __name__ == "__main__":
    unittest.main(verbosity=2)
