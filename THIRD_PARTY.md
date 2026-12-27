# 组件与来源

- base/ 为 Rime Voice contributors 的 rime-voice-ibus 0.1.0，按 MIT 许可随附。见[原许可](base/usr/share/doc/rime-voice-ibus/LICENSE)和[版权声明](base/usr/share/doc/rime-voice-ibus/copyright)。其中原版 README 仅供追溯，安装本项目请使用仓库根目录的教程。
- [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx) 与 sherpa-onnx-core 使用 PyPI 2.0.4 对应的 Linux x86_64 wheel。组件使用 Apache-2.0 许可，依赖许可见原发行包。
- [识别模型下载](https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-int8-2025-09-09.tar.bz2)来自 sherpa-onnx ASR 模型发行页，转换来源为 [WSYue-ASR](https://huggingface.co/ASLP-lab/WSYue-ASR/tree/main/sensevoice_small_yue)。源码仓库不托管模型。完整版含上游转换的 int8 模型和词表，使用上游发布的文件。模型页面标注 Apache-2.0，见[许可全文](LICENSE-Apache-2.0.txt)。
- [在线语音接口](https://docs.volcengine.com/docs/doubao-voice/bidirectional-streaming-automatic-speech-recognition-websocket?lang=zh)由火山引擎提供。使用者自行开通及承担费用。

以上第三方许可各自适用于对应组件。
