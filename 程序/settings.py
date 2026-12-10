"""运行配置的唯一来源：读取同目录下的 config.json。

正常只认 config.json；文件缺失、JSON 写错或字段非法时，自动退回每套 3 轮。
"""
from __future__ import annotations

import json
from pathlib import Path

CONFIG_PATH = Path(__file__).with_name("config.json")
FALLBACK_SETS = "1-15"
FALLBACK_TARGET_ROUNDS = 3


def _fallback() -> dict:
    return {"sets": FALLBACK_SETS, "target_rounds": FALLBACK_TARGET_ROUNDS}


def load_settings() -> dict:
    """读取并校验配置；任何读取/格式/字段错误都退回 3 轮。"""
    try:
        loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return _fallback()
    if not isinstance(loaded, dict):
        return _fallback()

    target = loaded.get("target_rounds")
    if not isinstance(target, int) or isinstance(target, bool) or target < 1:
        target = FALLBACK_TARGET_ROUNDS

    sets = loaded.get("sets")
    if not isinstance(sets, str) or not sets.strip():
        sets = FALLBACK_SETS
    return {"sets": sets.strip(), "target_rounds": target}


def count_sets(text: str) -> int:
    """把 "1-15" / "1,3-5" 这样的写法换算成套数。"""
    total = 0
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            if "-" in part:
                start, end = part.split("-", 1)
                total += abs(int(end) - int(start)) + 1
            else:
                int(part)
                total += 1
        except ValueError:
            continue
    return max(total, 1)
