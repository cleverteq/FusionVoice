"""Log one test phone in with the given extension and password; prints the SIP status code. Usage: register_check.py EXT PASSWORD"""
import os
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from sipphone import Phone      # noqa: E402

ip = subprocess.run(["hostname", "-I"], capture_output=True).stdout.decode().split()[0]
phone = Phone(ip, (ip, 5060), sys.argv[1], sys.argv[2])
print(phone.register())
phone.close()
