"""Put one test message into the mailbox of extension argv[1] (run as the user asterisk on a test machine)."""
import os
import struct
import sys
import time
import wave

box = f"/var/spool/asterisk/voicemail/fusionvoice/{int(sys.argv[1])}/INBOX"
os.makedirs(box, exist_ok=True)
with wave.open(box + "/msg0000.wav", "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(8000)
    w.writeframes(b"".join(struct.pack("<h", 3000 if (i // 20) % 2 else -3000) for i in range(16000)))
with open(box + "/msg0000.txt", "w") as f:
    f.write(f'[message]\ncallerid="Test" <+910000012345>\norigtime={int(time.time())}\nduration=2\n')
