"""Pings the deployed Space. Exit 1 if it is down."""
import os
import sys

import requests

url = os.environ["SPACE_URL"]
r = requests.get(url, timeout=30)
print(url, r.status_code)
sys.exit(0 if r.ok else 1)
