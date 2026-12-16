"""Affiche l'occupation VRAM et les processus qui l'utilisent.

Usage : python scripts/check_vram.py [--watch]
"""

import sys
import time

import pynvml


def show() -> None:
    h = pynvml.nvmlDeviceGetHandleByIndex(0)
    mem = pynvml.nvmlDeviceGetMemoryInfo(h)
    name = pynvml.nvmlDeviceGetName(h)
    print(f"{name} : {mem.used / 2**30:.2f} / {mem.total / 2**30:.2f} Go utilisés "
          f"({mem.free / 2**30:.2f} Go libres)")
    try:
        procs = pynvml.nvmlDeviceGetComputeRunningProcesses(h)
        for p in procs:
            used = (p.usedGpuMemory or 0) / 2**30
            print(f"  pid {p.pid:>6} : {used:.2f} Go")
    except pynvml.NVMLError:
        print("  (détail par processus indisponible sous Windows en mode WDDM)")


def main() -> None:
    pynvml.nvmlInit()
    try:
        if "--watch" in sys.argv:
            while True:
                show()
                time.sleep(1)
        else:
            show()
    finally:
        pynvml.nvmlShutdown()


if __name__ == "__main__":
    main()
