"""Проверочные запросы через балансировщик.
python check.py process   — 9 запросов GET /process (раздел III.4)
python check.py visits    — 30 POST /visits + 3 GET /visits (раздел IV)
python check.py instances — состояние пула
"""
import sys

import requests

BASE = "http://localhost:8000"


def process():
    for n in range(9):
        r = requests.get(f"{BASE}/process", timeout=5)
        print(f"запрос {n}: {r.status_code} {r.json()}")


def visits():
    for n in range(30):
        r = requests.post(f"{BASE}/visits", timeout=5)
        print(f"POST {n + 1:2}: {r.json()}")
    for n in range(3):
        r = requests.get(f"{BASE}/visits", timeout=5)
        print(f"GET  {n + 1}: {r.json()}")


def instances():
    for item in requests.get(f"{BASE}/instances", timeout=5).json():
        print(item)


if __name__ == "__main__":
    {"process": process, "visits": visits, "instances": instances}[sys.argv[1]]()
