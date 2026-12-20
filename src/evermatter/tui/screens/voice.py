"""Keep a voice: the owner names whose voice a speaker label of a recording, or a recurring voice, is.

Keeping a voice enrols a voice profile, so later recordings name that speaker without help. It is
an owner action and never a connector tool, so it lives here and in `evermatter enroll-speaker`. The
screen shows the label's or the voice's own lines first; only after the owner chooses to keep the voice
does the backend read the audio and compute a voiceprint. A recurring voice from the review queue needs
no audio: its prints hold the voiceprint, and keeping it renames it in every recording that holds it.
The recording is a path in this vault; a Cloud vault uses the command, which reads the original through
the signed-in Cloud download.
"""

from __future__ import annotations

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Vertical
from textual.widgets import Input, Static

from ..backend import BackendError
from ..format import fit
from ..widgets import AppFooter, AppHeader, RecoveryPanel, receipt
from .base import EvermatterScreen

INTRO = (
    "Name whose voice a speaker label is, so later recordings name that speaker. "
    "The audio is read only after you confirm."
)

FIELDS = (
    ("voice-voice", "voice", "optional: a recurring voice id from the review queue, instead of a recording and label"),
    ("voice-recording", "recording", "vault path of the recording, as its Source page shows"),
    ("voice-label", "label", "the speaker label on its lines, for example Speaker A"),
    ("voice-name", "name", "who the speaker is"),
    ("voice-person", "person", "optional: the person page this voice belongs to, by its title"),
)


class VoiceScreen(EvermatterScreen):
    SCREEN_TITLE = "Keep a voice"

    FOOTER_KEYS = (("enter", "next"), ("esc", "back"))

    #: The voice, recording, label, name and person page that the owner was asked about; set when the sample is shown.
    _pending: tuple[str, str, str, str, str] = ("", "", "", "", "")

    def compose(self) -> ComposeResult:
        yield AppHeader(self.SCREEN_TITLE)
        with Vertical(id="body", classes="-flush"):
            yield Static(id="voice-intro")
            for field_id, _word, hint in FIELDS:
                yield Static(id=f"{field_id}-line")
                yield Input(placeholder=hint, id=field_id, classes="line-input")
            yield Static(id="voice-status")
            yield RecoveryPanel(id="voice-recovery")
        yield AppFooter()

    def on_mount(self) -> None:
        skin = self.app.skin
        self.query_one("#voice-intro", Static).update(Text(f"  {INTRO}", style=skin.dim))
        for field_id, word, _hint in FIELDS:
            self.query_one(f"#{field_id}-line", Static).update(Text(f"  {word}", style=skin.secondary))
        self.query_one("#voice-voice", Input).focus()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()
        order = [field_id for field_id, _word, _hint in FIELDS]
        position = order.index(event.input.id)
        if event.input.id == "voice-voice" and event.input.value.strip():
            # A recurring voice has no recording or label to give.
            position = order.index("voice-label")
        if position + 1 < len(order):
            self.query_one(f"#{order[position + 1]}", Input).focus()
            return
        self._show_sample()

    def _values(self) -> tuple[str, str, str, str, str]:
        voice, recording, label, name, person = (
            self.query_one(f"#{field_id}", Input).value.strip() for field_id, _word, _hint in FIELDS
        )
        return voice, recording, label, name, person

    def _show_sample(self) -> None:
        voice, recording, label, name, person = self._values()
        if not (name and (voice or (recording and label))):
            self.app.notify("Fill in a voice id or the recording and the label, and the name.", severity="warning")
            return
        self.query_one("#voice-recovery", RecoveryPanel).hide()
        sample = (lambda: self.app.backend.voice_print_sample(voice)) if voice else (
            lambda: self.app.backend.voice_sample(recording, label)
        )
        self.run_backend(
            sample,
            lambda shown: self._ask(voice, recording, label, name, person, shown),
            self._on_error,
            group="voice-sample",
        )

    def _ask(self, voice: str, recording: str, label: str, name: str, person: str, sample: dict) -> None:
        facts = [fit(line, self.content_budget() - 4) for line in sample.get("lines") or []]
        linked = f", linked to the person page {person}" if person else ""
        if voice:
            what = f"The voice {voice} speaks in {sample.get('spans', 0)} turn(s) of {sample.get('recordings', 0)} recording(s)"
            effect = f"Keeping this voice stores its voiceprint as {name}{linked} and renames it in those recordings."
            declined = "the voice stays in the review queue"
        else:
            what = f"{label} speaks in {sample.get('spans', 0)} stretch(es) of this recording"
            effect = f"Keeping this voice reads the audio and stores a voiceprint as {name}{linked}."
            declined = "no audio is read"
        self.query_one("#voice-recovery", RecoveryPanel).show(
            state="idle",
            word="confirm",
            what=what,
            facts=[*facts, effect],
            options=[("keep", f"Keep this voice as {name}", ""), ("cancel", "Do not keep it", declined)],
            budget=self.content_budget(),
        )
        self._pending = (voice, recording, label, name, person)

    def on_recovery_panel_chosen(self, event: RecoveryPanel.Chosen) -> None:
        event.stop()
        self.query_one("#voice-recovery", RecoveryPanel).hide()
        if event.action != "keep":
            self.query_one("#voice-name", Input).focus()
            return
        voice, recording, label, name, person = self._pending
        keep = (lambda: self.app.backend.voice_keep(voice, name, person or None)) if voice else (
            lambda: self.app.backend.voice_enroll(recording, label, name, person or None)
        )
        self.run_backend(
            keep,
            lambda kept: self._kept(name, kept),
            self._on_error,
            group="voice-enroll",
        )

    def _kept(self, name: str, kept: dict) -> None:
        linked = f", linked to {kept['person']}" if kept.get("person") else ""
        renamed = ""
        if "relabelled" in kept:
            missed = len(kept.get("not_relabelled") or [])
            renamed = f"; renamed in {kept['relabelled']} recording(s)" + (f", not in {missed}" if missed else "")
        line = receipt(
            self.app.skin, "warn" if "not_relabelled" in kept and kept["not_relabelled"] else "done", "voice kept",
            f"{name} ({kept.get('samples', 1)} sample(s){linked}{renamed})",
            budget=self.content_budget(),
        )
        self.query_one("#voice-status", Static).update(Text("  ").append_text(line))
        self.app.record_receipt("done", "voice kept", name)

    def _on_error(self, error: BackendError) -> None:
        self.query_one("#voice-recovery", RecoveryPanel).show(
            state="fail",
            word="not kept",
            what=error.message,
            facts=["No voice was stored.", error.code] + ([error.remediation] if error.remediation else []),
            options=[("edit", "Change the voice, recording, label, name or person", "")],
            budget=self.content_budget(),
        )
