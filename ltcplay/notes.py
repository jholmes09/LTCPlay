"""Operator notes (Jeff, 2026-11-29): "a notes section both on phone and
rack screen. Somewhere to quickly write down issues and other comments.
These should be time stamped."

A note is a few words a person typed, with the engine's own wall time, who
was signed in and which screen it came from. Notes are only ever added:
nothing here edits or removes one. They live in ltcplay_notes.jsonl in the
settings folder, one JSON object a line, appended and flushed to the disk
before the press is answered, so a note the page says was saved is on the
disk. A line that cannot be read (a torn last line after a power cut) is
skipped, never fatal, and never rewritten.

Nothing here touches the rig, the schedule or any arm.
"""

import json
import os
import threading

NOTES_FILE = "ltcplay_notes.jsonl"
MAX_CHARS = 500        # one note
VIEW_MAX = 100         # the newest this many go to a page
# The file is read whole for a view: past this size only its tail is read
# (a note is at most a few hundred bytes, so this is thousands of notes).
TAIL_BYTES = 256 * 1024


def clean(text):
    """A note's text as it is stored: one line of plain text, no control
    characters, trimmed; or ValueError saying what is wrong."""
    if not isinstance(text, str):
        raise ValueError("A note is text.")
    t = " ".join("".join(c if c >= " " and c != "\x7f" else " "
                         for c in text).split())
    if not t:
        raise ValueError("The note is empty. Nothing was saved.")
    if len(t) > MAX_CHARS:
        raise ValueError(f"A note is at most {MAX_CHARS} characters; this "
                         f"one is {len(t)}. Nothing was saved.")
    return t


class Notes:
    def __init__(self, folder, wall):
        self.path = os.path.join(folder, NOTES_FILE)
        self._wall = wall
        self._lock = threading.Lock()

    def add(self, text, who, screen):
        """Append one note: the stored note, or ValueError (its text) or
        OSError (the disk). The time is the engine's, never the page's."""
        note = {"at": int(self._wall() * 1000), "who": str(who or ""),
                "screen": str(screen or ""), "text": clean(text)}
        line = json.dumps(note, ensure_ascii=False) + "\n"
        with self._lock:
            # A torn last line (no newline) must not swallow this note.
            lead = ""
            try:
                with open(self.path, "rb") as fh:
                    fh.seek(0, os.SEEK_END)
                    if fh.tell():
                        fh.seek(-1, os.SEEK_END)
                        if fh.read(1) != b"\n":
                            lead = "\n"
            except FileNotFoundError:
                pass
            with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
                fh.write(lead + line)
                fh.flush()
                os.fsync(fh.fileno())
        return note

    def view(self):
        """The newest VIEW_MAX notes, newest first, and how many lines
        could not be read. Never raises: a file that cannot be opened is
        said in "error"."""
        out, bad = [], 0
        try:
            with self._lock:
                try:
                    with open(self.path, "rb") as fh:
                        fh.seek(0, os.SEEK_END)
                        size = fh.tell()
                        start = max(0, size - TAIL_BYTES)
                        fh.seek(start)
                        raw = fh.read()
                except FileNotFoundError:
                    return {"notes": [], "unreadable": 0, "error": "",
                            "max_chars": MAX_CHARS}
            lines = raw.split(b"\n")
            if start:
                lines = lines[1:]        # the first is cut mid line
            for ln in lines:
                if not ln.strip():
                    continue
                try:
                    d = json.loads(ln.decode("utf-8"))
                    if not isinstance(d, dict) or \
                            not isinstance(d.get("text"), str) or \
                            isinstance(d.get("at"), bool) or \
                            not isinstance(d.get("at"), int):
                        raise ValueError
                    out.append({"at": d["at"], "who": str(d.get("who", "")),
                                "screen": str(d.get("screen", "")),
                                "text": d["text"][:MAX_CHARS]})
                except (ValueError, UnicodeDecodeError):
                    bad += 1
        except OSError as e:
            return {"notes": [], "unreadable": 0, "max_chars": MAX_CHARS,
                    "error": f"The notes could not be read ({e})."}
        return {"notes": out[-VIEW_MAX:][::-1], "unreadable": bad,
                "error": "", "max_chars": MAX_CHARS}
