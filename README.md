# Hey Chat for Linux

Tested on Ubuntu 24.04, GNOME 46 on Wayland with XWayland, PipeWire and Python 3.12. The voice assistant and capture indicators are separate programs. The indicator service runs even when you quit Hey Chat.

## Install from GitHub

Run these commands as your desktop user. On a minimal Ubuntu installation, check the [native dependencies](#move-or-reinstall) first.

```sh
git clone https://github.com/Prabhat-D-M/hey-chat.git
cd hey-chat
./install.sh
```

The installer downloads about 290 MB of speech and listening models on first use, verifies the downloads with SHA-256, and keeps them outside Git. Use `python3 fetch_models.py` to prepare the models without installing anything on the desktop. Run `./bundle.sh` to build a portable archive that includes the models. The default install also installs the capture indicators and GNOME window extension. API keys belong in the app's settings.

## First use

1. Open **Hey Chat** from the applications grid. Choose **Start listening** to enable the microphone.
2. Say **Hey chat** and wait for the colored wave below the clock, then say **Open YouTube in Brave**. You can also say it all in one phrase. If that fails, pause after the wake words or use **Wake now**.
3. Wait for the microphone symbol before your next request. You can ask follow-ups without another wake phrase. **Bye chat** or tapping **×** closes the conversation and stops playback. Either works while a reply is in progress. A missed phrase can be retried after a short pause. You can also choose **Wake now**.
4. Closing the settings window keeps an enabled listener running. Open the launcher again to show the controls. **Pause microphone** or **Quit Hey Chat** releases the microphone. **Start listening at login** is optional.

Start a request within 12 seconds of waking. Each accepted answer gives you 30 seconds for a follow-up. Ignored speech does not extend the timer. The total session limit is five minutes and each turn can last up to 25 seconds. An overlong continuous sound ends the session. The listener pauses when GNOME reports a screen lock.

## Test listening in your room

With listening enabled and the app waiting for “Hey chat”, click **Test listening**. The test runs the normal local checks with AI calls, screen access, desktop actions and voice replies disabled. Say “Hey chat, what time is it?” and then “Open Brave”. Try talking to someone else or playing a video between requests. The number and result show the latest speech decision. Rejected background noise may leave the display unchanged. **Bye chat** resets the conversation. **End test** returns to normal standby. The test checks whether a request would pass the filters. Model capabilities, the available offline commands and the success of any resulting action are separate.

* **Wake and speech.** A local Vosk decoder checks the timing and confidence of the wake words against nearby sound. [Silero VAD](https://github.com/snakers4/silero-vad) identifies speech boundaries during a conversation. The app ignores sound that is too quiet relative to the active speaker.
* **Computer audio.** While listening is enabled, a passive [PipeWire output monitor](https://docs.pipewire.org/page_module_loopback.html) keeps up to six seconds of the default output in memory for echo comparison. This can include audio from calls or media. The output reference is never supplied to an AI provider or saved. The app releases both audio streams on pause, lock or quit. If the monitor is unavailable, the other filters still run. A TV, phone or another output device is outside this reference.
* **Speaker.** [CAM++](https://github.com/modelscope/3D-Speaker) compares each request to the wake phrase and first accepted request. **Wake now** and a newly shared screen use the first accepted request alone. The app does not train a voice profile. A temporary numerical reference is discarded when the conversation ends. This is a similarity check. Anyone can start a new conversation. Similar voices, replays and overlapping speech can pass, and a quiet or very short request can be missed.
* **Intent.** Local English Whisper runs before provider and action dispatch, including for native OpenAI voice. The app combines transcription confidence, known desktop commands, recent questions, and a small classifier built from [MiniLM](https://huggingface.co/sentence-transformers/all-MiniLM-L6-v2) sentence embeddings and example requests and conversations. It can misunderstand intent, particularly if you ask someone nearby a question that could also be a request for the computer. A longer specific request such as “Pause the music” works better than “Pause”. **Pause microphone** is the safest setting for private conversations.

The design draws on [Amazon's work on device-directed speech](https://www.amazon.science/publications/device-directed-utterance-detection) and [research combining speech and language signals](https://arxiv.org/abs/2403.14438). The thresholds and example sentences here were tuned with synthetic inputs. Real-world accuracy will vary.

## Choose a provider and model

Select **On this device**, **OpenAI**, or **Anthropic** under **Assistant model**. The app remembers the last selection for each provider. Switching models, changing credentials, or returning to offline mode ends the current conversation. API usage is billed by the selected provider. Account access varies.

| Selection | Models | Normal voice session data |
| --- | --- | --- |
| On this device | Basic commands | Nothing is sent to an AI provider |
| Anthropic | [Claude Sonnet 5.5, Opus 5.5, Fable 5.2](https://platform.claude.com/docs/en/models/overview) | Transcripts, conversation context and tool results go to Anthropic |
| OpenAI voice | [GPT-Realtime 2.1](https://developers.openai.com/api/docs/models/gpt-realtime-2.1) | Speech and tool results go to OpenAI for native voice replies |
| OpenAI text | [GPT-6.3 Astra](https://developers.openai.com/api/docs/models/gpt-6.3-astra), [GPT-5.5](https://developers.openai.com/api/docs/models/gpt-5.5) | Transcripts, conversation context and tool results go to OpenAI |

Start with **Claude Sonnet 5.5** for everyday requests or **Opus 5.5** for harder questions. Anthropic needs only an Anthropic API key. Text models use local English dictation and Kokoro neural speech. For native AI voice, choose GPT-Realtime 2.1. This version uses the full Realtime model in place of the earlier mini default.

1. Select the provider and model, paste that provider's key and choose **Save key**. The app stores each key separately in GNOME Keyring.
2. **Check access** queries the provider's model metadata. It sends no audio or prompts. Success confirms visibility, not available credit or the outcome of a future request.
3. To change keys, save a replacement. **Remove key** deletes only the selected provider's saved credential. If no saved key exists, the app can use the corresponding `ANTHROPIC_API_KEY` or `OPENAI_API_KEY` environment variable. A missing key keeps the assistant offline. There is no automatic failover to another provider.

The selected provider and model IDs live in `~/.config/heychat/models.json`. The optional `HEYCHAT_MODEL` environment variable selects a listed model ID at launch. The catalogue and text adapters are in `heychat/providers.py`. The streaming voice client is in `heychat/realtime.py`. All three API paths use the same desktop actions.

**Offline commands** include “Open Files”, “Open Downloads”, “Open Settings”, “Open Visual Studio Code”, “Battery level”, “Volume down” and “Set volume to forty percent”. Available apps depend on installed desktop entries in `heychat/actions.py`.

Wake detection is local in every mode. Only accepted turns are dispatched. A false acceptance or background audio mixed with a genuine request can still reach the selected provider. The app keeps conversational history in memory for the current session and does not write audio or transcripts to disk. Searches go to the requested website. Normal voice sessions have no screen access and no arbitrary shell tool. Dismissing a session cannot reverse an action already taken or recall a request already sent.

Bundled speech models include [Vosk small US English 0.15](https://alphacephei.com/vosk/models), copyright 2020 Alpha Cephei Inc., under Apache 2.0, and [Whisper base.en Q5_1](https://huggingface.co/ggerganov/whisper.cpp/blob/main/ggml-base.en-q5_1.bin), under the included MIT license. The listening directory includes licenses, source notices and checksums for the local filters.

## Speaking voices

**Heart** is the default for Claude, OpenAI text models and offline commands. Choose **Kokoro voice** and **Preview** to compare Heart, Bella, Michael, Fenrir, Emma and George. Previews run locally. The bundled [Kokoro 1.0](https://huggingface.co/hexgrad/Kokoro-82M) model uses [Sherpa ONNX](https://github.com/k2-fsa/sherpa-onnx/releases/tag/tts-models) and ships with its license in the kokoro directory.

GPT-Realtime has a separate native voice setting, with Marin and Cedar among the choices. Its preview sends a short fixed sample prompt to OpenAI and uses billed API audio. Changing voices ends the current session. The app remembers your selection for each speech engine.

## Voice tools

Open **Voice tools** in settings to preview a command. A preview never executes it or submits the text to an AI. **Test listening** lets you test the microphone filters separately.

A shared controller in `heychat/control.py` handles explicitly defined tools for local commands, Claude, OpenAI text and OpenAI native voice. The local parser handles common requests and sequences of up to six recognized steps. If it does not recognize the whole sequence, a configured cloud model can plan a different sequence of up to twelve calls. Each call is checked locally. Short recognized requests use the local Kokoro voice even if you selected native OpenAI voice. Commands involving websites still contact those sites.

Say **Hey chat** once, then try these requests.

| Task | Voice examples |
| --- | --- |
| Video | “Play jazz on YouTube in Brave in fullscreen and set the volume to 35%.” |
| Choose a video | “Search YouTube for beginner piano lessons.” Then “Play the second result in fullscreen.” |
| Playback | “Pause music.” “Resume music.” “Rewind ten seconds.” “Exit video fullscreen.” |
| Browser | “Open YouTube in Brave.” “Open Gmail in Firefox.” “Browse Wikipedia.org.” “List page links.” “Follow the English link.” |
| Applications | “Open Calculator.” “Open sound settings.” “Launch” followed by the exact name of an installed graphical app. |
| Windows | “List windows.” “Maximize the current window.” “Switch to the previous app.” “Move this window to workspace two.” |
| Files | “List files in Downloads.” “Find report in Documents.” “Create a folder called Trips in Pictures.” “Organize Downloads.” |
| Move or rename | “Move report dot PDF from Downloads to Documents.” “Rename report dot PDF in Documents to Final dot PDF.” |
| Settings | “Switch to dark mode and enable Night Light.” “Turn on Do Not Disturb.” “Set brightness to 50 percent.” “Use power saver mode.” |
| Connectivity | “Is my Wi-Fi on?” “Turn on Bluetooth and connect my headphones.” |
| System health | “Check my GPU temperature.” “How hot is my CPU?” “Check memory usage.” |
| App controls | “List controls.” “Click the Search button.” “Type jazz into the Search field.” |

**Approvals.** Read the preview, then say “confirm action” only if the proposed action matches your intent. Say “Bye chat” or tap × to cancel. A different answer or a 20-second timeout cancels the review. Changes already made, opened windows and playing media can remain. Keep the microphone paused around untrusted audio. Matching a speaker is not identity verification.

**Browser behavior.** Simple website launches use your regular browser. Multi-step video search, playback, page reading and navigation use [Playwright](https://playwright.dev/python/docs/locators) and an installed Brave browser in a separate temporary session. No personal profile or remote debugging port is requested. “Most relevant” selects the first ordinary video returned by YouTube. Volume is set first in the combined example. The controller verifies the chosen video ID, playback state and fullscreen. Consent screens, sign-in, autoplay limits, advertisements, site changes and network errors can interrupt automation. Complete prompts yourself. Avoid logging in or entering private data in the managed window. The window can stay open across voice sessions and closes when you quit the app. Other media controls need a Linux MPRIS-compatible player.

**Files.** Direct local listings and file operations stay out of model history. For model-planned work the spoken request and tool results can include filenames. Sharing a listing with a model requires approval. Each change requires review. Operations stay inside Desktop, Documents, Downloads, Music, Pictures and Videos in your home directory. They skip hidden items, symlinks, executables and common credential filenames. This does not detect secrets inside files. The tool doesn't read file bodies to the model. There is no overwrite or delete tool. Copies are limited to 1 GiB. Moves must stay on one filesystem. Search is bounded to 12 matches, 2,000 entries and 12 levels. Organizing groups eligible top-level files by type, skips collisions and leaves existing directories in place.

**System and app support.** The Wi-Fi and Bluetooth tools use [NetworkManager](https://networkmanager.dev/docs/rfkill/) and [BlueZ](https://bluez.readthedocs.io/en/latest/device-api/) with your account's existing permissions. Device connections require a unique paired and trusted device. Hardware switches, power profile support and available sensors vary. The foreground app must expose its controls to [AT-SPI](https://gnome.pages.gitlab.gnome.org/at-spi2-core/libatspi/). The tool requires an unambiguous label, reviews actions and only fills an empty ordinary input. It can decline if the target changes, an accessible name is missing or a field is protected. No generic command interpreter is exposed.

**GNOME windows.** The installer places Hey Chat Windows at `~/.local/share/gnome-shell/extensions/heychat-windows@local` on GNOME. A first installation requests activation unless you have disabled the extension. Sign out and back in once on GNOME Wayland so [Shell can load it](https://gjs.guide/extensions/development/debugging.html#reloading-extensions). It serves the Hey Chat application on the session bus while unlocked. Window titles are excluded. The accessibility fallback can list and focus some windows before activation. Check with `gnome-extensions info heychat-windows@local`. To disable it run `gnome-extensions disable heychat-windows@local`. Version 46 was tested. Other declared versions need verification. Alternative desktops need a compositor-specific adapter.

## Share screen and control

Screen access is off by default. Select a cloud model, configure its key and choose **Start listening**. Say “Hey chat, share my screen” or choose **Share screen and control** while waiting for the wake phrase. Review the notice, select one monitor and allow keyboard and pointer access in the system dialog. This starts one active conversation and hides the settings window. Keep sensitive apps and notifications off the selected monitor.

Try “What is on my screen?”, “Point to the search box” or “Click the search box and type jazz”. The model can inspect the shared display, point, scroll, click, type short lines and press selected navigation keys. A prompt below the wave asks for **confirm action** before a screen click, text entry or keypress. Approval applies to the proposed action only. Review the target carefully. The app checks for playback and a matching speaker and requires two local recognizers to agree on the approval words. Another phrase or a timeout cancels the pending review. A voice is not authentication. Avoid sharing around untrusted audio. Choose **×** or say **Bye chat** to stop the session and release the screen. You can also use GNOME's stop-sharing control.

The monitor feed is local through the [desktop portal](https://flatpak.github.io/xdg-desktop-portal/docs/doc-org.freedesktop.portal.RemoteDesktop.html) and PipeWire. The app keeps the latest frame at up to five frames per second, with the longer side capped at 1280 pixels. Screen tools send JPEG snapshots to the selected provider for inspection and after interactions. API image usage can cost extra. The app does not save the frames to disk. Provider data handling applies to the transmitted frames. Visible private information can be included. Screen contents can mislead a model. This is experimental and cannot guarantee correct clicks or successful typing in all programs. Some keyboard layouts or apps may need manual input.

Unlike [Skydive](https://openai.com/index/meet-skydive/), this version does not transmit continuous video or process speech while replying except for local dismissal. [GPT-Live](https://developers.openai.com/api/docs/guides/live) is a possible future live transport. It is not connected or billed by Hey Chat.

## Capture indicators

An **amber microphone** and **green camera** appear separately in your desktop panel on reported device use. They are hidden when idle. Standby wake detection uses the mic continuously. PipeWire may keep the device active for several seconds after the last app disconnects. Ubuntu can also show its own privacy icon.

The user service watches PipeWire source states, ALSA capture state, Linux device open and close events and already-open device descriptors. It never reads microphone samples or camera frames. A camera handle can indicate access or probing even if no frame was recorded. A muted microphone can still be held open. The panel must be visible and hosting AppIndicators. This is a software indicator for the logged-in graphical session. It cannot guarantee detection of very brief activity, inaccessible or unsupported device paths, privileged bypasses, or activity while the session, panel or monitoring service is unavailable.

Check the service with `systemctl --user status heychat-privacy`. To stop its login startup and remove it from the current session, run `systemctl --user disable --now heychat-privacy`. To enable it again, run `systemctl --user enable --now heychat-privacy`.

## Move or reinstall

Extract the transfer archive into a directory you own and run the following from that directory as your desktop user. The install needs Internet access for Python packages. It uses the bundled speech models when present and verifies downloaded models by SHA-256.

```sh
./install.sh
```

The installer rebuilds the Python environment under `~/.local/share/heychat`, creates a user launcher, and installs the monitor under `~/.local/share/heychat-privacy` with a systemd user unit. The extracted folder can be moved afterward. On a new computer, enter a key locally if desired. Run `./install.sh --voice-only` to update just the assistant or `./privacy/install.sh` to install just the indicators. For a visual preview without using the microphone run `~/.local/share/heychat/heychat.sh --preview`.

On a minimal Ubuntu system, these packages provide the native dependencies. Stock Ubuntu may already have nearly all of them. The installer can unpack missing Cairo and Ayatana introspection bridges locally from Ubuntu packages.

```sh
sudo apt install python3-venv python3-gi python3-cairo python3-gi-cairo gir1.2-gstreamer-1.0 gstreamer1.0-pipewire gstreamer1.0-plugins-base gstreamer1.0-plugins-good xdg-desktop-portal-gnome gir1.2-gtk-3.0 gir1.2-atspi-2.0 at-spi2-core gir1.2-secret-1 gir1.2-ayatanaappindicator3-0.1 libespeak-ng1 espeak-ng-data gnome-keyring pipewire-bin wireplumber xwayland
```

On another distribution install the equivalent packages and use a StatusNotifierItem host. GNOME can use the Ubuntu AppIndicators extension or AppIndicator and KStatusNotifierItem Support. The installer assumes systemd user sessions, Bash, and system Python at `/usr/bin/python3`. The overlay uses GTK 3 over X11 or XWayland for exact placement. A pure Wayland desktop without XWayland needs a different popup backend. Python wheel availability, desktop app IDs, keyring service and the lock signal can vary by distribution. Review `heychat/overlay.py`, `heychat/actions.py` and `heychat/app.py` when adapting those parts. Portability beyond the tested configuration has not been verified.

The transfer archive also includes a copy of your existing **System Stats** extension in `optional/system-stats@local` when available. It is independent of the assistant and privacy icons. The installer leaves it alone. Its metadata targets GNOME 46 and its sensor discovery targets the original AMD hardware. Test and adapt it before installing on another GNOME release.

## Check the installation

From the extracted directory run the tests with the installed environment. They use generated speech, simulated OpenAI and Anthropic connections, a synthetic GStreamer video source and simulated device states. Screen control additionally requires a live user grant for a full manual test.

```sh
~/.local/share/heychat/.venv/bin/python -m unittest discover -s tests -v
```

If you edit the labeled examples in `heychat/intent.py`, regenerate the bundled classifier weights and checksums from the extracted directory. The runtime uses only the bundled model and examples.

```sh
~/.local/share/heychat/.venv/bin/python -c 'import numpy as np; from heychat.intent import Semantics; np.save("listening/intent.npy", Semantics().fit())'
(cd listening && sha256sum *.onnx tokenizer.json intent.npy > SHA256SUMS)
```

For the optional real-browser test, install Brave and Xvfb. This test intercepts page navigation and uses a silent synthetic video.

```sh
env -u WAYLAND_DISPLAY XDG_SESSION_TYPE=x11 HEYCHAT_ISOLATED_BRAVE=1 xvfb-run -a ~/.local/share/heychat/.venv/bin/python -m unittest discover -s tests -p test_browser_control.py -v
```

To update a transfer archive, run `./bundle.sh`. It includes only the listed sources, model, tests, icons, licenses and optional stats extension. Virtual environments, saved keys and machine-specific service state stay out.
