## 2026-12-03 — A fix to one copy of a clip left the other copy broken

#576 clipped the switch brief's latest messages by encoded bytes, after a
message of control characters escaped past the whole 16 KB section. The merge
packet kept its own copy of the same loop, clipped only by characters, so the
same message still emptied its recent conversation, and with no saved items
the whole saved-memory block vanished. When a fix lands in one copy of a
loop, grep for the other copies in the same change.

