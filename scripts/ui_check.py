"""用 Chrome DevTools 协议走一遍真实页面：初始设置 → 试课 → 学新词 → 自由对话（工具卡）。

用法（服务已启动）：
    .venv\\Scripts\\python.exe scripts\\ui_check.py
截图落在 data\\ui_home.png / ui_training.png / ui_free.png
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

from websocket import create_connection

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CHROME = r"C:\Program Files\Google\Chrome\Application\chrome.exe"
PORT = 9222
DATA = os.path.join(ROOT, "data")

PROC = None
WS = None
SEQ = 0


def wait_target():
    for _ in range(40):
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json", timeout=3) as resp:
                targets = json.load(resp)
            pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
            if pages:
                return pages[0]["webSocketDebuggerUrl"]
        except Exception:
            pass
        time.sleep(0.5)
    raise RuntimeError("Chrome 调试端口没起来")


def send(method, **params):
    global SEQ
    SEQ += 1
    WS.send(json.dumps({"id": SEQ, "method": method, "params": params}))
    while True:
        message = json.loads(WS.recv())
        if message.get("id") == SEQ:
            return message


def ev(script):
    result = send(
        "Runtime.evaluate",
        expression=script,
        returnByValue=True,
        awaitPromise=True,
    )
    res = result.get("result", {})
    if res.get("exceptionDetails"):
        raise RuntimeError(json.dumps(res["exceptionDetails"], ensure_ascii=False)[:500])
    return res.get("result", {}).get("value")


def shot(name):
    data = send("Page.captureScreenshot", format="png")["result"]["data"]
    path = os.path.join(DATA, name)
    with open(path, "wb") as handle:
        handle.write(base64.b64decode(data))
    return path


def main():
    global PROC, WS

    PROC = subprocess.Popen(
        [
            CHROME,
            "--headless=new",
            "--disable-gpu",
            "--no-first-run",
            f"--remote-debugging-port={PORT}",
            f"--user-data-dir={os.path.join(tempfile.gettempdir(), 'coach_ui')}",
            "--window-size=1440,1200",
            "http://127.0.0.1:8000/",
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    WS = create_connection(wait_target(), timeout=60)
    send("Page.enable")
    send("Runtime.enable")

    # 每次用新的本机用户，保证从「第一次使用」开始
    send("Page.navigate", url="http://127.0.0.1:8000/")
    time.sleep(1.0)
    ev("localStorage.setItem('user_id', 'ui_' + Date.now())")
    send("Page.reload", ignoreCache=True)
    time.sleep(2.0)

    checks = []

    def check(name, ok, detail=""):
        print(("[PASS] " if ok else "[FAIL] ") + name + (" —— " + str(detail) if detail else ""))
        checks.append(ok)

    # 等首页加载完（loadHome 会请求 /session/start）
    for _ in range(40):
        if ev("document.readyState") == "complete" and ev(
            "!!document.querySelector('#home-new') && !document.querySelector('#home-new').hidden"
        ):
            break
        time.sleep(0.5)

    home_text = ev("document.querySelector('#home').innerText") or ""
    check("首页出现首次使用卡片", "先花一分钟做设置" in home_text, home_text[:60])
    shot("ui_home.png")

    ev("document.querySelector('#start-setting').click()")
    time.sleep(1.5)

    stage = ev("document.querySelector('#messages').innerText") or ""
    check("进入训练区并出选项卡", "PET" in stage, stage[:120])
    check("选项按钮渲染", ev("document.querySelectorAll('.choice').length") >= 5,
          ev("document.querySelectorAll('.choice').length"))

    ev("[...document.querySelectorAll('.choice')].find(b => b.innerText.includes('PET')).click()")
    time.sleep(1.2)
    ev("[...document.querySelectorAll('.choice')].find(b => b.innerText.includes('咖啡')).click()")
    time.sleep(2.0)

    word = ev("document.querySelector('.word-card .word-text') && document.querySelector('.word-card .word-text').textContent")
    example = ev("document.querySelector('.word-example') && document.querySelector('.word-example').textContent")
    check("试课出词卡", bool(word), word)
    shot("ui_trial.png")

    if example:
        ev(
            "(() => { const i = document.querySelector('#input'); "
            f"i.value = {json.dumps(example)}; i.dispatchEvent(new Event('input')); "
            "document.querySelector('#send').click(); })()"
        )
        time.sleep(3.5)

    # 诊断：页面尾部文字 + 后端记录的断点
    tail = (ev("document.querySelector('#messages').innerText") or "")[-300:]
    print("[诊断] 页面尾部：", tail.replace("\n", " | "))
    user_id = ev("localStorage.getItem('user_id')")
    print("[诊断] 页面用户：", user_id)
    try:
        with urllib.request.urlopen(
            f"http://127.0.0.1:8000/session/state?user_id={user_id}", timeout=10
        ) as resp:
            print("[诊断] 后端断点：", json.load(resp).get("progress"))
    except Exception as exc:
        print("[诊断] 读取断点失败：", exc)

    progress = ev("document.querySelector('#train-progress').innerText") or ""
    title = ev("document.querySelector('#train-title').innerText") or ""
    check("试课后进入学新词", ("词 1/" in progress) or ("学新词" in title), f"{title} / {progress}")
    shot("ui_training.png")

    # 读第一个词，验证分数条和进度推进
    example2 = ev("document.querySelector('.word-example') && document.querySelector('.word-example').textContent")
    if example2:
        ev(
            "(() => { const i = document.querySelector('#input'); "
            f"i.value = {json.dumps(example2)}; i.dispatchEvent(new Event('input')); "
            "document.querySelector('#send').click(); })()"
        )
        time.sleep(2.5)
    tail = (ev("document.querySelector('#messages').innerText") or "")[-200:]
    check("学新词后显示上一个词的分数", "上一个词" in tail and "分" in tail, tail.replace("\n", " | "))
    shot("ui_word_score.png")

    # 自由对话：验证工具卡与检索卡真的渲染
    ev("document.querySelector('#back-home').click()")
    time.sleep(1.0)
    ev("document.querySelector('#free-chat').click()")
    time.sleep(2.0)
    ev(
        "(() => { const i = document.querySelector('#input'); "
        "i.value = '请调用 query_word 查一下词库里的 latte，再说说怎么念';"
        "i.dispatchEvent(new Event('input')); document.querySelector('#send').click(); })()"
    )
    time.sleep(12)

    tool_cards = ev("document.querySelectorAll('.tool-card').length") or 0
    check("自由对话出现工具卡", tool_cards >= 1, tool_cards)
    check(
        "工具卡显示成功状态",
        bool(ev("document.querySelector('.tool-card.ok, .tool-card[data-ok=\"true\"]') ? 1 : 0")),
    )
    shot("ui_free.png")

    print()
    print(f"通过 {sum(1 for c in checks if c)} / 失败 {sum(1 for c in checks if not c)}")
    return 0 if all(checks) else 1


if __name__ == "__main__":
    try:
        sys.exit(main())
    finally:
        try:
            if WS:
                WS.close()
        except Exception:
            pass
        if PROC:
            PROC.terminate()
