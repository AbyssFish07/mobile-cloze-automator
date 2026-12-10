#!/usr/bin/env python3
"""守护式批量运行：异常退出后自动回到微信并续跑，直到 15 套全部达到目标轮次。

每次子进程输出同时写入“运行日志.txt”，看板可据此显示最近进展。
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
CAMPAIGN = ROOT / "phone_cloze_campaign.py"
PROGRESS = ROOT / "强化训练进度.json"
LOG = ROOT / "运行日志.txt"
ADB = ROOT / ".tools" / "platform-tools" / "adb.exe"
MAX_RESTARTS = 40


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def adb(*args: str) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [str(ADB), "-s", "10CF7U0H340046D", *args],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )


def foreground_package() -> str:
    result = adb("shell", "dumpsys", "activity", "activities")
    text = result.stdout.decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        if "topResumedActivity=" in line or "mResumedActivity:" in line or "mResumedActivity=" in line:
            match = re.search(r"\b(com\.[\w.]+)/", line)
            if match:
                return match.group(1)
    return ""


def ensure_wechat() -> None:
    """最多按两次返回；仍不在微信就把微信拉回前台，绝不连续退到桌面。"""
    for _ in range(2):
        if foreground_package() == "com.tencent.mm":
            return
        adb("shell", "input", "keyevent", "4")
        time.sleep(0.8)
    if foreground_package() == "com.tencent.mm":
        return
    adb("shell", "monkey", "-p", "com.tencent.mm", "-c", "android.intent.category.LAUNCHER", "1")
    time.sleep(1.5)
    if foreground_package() != "com.tencent.mm":
        log("两次返回无效且微信未回到前台；不再继续按返回键，交由程序自行判断。")


def progress_summary() -> str:
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "进度不可读"
    sets = data.get("sets", {})
    done = sum(1 for v in sets.values() if v.get("complete"))
    rounds = sum(int(v.get("rounds", 0)) for v in sets.values())
    return f"{done}/15 套完成，累计 {rounds}/45 轮"


def main() -> int:
    if not PYTHON.exists():
        log("未找到 .venv，请先运行“安装依赖.cmd”。")
        return 1
    LOG.touch(exist_ok=True)
    log("守护进程启动。")
    restarts = 0
    while True:
        log(f"启动批量任务（{progress_summary()}）。")
        process = subprocess.Popen(
            [str(PYTHON), str(CAMPAIGN), "--sets", "1-15", "--target-rounds", "3"],
            cwd=str(ROOT),
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
        )
        assert process.stdout is not None
        with LOG.open("a", encoding="utf-8") as handle:
            for line in process.stdout:
                handle.write(line)
                handle.flush()
                print(line, end="", flush=True)
        code = process.wait()
        if code == 0:
            log(f"全部完成。{progress_summary()}")
            return 0
        restarts += 1
        log(f"任务异常退出（exit={code}，第 {restarts} 次重启）。")
        if restarts > MAX_RESTARTS:
            log("重启次数已达上限，停止守护；请查看现场截图后人工处理。")
            return 2
        ensure_wechat()
        pause = min(8 + restarts * 2, 30)
        log(f"{pause} 秒后自动续跑。")
        time.sleep(pause)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        log("已手动停止守护。")
        raise SystemExit(130)
