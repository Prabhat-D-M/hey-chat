"""GNOME preferences, secret storage, screen lock monitoring and application lifecycle."""
import os
import signal
import threading
import sys
from pathlib import Path

# A GTK XWayland popup can be positioned precisely on GNOME without a shell extension.
os.environ["GDK_BACKEND"] = "x11"
import gi
gi.require_version("Gtk", "3.0")
gi.require_version("Gdk", "3.0")
gi.require_version("Secret", "1")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gtk, Secret

from .audio import BASE, Speaker
from .engine import Engine, Status
from .overlay import Overlay
from .desktop import Desktop
from .providers import (CATALOG, PROVIDERS, OFFLINE, Preferences, check_access, valid_key)
from .realtime import VoiceError, Realtime, Cancelled
from .speech import LOCAL_VOICES, NATIVE_VOICES, SAMPLE, speak

SCHEMA = Secret.Schema.new("io.github.heychat.Ubuntu", Secret.SchemaFlags.NONE,
                           {"service": Secret.SchemaAttributeType.STRING})
SETTINGS = Path(GLib.get_user_config_dir()) / "heychat/models.json"
LOGIN = Path(GLib.get_user_config_dir()) / "autostart/heychat.desktop"
ICON = str(BASE / "heychat.png")
LABELS = {"off": "Microphone off", "starting": "Starting microphone…",
          "standby": "Waiting for “Hey chat”", "listening": "Listening",
          "review": "Waiting for confirmation", "working": "Thinking…", "speaking": "Speaking", "locked": "Paused while locked",
          "error": "Check your connection", "mic_error": "No microphone · retrying",
          "failed": "Check the installation and restart"}
CSS = b"""
#settings {background: #10121a; color: #f7f8ff;}
#heading {font-size: 26px; font-weight: 700; letter-spacing: -0.6px;}
#card {background: #1b1e2a; border: 1px solid #2a2e40; border-radius: 16px;}
#title {font-weight: 600; font-size: 15px;}
#sub {color: #b5bbce; font-size: 13px;}
#state {color: #83e9dc; font-weight: 600; font-size: 13px;}
#settings button {background: #303548; border: 0; padding: 8px 15px; border-radius: 10px;
    box-shadow: none; color: white; text-shadow: none; font-size: 14px; font-weight: 600;}
#settings button:hover {background: #424961;}
#settings button:disabled {background: #252938; color:#858ba1;}
#settings button#primary {background: #8debe1; color: #122329;}
#settings button#primary:hover {background: #b2faf2;}
#settings button#provider {font-size: 13px; padding: 6px 10px; color:#ccd0df;}
#settings button#provider:checked {background:#25535c; color:#a5fff1;}
#settings combobox button {background:#11141e; border:1px solid #363d53; padding:6px 10px;}
#settings button#quiet {background: none; color:#bfc6db; padding: 5px;}
#settings button#quiet:hover {color:white;}
#settings entry {background: #11141e; border-radius: 10px; color:white; padding: 3px 11px;
    border:1px solid #363d53; font-size:14px; box-shadow:none;}
#settings entry:focus {border-color: #8debe1;}
#settings checkbutton {font-size: 13px; color: #d8dced;}
#settings checkbutton check:checked {background: #377b7f;}
"""


def launcher(autostart=False):
    executable = str(BASE / "heychat.sh").replace("%", "%%")
    for ch in ('\\', '"', '`', '$'):
        executable = executable.replace(ch, '\\'+ch)
    return f"""[Desktop Entry]
Type=Application
Name=Hey Chat
Comment=Voice assistant for Ubuntu
Exec="{executable}"{' --background' if autostart else ''}
Icon={ICON}
Terminal=false
Categories=Utility;
Keywords=Voice;Assistant;Microphone;Chat;
StartupWMClass=HeyChat
"""


def box(vertical=False, gap=10, margin=0, style=None):
    widget = Gtk.Box(orientation=Gtk.Orientation.VERTICAL if vertical else Gtk.Orientation.HORIZONTAL,
                     spacing=gap, margin=margin)
    if style:
        widget.set_name(style)
    return widget


def label(text, style="sub"):
    widget = Gtk.Label(label=text, xalign=0)
    widget.set_name(style)
    return widget


def button(text, fn, style="normal"):
    widget = Gtk.Button(label=text)
    widget.set_name(style)
    widget.connect("clicked", lambda *_: fn())
    return widget


class App(Gtk.Application):
    def __init__(self, background):
        super().__init__(application_id="io.github.heychat.Ubuntu")
        self.background = background
        self.previous = None
        self.check_id = 0
        self.connecting = None
        self.preview_job = None
        self.test_label = None

    def do_startup(self):
        Gtk.Application.do_startup(self)
        self.hold()
        os.environ.pop("GDK_BACKEND", None)
        self.env_keys = {}
        self.saved = {}
        self.key_errors = set()
        for provider in ("openai", "anthropic"):
            key = os.environ.pop(provider.upper()+"_API_KEY", "").strip()
            if valid_key(provider, key):
                self.env_keys[provider] = key
            try:
                key = Secret.password_lookup_sync(SCHEMA, {"service": provider}, None)
                if key and valid_key(provider, key):
                    self.saved[provider] = key
            except GLib.Error:
                self.key_errors.add(provider)
        default = next((p for p in ("openai", "anthropic") if self.key(p)), "offline")
        self.prefs = Preferences(SETTINGS, default, os.environ.get("HEYCHAT_MODEL"))
        self.engine = Engine(self.key(self.prefs.provider), self.prefs.current)
        self.engine.voice = self.prefs.voice
        self.engine.native_voice = self.prefs.native_voice
        self.engine.request_sharing = lambda session: GLib.idle_add(self.voice_share, session)
        self.overlay = Overlay(self.engine.dismiss)
        self.make_window()
        self.lock_proxy = Gio.DBusProxy.new_for_bus_sync(
            Gio.BusType.SESSION, Gio.DBusProxyFlags.NONE, None, "org.gnome.ScreenSaver",
            "/org/gnome/ScreenSaver", "org.gnome.ScreenSaver", None)
        self.lock_proxy.connect("g-signal", self.lock_signal)
        try:
            self.engine.locked = self.lock_proxy.call_sync(
                "GetActive", None, Gio.DBusCallFlags.NONE, 1500, None).unpack()[0]
        except GLib.Error:
            pass
        GLib.timeout_add(40, self.refresh)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGTERM, self.quit)
        GLib.unix_signal_add(GLib.PRIORITY_DEFAULT, signal.SIGINT, self.quit)

    def lock_signal(self, proxy, sender, signal_name, params):
        if signal_name == "ActiveChanged":
            self.cancel_share()
            self.stop_preview()
            self.engine.configure(locked=bool(params.unpack()[0]))

    def do_activate(self):
        if self.background:
            self.background = False
            self.engine.configure(enabled=True)
        else:
            self.window.show_all()
            self.update_key()
            self.refresh()
            self.window.present()

    def do_shutdown(self):
        self.cancel_share()
        self.stop_preview()
        self.engine.configure(enabled=False)
        if self.engine.runner:
            self.engine.runner.join(timeout=1)
        from .browser_control import worker
        worker.close()
        Gtk.Application.do_shutdown(self)

    def close_window(self, *_):
        self.cancel_share()
        self.stop_preview()
        self.entry.set_text("")
        if self.engine.enabled:
            self.window.hide()
        else:
            self.quit()
        return True

    def refresh(self):
        status = self.engine.status
        self.overlay.set_status(status)
        self.share.set_sensitive(bool(self.connecting or status.shared or
                                (self.engine.key and status.phase == "standby")))
        self.share.set_label("Cancel sharing" if self.connecting else
                             "Stop sharing" if status.shared else "Share screen and control")
        self.tools_button.set_sensitive(not self.engine.session and not self.connecting)
        self.filter_button.set_sensitive(status.phase == "standby" and not self.connecting)
        if self.test_label is not None:
            result = self.engine.test_result
            if status.phase != "listening" and not (status.phase == "standby" and result == "Computer playback"):
                result = LABELS.get(status.phase, status.phase)
            elif self.engine.test_count:
                result = f"{self.engine.test_count}  ·  {result}"
            self.test_label.set_text(result or "Waiting for “Hey chat”")
        if self.previous != status.phase:
            self.previous = status.phase
            self.state.set_text(LABELS.get(status.phase, status.phase))
            self.toggle.set_label("Pause microphone" if self.engine.enabled else "Start listening")
            self.wake.set_sensitive(status.phase == "standby")
            self.hint.set_text("Noise, speaker and playback checks run on this device."
                               if self.engine.enabled else "Start listening to enable the microphone.")
        return True

    def make_window(self):
        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_screen(Gdk.Screen.get_default(), provider,
                                                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
        w = self.window = Gtk.ApplicationWindow(application=self, title="Hey Chat", resizable=False)
        w.set_name("settings")
        w.set_icon_from_file(ICON)
        w.set_position(Gtk.WindowPosition.CENTER)
        w.connect("delete-event", self.close_window)
        root = box(True, 12, 18)
        w.add(root)
        top = box(gap=13)
        root.add(top)
        pix = GdkPixbuf.Pixbuf.new_from_file_at_size(ICON, 56, 56)
        top.add(Gtk.Image.new_from_pixbuf(pix))
        brand = box(True, 1)
        top.add(brand)
        brand.add(label("Hey Chat", "heading"))
        self.state = label("Microphone off", "state")
        brand.add(self.state)
        self.tools_button = button("Voice tools", self.tools_dialog)
        self.tools_button.set_valign(Gtk.Align.CENTER)
        top.pack_end(self.tools_button, False, False, 0)

        def card():
            frame = box(True, style="card")
            root.add(frame)
            inside = box(True, 8, 15)
            frame.add(inside)
            return inside

        control = card()
        control.add(label("Voice activation", "title"))
        control.add(label("Say “Hey chat” once, then ask follow-up questions.\nSay “Bye chat” or tap × to end the conversation."))
        control.add(label("Try “Play jazz on YouTube” or “Check my GPU temperature”."))
        buttons = box()
        control.add(buttons)
        self.toggle = button("Start listening", self.toggle_mic, "primary")
        self.wake = button("Wake now", self.engine.wake)
        buttons.pack_start(self.toggle, True, True, 0)
        buttons.pack_start(self.wake, True, True, 0)
        self.hint = label("")
        control.add(self.hint)
        self.share = button("Share screen and control", self.share_screen)
        self.share.set_tooltip_text("Start listening with a cloud model, then approve a single shared session")
        tools = box()
        tools.pack_start(self.share, True, True, 0)
        self.filter_button = button("Test listening", self.test_listening)
        self.filter_button.set_tooltip_text("Try speech filtering locally with all actions and AI requests disabled")
        tools.add(self.filter_button)
        control.add(tools)
        key = card()
        line = box()
        key.add(line)
        line.add(label("Assistant model", "title"))
        self.key_state = label("", "state")
        line.pack_end(self.key_state, False, False, 0)
        choices = box(gap=5)
        choices.set_homogeneous(True)
        key.add(choices)
        self.provider_buttons = {}
        group = None
        for provider, text in PROVIDERS.items():
            opt = Gtk.RadioButton.new_with_label_from_widget(group, text)
            opt.set_mode(False)
            opt.set_name("provider")
            group = opt
            self.provider_buttons[provider] = opt
            choices.add(opt)
        self.provider_buttons[self.prefs.provider].set_active(True)
        for provider, opt in self.provider_buttons.items():
            opt.connect("toggled", self.choose_provider, provider)
        self.models = Gtk.ComboBoxText()
        self.models.set_tooltip_text("Changing the model ends the current conversation")
        key.add(self.models)
        self.populate_models()
        self.models.connect("changed", self.choose_model)
        self.details = label("")
        key.add(self.details)
        self.key_controls = box(True, 7)
        key.add(self.key_controls)
        entry_line = box()
        self.key_controls.add(entry_line)
        self.entry = Gtk.Entry(visibility=False)
        self.entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.entry.connect("activate", lambda *_: self.save())
        entry_line.pack_start(self.entry, True, True, 0)
        entry_line.add(button("Save key", self.save))
        note = box(gap=6)
        self.key_controls.add(note)
        self.note = label("")
        note.add(self.note)
        self.forget = button("Remove key", self.remove, "quiet")
        self.test = button("Check access", self.check, "quiet")
        note.pack_end(self.forget, False, False, 0)
        note.pack_end(self.test, False, False, 0)
        voice = card()
        self.voice_title = label("Speaking voice", "title")
        voice.add(self.voice_title)
        row = box()
        self.voices = Gtk.ComboBoxText()
        self.voices.connect("changed", self.choose_voice)
        row.pack_start(self.voices, True, True, 0)
        self.preview_btn = button("Preview", self.preview_voice)
        row.add(self.preview_btn)
        voice.add(row)
        self.populate_voices()
        foot = box()
        root.add(foot)
        login = Gtk.CheckButton(label="Start listening at login")
        login.set_active(LOGIN.exists())
        login.connect("toggled", self.login)
        foot.add(login)
        foot.pack_end(button("Quit Hey Chat", self.quit, "quiet"), False, False, 0)
        self.toggle.grab_focus()

    def tools_dialog(self):
        """Inspect a local plan without sending the text or running any tool."""
        from . import control
        dialog = Gtk.Dialog(title="Voice tools", transient_for=self.window, modal=True,
                            destroy_with_parent=True, resizable=False)
        dialog.set_name("settings")
        dialog.add_button("Close", Gtk.ResponseType.CLOSE)
        body = box(True, 10, 20)
        dialog.get_content_area().add(body)
        body.add(label("Voice tools", "heading"))
        body.add(label("Try a command locally. This preview runs no actions or AI calls."))
        entry = Gtk.Entry()
        entry.set_placeholder_text("Type a command or pick an example")
        entry.set_max_length(300)
        body.add(entry)
        output = label("", "state")
        output.set_max_width_chars(57)
        output.set_line_wrap(True)
        output.set_yalign(0)
        output.set_size_request(430, 66)
        body.add(output)
        def preview(*_):
            raw = entry.get_text()
            steps = control.plan(raw) if raw.strip() else []
            if steps:
                lines = []
                for index, (name, args) in enumerate(steps, 1):
                    lines.append(f"{index}. {control.describe(name,args)}")
                text = "\n".join(lines)
            else:
                text = ("No local match. A connected model may understand it."
                        if raw.strip() else "Choose an example below.")
            output.set_text(text[:230])
        entry.connect("changed", preview)
        examples = [
            "Play jazz on YouTube fullscreen and set volume to 35%",
            "Switch to dark mode and enable Night Light",
            "Check my GPU temperature",
            "Connect my Bluetooth headphones",
            "Move this window to workspace two",
            "Create a folder called Trips in Pictures",
            "Organize Downloads",
            "Click the Search button",
            "Share my screen",
        ]
        for example in examples:
            pick = button(example, lambda text=example: entry.set_text(text), "provider")
            pick.get_child().set_xalign(0)
            body.add(pick)
        note = label("Review the target, then say “confirm action” when asked.\n"
                     "Window tools on GNOME may need a fresh login.")
        body.add(note)
        entry.set_text(examples[0])
        self.stop_preview()
        self.engine.set_test(True)
        try:
            dialog.show_all()
            entry.grab_focus_without_selecting()
            entry.set_position(0)
            dialog.run()
        finally:
            self.engine.set_test(False)
            dialog.destroy()

    def test_listening(self):
        self.stop_preview()
        self.engine.set_test(True)
        dialog = Gtk.Dialog(title="Test listening", transient_for=self.window,
                            modal=True, destroy_with_parent=True, resizable=False)
        dialog.set_name("settings")
        dialog.add_button("End test", Gtk.ResponseType.CLOSE)
        body = box(True, 12, 20)
        dialog.get_content_area().add(body)
        body.add(label("Local listening test", "title"))
        body.add(label("Say “Hey chat, what time is it?” Then try “Open Brave”.\n"
                       "Speak to someone else or play a video between requests.\n"
                       "The last decision appears below. Silence and noise may\n"
                       "leave it unchanged. Say “Bye chat” to reset the test."))
        self.test_label = label("Waiting for “Hey chat”", "state")
        body.add(self.test_label)
        body.add(label("No AI requests, screen sharing, spoken replies or actions."))
        try:
            dialog.show_all()
            dialog.run()
        finally:
            self.test_label = None
            self.engine.set_test(False)
            dialog.destroy()

    def toggle_mic(self):
        self.cancel_share()
        self.stop_preview()
        self.engine.configure(enabled=not self.engine.enabled)
        self.refresh()

    def key(self, provider):
        return self.saved.get(provider) or self.env_keys.get(provider, "")

    def populate_models(self):
        self.models.remove_all()
        for model in CATALOG:
            if model.provider == self.prefs.provider:
                self.models.append(model.id, model.label)
        self.models.set_active_id(self.prefs.current.id)

    def choose_provider(self, opt, provider):
        if opt.get_active() and self.prefs.provider != provider:
            self.entry.set_text("")
            self.prefs.provider = provider
            self.populate_models()
            self.apply_selection()

    def choose_model(self, combo):
        model_id = combo.get_active_id()
        if not model_id or model_id == self.prefs.current.id:
            return
        model = next(m for m in CATALOG if m.id == model_id and m.provider == self.prefs.provider)
        self.prefs.selected[self.prefs.provider] = model
        self.apply_selection()

    def apply_selection(self):
        self.cancel_share()
        self.stop_preview()
        self.populate_voices()
        provider = self.prefs.provider
        key = self.key(provider)
        self.engine.configure(model=self.prefs.current if key else OFFLINE, key=key)
        self.update_key()
        try:
            self.prefs.save()
        except OSError:
            self.key_state.set_text("Choice not saved")
        self.refresh()

    def cancel_share(self):
        if self.connecting:
            self.connecting.closed.set()
            self.connecting = None

    def voice_share(self, session):
        if self.engine.session is session and not session.cancelled.is_set() and not self.engine.testing:
            self.engine.dismiss(session)
            self.window.show_all()
            self.update_key()
            self.window.present()
            self.share_screen()
        return False

    def share_screen(self):
        if self.engine.testing:
            return
        if self.connecting:
            self.cancel_share()
            return
        if self.engine.status.shared:
            self.engine.dismiss()
            return
        self.stop_preview()
        provider = PROVIDERS[self.prefs.provider]
        dialog = Gtk.MessageDialog(transient_for=self.window, modal=True,
            message_type=Gtk.MessageType.QUESTION, text=f"Share one screen with {provider}?")
        dialog.format_secondary_text(
            "Visible information, including private content, can be sent as snapshots during "
            "this voice session. Close sensitive windows first.\n\n"
            "You'll see a request before clicks, typing and keypresses. "
            "Say “confirm action” to allow one, or “Bye chat” to stop sharing. "
            "Moving the pointer and scrolling do not require confirmation.")
        dialog.add_button("Cancel", Gtk.ResponseType.CANCEL)
        dialog.add_button("Choose screen", Gtk.ResponseType.OK)
        allowed = dialog.run() == Gtk.ResponseType.OK
        dialog.destroy()
        if not allowed or self.engine.status.phase != "standby":
            return
        desk = self.connecting = Desktop(self.share_ended)
        self.hint.set_text("Select one monitor in the system dialog.")

        def ready(error):
            if self.connecting is not desk or desk.closed.is_set():
                desk.close()
                return
            self.connecting = None
            if error or self.engine.status.phase != "standby":
                desk.close()
                self.hint.set_text(error or "End the current turn and try again.")
            else:
                self.window.hide()
                self.engine.wake(desk)

        def worker():
            try:
                desk.connect()
                GLib.idle_add(ready, "")
            except Exception as exc:
                msg = str(exc) if isinstance(exc, VoiceError) else "Could not connect screen sharing."
                GLib.idle_add(ready, msg)

        threading.Thread(target=worker, daemon=True).start()

    def share_ended(self, desk):
        desk.closed.set()
        if self.connecting is desk:
            self.cancel_share()
            self.hint.set_text("Screen sharing cancelled.")
        session = self.engine.session
        if session and session.desktop is desk:
            self.engine.dismiss(session)

    def native(self):
        return self.prefs.current.protocol == "realtime" and bool(self.key("openai"))

    def populate_voices(self):
        self.voices.remove_all()
        if self.native():
            for name in NATIVE_VOICES:
                self.voices.append(name, name.title())
            self.voices.set_active_id(self.prefs.native_voice)
        else:
            for name, (title, _) in LOCAL_VOICES.items():
                self.voices.append(name, title)
            self.voices.set_active_id(self.prefs.voice)
        self.voice_title.set_text("OpenAI voice · billed preview" if self.native()
                                  else "Kokoro voice · on this device")

    def choose_voice(self, combo):
        choice = combo.get_active_id()
        if not choice:
            return
        attr = "native_voice" if self.native() else "voice"
        if getattr(self.prefs, attr) == choice:
            return
        self.stop_preview()
        self.engine.dismiss()
        setattr(self.prefs, attr, choice)
        setattr(self.engine, attr, choice)
        try:
            self.prefs.save()
        except OSError:
            self.voice_title.set_text("Voice preference not saved")

    def stop_preview(self):
        if self.preview_job:
            cancelled, speaker = self.preview_job
            self.preview_job = None
            cancelled.set()
            speaker.stop()
            self.engine.set_preview(False)
            self.preview_btn.set_label("Preview")

    def preview_voice(self):
        if self.preview_job:
            self.stop_preview()
            return
        self.engine.set_preview(True)
        cancelled, speaker = threading.Event(), Speaker()
        self.preview_job = (cancelled, speaker)
        model, choice = self.prefs.current, self.voices.get_active_id()
        native, key = self.native(), self.key("openai")
        self.preview_btn.set_label("Stop")
        self.voice_title.set_text("OpenAI voice · billed preview" if native
                                  else "Kokoro voice · on this device")

        def finished(error):
            if self.preview_job and self.preview_job[0] is cancelled:
                self.stop_preview()
                if error:
                    self.voice_title.set_text(error)

        def run():
            error = ""
            try:
                if native:
                    Realtime(key, cancelled, model.id, choice).preview(SAMPLE, speaker.play)
                else:
                    speak(SAMPLE, choice, speaker.play, cancelled)
                speaker.drain()
            except Cancelled:
                pass
            except Exception as exc:
                error = str(exc) if isinstance(exc, VoiceError) else "Preview unavailable"
            finally:
                speaker.stop()
                GLib.idle_add(finished, error)
        threading.Thread(target=run, daemon=True).start()

    def update_key(self):
        self.check_id += 1
        provider = self.prefs.provider
        name = PROVIDERS[provider]
        local = provider == "offline"
        self.key_controls.set_visible(not local)
        self.models.set_visible(not local)
        if local:
            self.key_state.set_text("Offline")
            self.details.set_text("Local commands and speech run on this device.\nChoose a provider above for AI conversations.")
            return
        ready = bool(self.key(provider))
        self.key_state.set_text("Key saved" if provider in self.saved else
                                "Environment key" if ready else "Offline until key saved")
        self.entry.set_placeholder_text(name + " API key")
        self.forget.set_visible(provider in self.saved)
        self.test.set_visible(ready)
        self.test.set_sensitive(True)
        if self.prefs.current.protocol == "realtime":
            self.details.set_text("OpenAI receives speech that passes the local checks.\nNative AI voice replies. API charges apply.")
        else:
            self.details.set_text(f"{name} receives transcripts and tool results.\nSpeech runs locally in English. API charges apply.")
        self.note.set_text("Keyring unavailable" if provider in self.key_errors else
                           "GNOME Keyring" if provider in self.saved else
                           "Environment" if ready else "Keys are stored separately in GNOME Keyring")

    def save(self):
        provider = self.prefs.provider
        key = self.entry.get_text().strip()
        if not valid_key(provider, key):
            self.key_state.set_text("Check the " + PROVIDERS[provider] + " key")
            return
        try:
            saved = Secret.password_store_sync(SCHEMA, {"service": provider}, Secret.COLLECTION_DEFAULT,
                                               "Hey Chat · " + PROVIDERS[provider] + " API", key, None)
        except GLib.Error:
            saved = False
        if not saved:
            self.key_state.set_text("Could not save to keyring")
            return
        self.entry.set_text("")
        self.saved[provider] = key
        self.key_errors.discard(provider)
        self.apply_selection()

    def remove(self):
        provider = self.prefs.provider
        try:
            Secret.password_clear_sync(SCHEMA, {"service": provider}, None)
        except GLib.Error:
            self.key_state.set_text("Could not remove key")
            return
        self.entry.set_text("")
        self.saved.pop(provider, None)
        self.apply_selection()

    def check(self):
        model = self.prefs.current
        key = self.key(model.provider)
        seq = self.check_id
        self.test.set_sensitive(False)
        self.key_state.set_text("Checking…")

        def done(message):
            if self.check_id == seq:
                self.key_state.set_text(message)
                self.test.set_sensitive(True)

        def worker():
            try:
                check_access(model, key)
                message = "Model available"
            except VoiceError as exc:
                message = str(exc)
            GLib.idle_add(done, message)

        threading.Thread(target=worker, daemon=True).start()

    def login(self, checkbox):
        try:
            if checkbox.get_active():
                LOGIN.parent.mkdir(parents=True, exist_ok=True)
                LOGIN.write_text(launcher(True))
            else:
                LOGIN.unlink(missing_ok=True)
        except OSError:
            self.hint.set_text("Couldn't update login preferences.")


def main():
    GLib.set_prgname("HeyChat")
    GLib.set_application_name("Hey Chat")
    if "--preview" in sys.argv:
        overlay = Overlay(Gtk.main_quit)
        overlay.set_status(Status("listening", "Hey Chat  ·  Preview", .55))
        GLib.timeout_add(5000, Gtk.main_quit)
        Gtk.main()
    elif "--install-autostart" in sys.argv:
        LOGIN.write_text(launcher(True))
    elif "--install-launcher" in sys.argv:
        path = Path(GLib.get_user_data_dir()) / "applications/heychat.desktop"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(launcher())
        print(path)
    else:
        return App("--background" in sys.argv).run(sys.argv[:1])


if __name__ == "__main__":
    sys.exit(main())
