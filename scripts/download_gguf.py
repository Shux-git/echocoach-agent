"""从 HF 镜像下载 Qwen2.5-3B-Instruct GGUF（支持断点续传）。

用法：
    .venv\\Scripts\\python.exe scripts\\download_gguf.py
下载完成后再执行：
    ollama create qwen2.5-3b-coach -f Modelfile.qwen
"""

import os
import sys
import time

import requests

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(ROOT, "models")
OUT_FILE = os.path.join(OUT_DIR, "qwen2.5-3b-instruct-q4_k_m.gguf")

URL = (
    "https://hf-mirror.com/Qwen/Qwen2.5-3B-Instruct-GGUF/resolve/main/"
    "qwen2.5-3b-instruct-q4_k_m.gguf"
)


def main():
    os.makedirs(OUT_DIR, exist_ok=True)

    start = os.path.getsize(OUT_FILE) if os.path.exists(OUT_FILE) else 0
    headers = {"Range": f"bytes={start}-"} if start else {}

    print(f"目标：{OUT_FILE}")
    print(f"已下载 {start / 1024 / 1024:.1f} MB，从断点继续")

    started_at = time.time()
    written = start
    last_report = 0

    with requests.get(URL, stream=True, timeout=(15, 120), headers=headers) as resp:
        if resp.status_code not in (200, 206):
            print("下载失败：HTTP", resp.status_code, resp.text[:200])
            return 1

        total = int(resp.headers.get("Content-Length") or 0) + start
        mode = "ab" if start and resp.status_code == 206 else "wb"

        with open(OUT_FILE, mode) as handle:
            for chunk in resp.iter_content(chunk_size=4 * 1024 * 1024):
                if not chunk:
                    continue
                handle.write(chunk)
                written += len(chunk)

                if written - last_report >= 100 * 1024 * 1024:
                    last_report = written
                    elapsed = max(time.time() - started_at, 1)
                    speed = (written - start) / elapsed / 1024 / 1024
                    percent = (written / total * 100) if total else 0
                    print(
                        f"{written / 1024 / 1024:.0f} MB / "
                        f"{total / 1024 / 1024:.0f} MB（{percent:.0f}%），"
                        f"{speed:.1f} MB/s"
                    )
                    sys.stdout.flush()

    size = os.path.getsize(OUT_FILE)
    print(f"完成：{size / 1024 / 1024:.1f} MB")
    return 0


if __name__ == "__main__":
    sys.exit(main())
