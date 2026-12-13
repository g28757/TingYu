# Using TingYu on Windows

[English overview and setup](../README.en.md) · [中文使用指南](guide.zh-CN.md) · [Models and build files](models.md)

TingYu types into the application that had focus when dictation started. The interface is in Simplified Chinese. The labels below match the controls in the app.

## First session

1. Open **听屿** from the desktop or the Windows tray. In **设置** (Settings), choose **麦克风** (Microphone) and wait for the local engine to finish loading.
2. Open Notepad and put the caret where the text should go. Hold **Ctrl + Win**. You can use either Windows key.
3. The orange ring means the device is opening. Start speaking when the waveform turns green and **可以说话了** appears. For example, try “用 Python 读取这个 JSON 文件” and then an English sentence.
4. Pause briefly between phrases. The preview may change while you speak. Only completed phrases are inserted. Release either key to stop capture.
5. To review the result before pasting, turn off automatic insertion or use **按住听写** on the main screen. You can copy the result manually.

You can hold the shortcut across several phrases or press it again while the previous utterance is still being decoded. Each hold has its own audio timeline. The app delivers the completed text in order. If focus leaves the original control, automatic insertion stops to help prevent text from appearing in the wrong place.

Closing the main window leaves the app in the tray. Open it again from the desktop shortcut or tray icon. Change **全局快捷键** if another app also uses Ctrl + Win. The floating indicator follows the light or dark appearance of the foreground window. You can adjust **悬浮窗透明度** between 0% and 85%. While the indicator is visible, the app samples the brightness of a few points in the foreground window. It does not store screenshots.

## Missing beginnings or slow microphones

The microphone starts with each press. The app does not listen in the background or keep a rolling buffer before a press. It prioritizes shared-mode WASAPI capture and can fall back to PortAudio before any audio has arrived. Releasing the key stops data delivery immediately. Windows may still show a microphone indicator briefly while the driver closes.

On the test laptop, two starts of a DJI Mic Mini 2 Bluetooth hands-free channel took 750 and 870 ms to deliver the first packet. Two measurements on the earlier path took 785 and 906 ms. The ranges overlap. The green indicator follows the actual first packet, so wait for it even if a previous session was quicker.

- If the beginning is missing from **麦克风原声** (Microphone original), the device did not deliver it to the app. Wait for readiness, move the microphone closer or try a wired input.
- If the original is clear but **识别用音频** (Audio sent for transcription) has a gap, try **重新处理** (Reprocess) in **录音回放**. It uses the recorded filtering mode, the current algorithm and an independent CPU speech detector. An Only me recording needs the current speaker profile. The sample is temporary and is never submitted for transcription or training by this action.
- If both tracks sound right, inspect the recognized text. Check fixed replacements and the vocabulary for the target app before adding a correction.

The device list refreshes when hardware changes. A manually selected input is remembered using its Windows endpoint identifier. Disconnecting a selected device makes the next hold use the system default until the original returns. A disconnection during a hold can end that recording. The app does not silently change microphones in the middle of a phrase.

## Choose the speaker and noise settings

| Chinese label | When to use it | What to expect |
| --- | --- | --- |
| 跟随麦克风 | You switch microphones often | The default selects near-field priority for names containing “DJI Mic” and the selected enhancement mode otherwise. |
| 近讲优先 | A lapel or close microphone in a room with conversation | Uses acoustic cues to favor nearby speech. No enrollment is required. Distance estimates are imperfect. |
| 只听我 | More than one person may be close to the microphone | Uses a saved voice profile, target-speaker separation and an additional speaker check. Very short sounds can still be rejected. |
| 不筛选 | Quiet room, or you want all voices | Disables speaker selection so you can choose microphone enhancement independently. |

Under **管理我的声音** (Manage my voice), make three 20–30 second recordings with the microphone you plan to use. Try a normal reading, a quieter reading and a set of short questions or phrases. You can keep up to six samples. **按住试说** lets you test a phrase of up to eight seconds before saving. The test does not transcribe or store that phrase. **保存并开启只听我** saves the profile and enables Only me. Use **删除档案** to remove it.

A weak syllable can be reconsidered when adjacent speech is confidently matched. The app checks the same interval before and after separation. This does not guarantee that it will keep every word or remove a second person speaking over you.

With speaker filtering off, **智能增强** adapts to noise and checks for low-frequency wind, impacts and delayed reflections. **强降噪** uses GTCRN and can weaken quiet consonants. Try **原声** if another device already removes noise. The app does not capture system playback for echo cancellation.

## Transcription and punctuation

The default **FireRedASR2 + Qwen3-ASR** option in **定稿模型** runs the two decoders in parallel. It uses a separate SenseVoice pass for timing and candidate evidence when available. It protects vocabulary, numbers, negations and technical spellings when combining disagreements. The deployed Qwen runtime did not provide usable word confidence scores, so the fusion step does not assign invented scores to Qwen words.

The **Qwen3-ASR 1.7B** option runs one final decoder. Try this if latency is more important to you than the second opinion. Switching models affects the next hold and preserves history and dictionaries.

**中英文智能标点** uses a bilingual punctuation model and measured pauses. **语气辅助标点** is off by default. It can reconsider a Chinese sentence-ending question mark using pitch, lexical tone and context. A rising pitch alone does not reliably indicate a question.

## Personal corrections, reading and dialects

### Correct a word in context

Select the error in **听写台**, open **标记纠错** or **纠正并记住**, and enter the desired form. Choose an app-specific correction for specialized vocabulary. Use **记忆词典** only for spellings you always want replaced. Fixed replacements take precedence over contextual decisions.

For example, a correction from “听雨” to “听屿” can make sense when discussing the app. Use a contextual rule if you also dictate “我喜欢听雨的声音” (I like the sound of rain). If a learned substitution is inappropriate, mark the reversal or forget the entry under **个人学习 → 学习记录**.

Contextual matching uses neighboring words, pronunciation, the active program and prior confirmations. The app can also observe short text edits in the original input field for up to 45 seconds. This stops on focus changes and skips controls it cannot safely identify, including password fields. Sensitive input detection is imperfect. Disable observation globally or per program for sensitive workflows. Browser profiles are based on the program name, not individual URLs.

### Practice a persistent error

Open **朗读练习** (Reading practice). Choose a term, read the prompt and check the result before confirming. **换句验证** uses a different sentence to compare the same transcription with and without the practice record. This comparison evaluates the target term. It is not an overall accuracy score.

There are 170 built-in targets grouped into 10 subjects, including programming, office software, AI and commonly confused syllables. You can add up to 100 custom targets. Practice recordings stay out of normal dictation history and playback. Confirmed examples can contribute pronunciation features without changing the enrolled speaker identity.

### Teach a dialect

Open **个人学习 → 方言学习**. The built-in **蚌埠话** example can be renamed, disabled or replaced with a profile of your choice. Use **教一句** to say a short phrase, review what the app heard and enter the written Mandarin form you want. A prompt can also be entered as text. Profiles keep learned dialect-specific words separate. The feature helps with familiar expressions and pronunciation patterns. It cannot translate arbitrary unseen dialect speech reliably.

## Storage, consent and removal

| Data | Where it lives | How to manage it |
| --- | --- | --- |
| Settings, vocabulary, history and learned features | `%LOCALAPPDATA%\TingYu\profile.bin` and its encrypted backup | Change settings, forget an entry or clear the relevant learning category. The text history keeps up to 30 entries. |
| Enrolled speaker data | `%LOCALAPPDATA%\TingYu\speaker.bin` | Delete the speaker profile in **管理我的声音**. The profile holds derived voice information and a reference representation. |
| Paired recordings | `%LOCALAPPDATA%\TingYu\recordings` | Disable future saving in Settings. Delete a pair or clear the archive in **录音回放**. Both tracks together are capped at 10,000,000,000 bytes. |

Data is encrypted using DPAPI for the current Windows account. The original track may include bystanders. Deleting text, audio, pronunciation features and a speaker profile are separate operations. Disabling a feature preserves data already saved. Recording storage and text history are enabled by default.

To train from ordinary dictation, open a recording and choose **核对并训练**. Select the original or the saved recognition track. Choose 0.2–12 seconds with up to 64 text units. Listen to the selection, optionally use **重新识别选段**, and correct the text to match what was actually spoken. Confirm that only your own voice is present, then select **确认训练**. Edits to the range, track or transcript clear the confirmation.

The app retains training features for up to 256 confirmed recording segments. Overlapping confirmations replace earlier segments from the same recording. Confirmed readings and reviewed clips contribute to a regularized, user-specific acoustic classifier. Its weights are rebuilt from encrypted feature records. The base recognizers stay unchanged. To remove recording-based features, choose **撤销这条的训练** before deleting that recording or use **清除录音训练** under Personal learning.

## Service and troubleshooting

Windows starts **TingYuASR** as LocalService in Session 0 at boot. The service preloads models and handles local inference. The tray app runs after login and handles the microphone, shortcuts and input. Closing the tray app leaves the service running. To stop automatic loading, set the service to manual in Windows Services and disable the UI in Startup Apps.

| Symptom | Check |
| --- | --- |
| Engine still loading | Wait for first-time model compilation. Run `Get-Service TingYuASR` or `.\检查服务.ps1` from the source directory. |
| No NPU preview | Check Intel drivers and the active device reported by the service. CPU fallback can be slower. |
| No output in an editor | Keep focus in the original text box. Some elevated, custom or remote controls block simulated input. Copy the text manually if needed. |
| Desktop icon seems inactive | Look for an open modal dialog. The shortcut normally restores the existing window and keeps one tray instance. |
| Build failed | Check Python 3.12 x64, the pinned dependencies and MSVC x64 with the Windows SDK. Verify all assets before running `stage.py` again. |

The client log is in `%LOCALAPPDATA%\TingYu\client.log`. Service startup errors are recorded in `C:\Program Files\TingYu\state\engine.log`. Review logs for private information before sharing them.

## Evaluation and limits

Measurements used a Windows 11 laptop with an Intel Core Ultra 7 155H, 32 GB of RAM, Intel Arc graphics and Intel AI Boost. A warm SenseVoice preview took a median of 85.4 ms on a 5.592-second test recording. Qwen alone took 0.824 seconds on the GPU for the same Mandarin sample. These are individual model timings. They exclude microphone startup, segmentation, dual decoding and automatic insertion.

On 180 public [ASCEND](https://huggingface.co/datasets/CAiRE/ASCEND) clips, the candidate comparison counted 2,674 reference units. It normalized case and punctuation and counted Chinese characters, English words and digit runs. The second group of 96 clips shared the same FireRed output across comparisons.

| Error type | Earlier fusion | Current fusion |
| --- | ---: | ---: |
| Deletions | 55 | 43 |
| Insertions | 36 | 42 |
| Substitutions | 142 | 133 |
| Total | 233 (8.71%) | 218 (8.15%) |

On a separate filtering comparison with four enrolled speakers, at least one segment passed in 197 of 256 target-speaker cases, up from 169. No segments passed in 192 other-speaker-only cases in either version. Passing the filter does not establish that every word survived. Repeated test conditions from four speakers cannot predict the error rate for everyone.

The unit suite uses local model assets, synthetic audio and isolated test profiles. The optional `tests/bench_*.py` research scripts require separate datasets, cached hypotheses or earlier comparison code under `work`. These are excluded from the repository. The benchmark figures describe the tested setup and do not guarantee accuracy on a new machine.
