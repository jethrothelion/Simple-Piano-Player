"""Hearing a MIDI device: a port that says when something has arrived.

Checked against a stand-in for rtmidi's port, which is all a test can have:
what a port hands out and in what order, what it tells its listener, how it
closes, and that a piano window hears a message sent from another thread on
its own.
"""

import threading

from PySide6.QtCore import QCoreApplication, QThread

from pianoplayer import midi
from pianoplayer.player_window import PlayerWindow


class _Handle:
    """The little of `rtmidi.MidiIn` that a port touches."""

    def __init__(self):
        self.callback = None
        self.buffered = []
        self.calls = []

    def set_callback(self, callback):
        self.callback = callback

    def cancel_callback(self):
        self.calls.append("cancel_callback")
        self.callback = None

    def get_message(self):
        return (self.buffered.pop(0), 0.0) if self.buffered else None

    def close_port(self):
        self.calls.append("close_port")

    def delete(self):
        self.calls.append("delete")

    def send(self, *data):
        """Deliver a message the way rtmidi would, to whichever end is open."""
        if self.callback is not None:
            self.callback((list(data), 0.0), None)
        else:
            self.buffered.append(list(data))


PEDAL_DOWN = (0xB0, 64, 127)
C4_DOWN = (0x90, 60, 90)
C4_UP = (0x80, 60, 0)


def test_a_port_with_a_listener_tells_it_of_every_message():
    handle = _Handle()
    told = []
    port = midi.MidiInputPort(handle, "Keys", lambda: told.append(True))
    handle.send(*PEDAL_DOWN)
    handle.send(*C4_DOWN)
    assert len(told) == 2
    assert port.poll() == [
        midi.ControlChange(64, 127),
        midi.NoteEvent(60, 90, is_on=True),
    ]
    assert port.poll() == [], "handed out once"


def test_a_port_with_no_listener_is_drained_from_rtmidis_own_buffer():
    handle = _Handle()
    port = midi.MidiInputPort(handle, "Keys")
    assert handle.callback is None
    handle.send(*C4_DOWN)
    handle.send(*C4_UP)
    assert port.poll() == [
        midi.NoteEvent(60, 90, is_on=True),
        midi.NoteEvent(60, 0, is_on=False),
    ]


def test_closing_takes_the_callback_off_before_the_port_is_closed(monkeypatch):
    """Closed the other way round, rtmidi and a late callback deadlock."""
    handle = _Handle()
    port = midi.MidiInputPort(handle, "Keys", lambda: None)
    monkeypatch.setattr(
        midi.time, "sleep", lambda seconds: handle.calls.append("let go")
    )
    port.close()
    assert handle.calls == ["cancel_callback", "let go", "close_port", "delete"]
    assert port.closed
    port.close()  # twice is fine
    assert len(handle.calls) == 4


def test_a_polled_port_closes_without_waiting():
    handle = _Handle()
    midi.MidiInputPort(handle, "Keys").close()
    assert handle.calls == ["close_port", "delete"]


def test_a_window_hears_a_message_sent_from_another_thread(monkeypatch):
    handle = _Handle()
    monkeypatch.setattr(
        midi,
        "open_input",
        lambda name, on_arrival=None: midi.MidiInputPort(handle, name, on_arrival),
    )
    window = PlayerWindow(midi.MidiDevice("Keys", midi.INPUT))
    heard_on = []
    window.piano_roll.note_lit.connect(
        lambda note, _velocity: heard_on.append(QThread.currentThread())
    )

    sender = threading.Thread(target=handle.send, args=C4_DOWN)
    sender.start()
    sender.join()
    assert window.piano_roll.held_notes == [], "not before the event loop turns"

    QCoreApplication.processEvents()
    assert window.piano_roll.held_notes == [60]
    assert heard_on == [QThread.currentThread()], "on the window's own thread"

    window.close()
    assert handle.calls[:2] == ["cancel_callback", "close_port"]
