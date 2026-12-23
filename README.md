# 指述 · PointCue

边说边指的输入方式。对着屏幕说“把这个按钮移到这里”，鼠标顺手画个圈、指一下，文字和截图就一起填进输入框，每个“这个”都标好说的是哪一处。

[![点开看 52 秒的宣传片](promo/cover.png)](promo/PointCue-promo.mp4)

## 怎么用

1. 按一下**鼠标侧键**，开始说话。
2. 说到“这个”“这里”时，鼠标绕着它**画个圈**，不用按任何键。想指准一个点，用 **Alt＋右键** 拖一个箭头。
3. 再按一下侧键。文字和标好【A】【B】的截图会填进你正在用的输入框，看一眼，自己点发送。

语音在本机识别，录音和截图不自动上传。

## 安装

需要 Windows 11、Python 3.13 和 Node.js。

```powershell
pip install -r requirements.txt
npm ci --ignore-scripts
```

再下载两个语音模型，把这三个文件放进项目里的 `.asr-eval` 文件夹，没有就新建一个：

| 推荐模型 | 下载这些文件 | 大小 |
| --- | --- | --- |
| [Qwen3-ASR 0.6B](https://huggingface.co/handy-computer/Qwen3-ASR-0.6B-gguf/tree/main)，把话转成文字 | `Qwen3-ASR-0.6B-Q8_0.gguf` | 850 MB |
| [SenseVoiceSmall](https://huggingface.co/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/tree/main)，对准每个字的时间 | `model.int8.onnx`、`tokens.txt` | 240 MB |

最后双击 `PointCue.cmd`。

外观、标记整个窗口、连拍、核对导出和全部快捷键，也都在[使用说明](docs/使用说明.md)里。

## 许可证

代码和说明用 [MIT](LICENSE)，随便用、随便改。
