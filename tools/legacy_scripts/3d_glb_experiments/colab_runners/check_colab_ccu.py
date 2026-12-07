import os
import sys

devnull = open(os.devnull, "r", encoding="utf-8")
os.dup2(devnull.fileno(), 0)
sys.stdin = devnull

from colab_cli.common import state

active = state.client.list_assignments()
info = state.client.get_consumption_user_info()
print("ACTIVE_COUNT:", len(active), [(a.accelerator.value, a.endpoint) for a in active])
print("CCU_INFO:", info.model_dump())
