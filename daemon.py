#!/usr/bin/env python3
"""Run the agent system in a loop. Usage: python daemon.py [interval_minutes]"""
from __future__ import annotations

import subprocess
import sys
import time
from datetime import datetime

INTERVAL = int(sys.argv[1]) * 60 if len(sys.argv) > 1 else 15 * 60  # default 15 min

print(f"🔁 Agent daemon started — running every {INTERVAL // 60}min")

while True:
    now = datetime.now().strftime("%H:%M:%S")
    print(f"\n[{now}] Starting run...")
    try:
        subprocess.run(
            [sys.executable, "run.py", "ClamonTech/agent-system"],
            timeout=INTERVAL - 30,  # leave 30s buffer
        )
    except subprocess.TimeoutExpired:
        print(f"[{now}] ⚠️  Run timed out, will retry next tick")
    except Exception as e:
        print(f"[{now}] 💥 {e}")

    print(f"[{datetime.now().strftime('%H:%M:%S')}] Sleeping {INTERVAL // 60}min...")
    time.sleep(INTERVAL)
