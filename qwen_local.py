"""Offline Qwen transcription with a separate CTC timing pass for gestures."""

import base64
from concurrent.futures import ThreadPoolExecutor
from difflib import SequenceMatcher
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading

from timeline import Word

ROOT = Path(__file__).resolve().parent
ASSETS = Path(os.getenv("POINTCUE_SENSEVOICE", ROOT / ".asr-eval"))
# Next to the timing model first, then where T3 keeps the same file.
_LOCAL = ASSETS / "Qwen3-ASR-0.6B-Q8_0.gguf"
GGUF = Path(os.getenv("POINTCUE_QWEN_GGUF") or (
    _LOCAL if _LOCAL.is_file() else Path.home() / ".t3-desktop/userdata/speech/models" / _LOCAL.name))


def runtime():
    if os.getenv("POINTCUE_TRANSCRIBE_JS"):
        return Path(os.environ["POINTCUE_TRANSCRIBE_JS"])
    module = Path("node_modules/transcribe-cpp/dist/index.js")
    local = ROOT / module
    if local.exists():
        return local
    # The preinstalled runtime is read-only. No dependency on a running T3 session.
    versions = Path.home() / ".t3/runtime/versions"
    return next((p / module for p in sorted(versions.glob("*"), reverse=True)
                 if (p / module).is_file()), local)


def align_chars(text, anchors, duration):
    """Transfer matched CTC onsets. Only interpolate in unmatched spans."""
    src = [(i, c.lower()) for i, c in enumerate(text) if c.isalnum()]
    dest = [(c.lower(), ms) for c, ms in anchors if c.isalnum()]
    matcher = SequenceMatcher(None, [c for _, c in src], [c for c, _ in dest], autojunk=False)
    onsets = {}
    for i, j, count in matcher.get_matching_blocks():
        for k in range(count):
            onsets[i+k] = min(duration, max(0, dest[j+k][1]))
    # Align punctuation with the preceding word, never stretch a short
    # demonstrative across seconds of silence just because a pause followed.
    times = {}
    left, start = -1, 0
    for right, t in [*onsets.items(), (len(src), duration)]:
        n = right-left-1
        begin = max(start, t-n*175) if left < 0 else start
        for k in range(n):
            onsets[left+1+k] = min(t, begin+min(175, (t-begin)//max(1, n))*k)
        left, start = right, min(duration, t+125)
    for k, (i, _) in enumerate(src):
        t = onsets[k]
        end = min(t+190, onsets.get(k+1, duration))
        times[i] = (t, max(t, end))
    words = []
    last = 0
    for i, c in enumerate(text):
        t, end = times.get(i, (last, last))
        words.append(Word(t, end, c))
        last = end
    return words


class QwenLocal:
    def __init__(self, cpu=False):
        node = shutil.which("node")
        js = runtime()
        if not node or not GGUF.is_file() or not js.is_file() or not (ASSETS / "model.int8.onnx").exists():
            raise FileNotFoundError("缺少本地 Qwen 或时间戳模型")
        self.process = subprocess.Popen(
            [node, str(ROOT / "qwen_bridge.mjs"), str(js), str(GGUF)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            # Integer dot products decode faster on Intel. ggml leaves them off on Windows.
            env={**os.environ, "GGML_VK_FORCE_MMVQ": "1", **({"POINTCUE_CPU": "1"} if cpu else {})},
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        self.responses = queue.Queue()
        threading.Thread(target=self._read, name="qwen-results", daemon=True).start()
        self.executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="ctc")
        try:
            if (ASSETS / "packages").is_dir() and str(ASSETS / "packages") not in sys.path:
                sys.path.insert(0, str(ASSETS / "packages"))
            import sherpa_onnx
            self.ctc = sherpa_onnx.OfflineRecognizer.from_sense_voice(
                model=str(ASSETS / "model.int8.onnx"), tokens=str(ASSETS / "tokens.txt"),
                language="zh", use_itn=True, num_threads=8)
            self.device = self._get(40)["device"]
        except Exception:
            self.close()
            raise

    def _read(self):
        try:
            for line in self.process.stdout:
                if line.startswith(b"{"):
                    self.responses.put(json.loads(line))
        finally:
            self.responses.put({"error": "本地 Qwen 进程已退出"})

    def _get(self, timeout):
        msg = self.responses.get(timeout=timeout)
        if "error" in msg:
            raise RuntimeError(msg["error"])
        return msg

    def _timing(self, audio):
        anchors = []
        # Keep long clips inside the CTC encoder's context.
        for offset in range(0, len(audio), 16000*25):
            stream = self.ctc.create_stream()
            stream.accept_waveform(16000, audio[offset:offset+16000*25])
            self.ctc.decode_stream(stream)
            result = stream.result
            for token, stamp in zip(result.tokens, result.timestamps):
                ms = int(round(offset/16 + stamp*1000))
                anchors.extend((c, ms) for c in token if c.isalnum())
        return anchors

    def transcribe(self, audio, offset=0):
        timing = self.executor.submit(self._timing, audio)
        payload = base64.b64encode(audio.astype("<f4", copy=False).tobytes())
        self.process.stdin.write(payload+b"\n")
        self.process.stdin.flush()
        response = self._get(75)
        text = response["text"].strip()
        anchors = timing.result(timeout=35)
        if not anchors:
            # Qwen invents filler words for noise. The CTC model has to hear speech too.
            return []
        if not text:
            raise ValueError("没有得到可对齐的文字")
        return [Word(w.start+offset, w.end+offset, w.text)
                for w in align_chars(text, anchors, round(len(audio)/16))]

    def close(self):
        self.executor.shutdown(wait=False, cancel_futures=True)
        if self.process.poll() is None:
            self.process.terminate()
        self.process.wait(timeout=5)
        self.process.stdin.close()
        self.process.stdout.close()
