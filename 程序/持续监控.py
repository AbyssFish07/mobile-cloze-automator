#!/usr/bin/env python3
"""无人值守跑批入口：检查手机与模型，拉起 campaign，异常自动续跑。

每次子进程输出同时写入“运行日志.txt”，进度看板可据此显示最近进展。
全部 15 套达到目标轮次后退出码为 0。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from phone_cloze_agent import AgentError, find_adb  # noqa: E402
from settings import load_settings  # noqa: E402

PYTHON = ROOT / ".venv" / "Scripts" / "python.exe"
CAMPAIGN = ROOT / "phone_cloze_campaign.py"
PROGRESS = ROOT / "强化训练进度.json"
LOG = ROOT / "运行日志.txt"

ADB: Path | None = None
SERIAL: str | None = None


def log(message: str) -> None:
    stamp = datetime.now().strftime("%H:%M:%S")
    line = f"[{stamp}] {message}"
    print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")
    except OSError:
        pass


def adb(*args: str, timeout: int = 20) -> subprocess.CompletedProcess[bytes]:
    assert ADB is not None
    command = [str(ADB)]
    if SERIAL:
        command += ["-s", SERIAL]
    command += list(args)
    return subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=timeout, check=False,
    )


def parse_sets(value: str) -> list[int]:
    numbers: list[int] = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start, end = part.split("-", 1)
            numbers.extend(range(int(start), int(end) + 1))
        else:
            numbers.append(int(part))
    return numbers


def parse_adb_devices(text: str) -> list[tuple[str, str]]:
    """解析 adb devices 输出，忽略服务启动提示与表头。"""
    lines = text.splitlines()
    start = 0
    for index, line in enumerate(lines):
        if line.strip().startswith("List of devices"):
            start = index + 1
            break
    devices: list[tuple[str, str]] = []
    known_states = {
        "device", "offline", "unauthorized", "recovery",
        "sideload", "bootloader", "host", "rescue", "no",
    }
    for line in lines[start:]:
        line = line.strip()
        if not line or line.startswith("*") or "daemon" in line.lower():
            continue
        parts = line.split()
        if len(parts) >= 2 and parts[1] in known_states:
            devices.append((parts[0], parts[1]))
    return devices


def device_ready() -> tuple[bool, str]:
    """返回手机是否已授权可用，以及不可用时的中文说明。"""
    try:
        result = adb("devices")
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"ADB 无法运行：{exc}"
    devices = parse_adb_devices(result.stdout.decode("utf-8", errors="replace"))

    if SERIAL:
        matched = [state for serial, state in devices if serial == SERIAL]
        if not matched:
            return False, f"没有找到序列号为 {SERIAL} 的手机，请检查数据线或去掉 --serial。"
        state = matched[0]
    else:
        if not devices:
            return False, (
                "未检测到手机。请用数据线连接手机，打开“开发者选项 → USB 调试”，"
                "并在手机弹窗中点“允许”。"
            )
        if len(devices) > 1:
            return False, "检测到多台手机，请只保留一台连接（或使用 --serial 指定序列号）。"
        state = devices[0][1]

    if state == "device":
        return True, ""
    if state == "unauthorized":
        return False, "手机还没有授权 USB 调试：请在手机弹窗中点“允许”，必要时重新插拔数据线。"
    if state == "offline":
        return False, "手机状态为 offline：请重新插拔数据线，等手机重新连接后再试。"
    return False, f"手机当前状态为 {state}，暂不可用。"


def pick_ollama_model(base_url: str, preferred: str) -> tuple[str | None, str]:
    """返回 Ollama 中实际可用的模型名：优先 preferred，其次同系列的已装模型。"""
    url = base_url.rstrip("/") + "/api/tags"
    try:
        with urllib.request.urlopen(url, timeout=2) as response:
            payload = json.load(response)
    except Exception:
        return None, "没有检测到本地 Ollama"
    names: set[str] = set()
    for item in payload.get("models", []) or []:
        for key in ("name", "model"):
            value = item.get(key)
            if isinstance(value, str):
                names.add(value)
    if preferred in names or f"{preferred}:latest" in names:
        return preferred, ""
    base = preferred.split(":", 1)[0]
    candidates = sorted(
        name for name in names if name == base or name.startswith(base + ":")
    )
    if candidates:
        return candidates[0], ""
    return None, f"Ollama 中没有模型 {preferred}"


def progress_summary(total_sets: int, target: int) -> str:
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return "进度不可读"
    sets = data.get("sets", {})
    done = sum(1 for value in sets.values() if value.get("complete"))
    rounds = sum(int(value.get("rounds", 0)) for value in sets.values())
    return f"{done}/{total_sets} 套完成，累计 {rounds}/{total_sets * target} 轮"


def last_error() -> str:
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return ""
    return str(data.get("last_error") or "")


def ensure_wechat() -> None:
    """最多按两次返回；仍不在微信就把微信拉回前台，绝不连续退到桌面。"""
    try:
        for _ in range(2):
            if foreground_package() == "com.tencent.mm":
                return
            adb("shell", "input", "keyevent", "4")
            time.sleep(0.8)
        if foreground_package() == "com.tencent.mm":
            return
        adb("shell", "monkey", "-p", "com.tencent.mm",
            "-c", "android.intent.category.LAUNCHER", "1")
        time.sleep(1.5)
        if foreground_package() != "com.tencent.mm":
            log("两次返回无效且微信未回到前台；不再继续按返回键，交由程序自行判断。")
    except (OSError, subprocess.TimeoutExpired) as exc:
        log(f"恢复微信前台时 ADB 无响应：{exc}")


def foreground_package() -> str:
    try:
        result = adb("shell", "dumpsys", "activity", "activities")
    except (OSError, subprocess.TimeoutExpired):
        return ""
    text = result.stdout.decode("utf-8", errors="replace")
    for line in reversed(text.splitlines()):
        if ("topResumedActivity=" in line or "mResumedActivity:" in line
                or "mResumedActivity=" in line):
            match = re.search(r"\b(com\.[\w.]+)/", line)
            if match:
                return match.group(1)
    return ""


FATAL_HINTS = {
    "无法安全确定套号": "当前停在答题页但没有套题记录，请先回到“听力随身练”任务首页再重新运行。",
    "未找到 ADB": "没有找到 ADB，请重新运行“开始答题.cmd”自动安装，或手动运行“程序\\安装依赖.cmd”。",
}


def main(argv: list[str] | None = None) -> int:
    global ADB, SERIAL
    settings = load_settings()
    parser = argparse.ArgumentParser(description="自动完成 1-15 套强化练习的守护入口")
    parser.add_argument("--sets", default=settings["sets"])
    parser.add_argument("--target-rounds", type=int, default=settings["target_rounds"])
    parser.add_argument("--serial", help="手机序列号；只有一台设备时省略")
    parser.add_argument("--max-restarts", type=int, default=40)
    parser.add_argument("--no-model", action="store_true", help="强制不调用 Ollama")
    parser.add_argument("--model", default="qwen3.5:9b")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434")
    args = parser.parse_args(argv)

    SERIAL = args.serial
    if not PYTHON.exists():
        log("未找到运行环境，请先运行“程序\\安装依赖.cmd”，或直接重新双击“开始答题.cmd”。")
        return 1

    try:
        ADB = find_adb()
    except AgentError as exc:
        log(str(exc))
        return 1

    try:
        numbers = parse_sets(args.sets)
    except ValueError:
        log(f"套题范围写法不正确：{args.sets}")
        return 1
    if not numbers:
        log(f"套题范围为空：{args.sets}")
        return 1
    total = len(numbers)

    ready, reason = device_ready()
    if not ready:
        log(reason)
        return 3

    use_model = not args.no_model
    if use_model:
        picked, reason = pick_ollama_model(args.ollama_url, args.model)
        if picked:
            if picked != args.model:
                log(f"使用本地模型 {picked}。")
            args.model = picked
        else:
            log(f"{reason}，自动改用无模型模式（速度会慢一些）。")
            use_model = False

    LOG.touch(exist_ok=True)
    log(f"准备开始：{args.sets} 套，每套补到 {args.target_rounds} 轮。")
    restarts = 0
    while True:
        ready, reason = device_ready()
        if not ready:
            log(reason)
            return 3

        command = [
            str(PYTHON), "-u", str(CAMPAIGN),
            "--sets", args.sets, "--target-rounds", str(args.target_rounds),
            "--model", args.model, "--ollama", args.ollama_url,
        ]
        if SERIAL:
            command += ["--serial", SERIAL]
        if not use_model:
            command += ["--no-model"]

        env = os.environ.copy()
        env["PYTHONUNBUFFERED"] = "1"
        env["PYTHONIOENCODING"] = "utf-8"
        env["PYTHONUTF8"] = "1"

        log(f"启动批量任务（{progress_summary(total, args.target_rounds)}）。")
        process = subprocess.Popen(
            command, cwd=str(ROOT), env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            text=True, encoding="utf-8", errors="replace", bufsize=1,
        )
        assert process.stdout is not None
        with LOG.open("a", encoding="utf-8") as handle:
            for line in process.stdout:
                handle.write(line)
                handle.flush()
                print(line, end="", flush=True)
        code = process.wait()
        if code == 0:
            log(f"全部完成。{progress_summary(total, args.target_rounds)}")
            return 0

        restarts += 1
        error = last_error()
        for hint, advice in FATAL_HINTS.items():
            if hint in error:
                log(f"已停止：{error}")
                log(advice)
                return 2
        log(f"任务异常退出（exit={code}，第 {restarts} 次重启）。")
        if restarts > args.max_restarts:
            log("重启次数已达上限，停止守护；请查看进度看板与 debug 现场后人工处理。")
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
