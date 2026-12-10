#!/usr/bin/env python3
"""常驻 uiautomator2 + 本地 Ollama 的整套英语填空自动答题程序。

只操作当前微信答题页面；不主动切换应用、旋转屏幕或改变缩放。
可独立自动完成一套，也可通过命令行或 stdin/stdout JSON Lines 由其他 AI 接管。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
import sys
import threading
import time
import traceback
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

import requests

from phone_cloze_agent import (
    ANCHOR_TEXT,
    SOURCE_PREFIX,
    WORD_RE,
    AdbDevice,
    AgentError,
    Bounds,
    Candidate,
    ClozeQuestion,
    Hierarchy,
    OllamaClient,
    Solution,
    UiNode,
    _choose_assignment,
    _clean_text,
    _has_english,
    _join_question_parts,
    _looks_like_blank,
    extract_candidates,
    find_adb,
    hierarchy_from_xml,
    parse_brute_progress,
    parse_cloze_hierarchy,
)

KEYBOARD_ANCHOR = "按照编号输入答案"
COMPLETE_TEXT = "完成强化练习"
WECHAT_PACKAGE = "com.tencent.mm"
CIRCLED_RE = re.compile(r"[①②③④⑤⑥⑦⑧⑨⑩]")
NUMBER_RE = re.compile(r"^\s*(\d{1,2})\s*[.、]")
ANSWER_RE = re.compile(r"(?<!\d)(\d{1,2})\s*[.、．]\s*([A-Za-z]+(?:[-'][A-Za-z]+)?)")
RESIDUAL_RETRY_ERROR = "剩余候选无法覆盖所有空；可能存在未提交的残留答案，请先清空选择。"
PERMUTATION_RETRY_ERROR = "无法生成新的候选词排列，请先清空选择后重试。"
RETRYABLE_ERRORS = (
    RESIDUAL_RETRY_ERROR,
    PERMUTATION_RETRY_ERROR,
    "恢复阶段没有定位到答题槽位。",
    "恢复阶段没有找到候选词区域。",
    "恢复阶段没有定位到试题来源。",
    "等待后仍未识别答题页面",
)


class NeedsTakeover(AgentError):
    """页面或答案无法可靠处理，保留现场并请求人工/其他 AI 接管。"""


@dataclass(frozen=True)
class InputField:
    bounds: Bounds
    value: str | None


@dataclass(frozen=True)
class KeyboardQuestion:
    text: str
    blank_count: int
    inputs: tuple[InputField, ...]
    package: str
    remaining_blanks: int = 0


@dataclass(frozen=True)
class RecoverySlot:
    value: str | None
    locked: bool
    bounds: Bounds


class FastDevice:
    """uiautomator2 手机服务常驻，电脑端使用端口转发和 HTTP 长会话。"""

    def __init__(self, adb_path: Path, serial: str | None = None, port: int = 9008) -> None:
        try:
            import uiautomator2 as u2
        except ImportError as exc:
            raise AgentError("缺少 uiautomator2。请先运行“安装依赖.cmd”。") from exc

        self.adb = AdbDevice(adb_path, serial)
        self.adb.select_device()
        self.serial = self.adb.serial
        os.environ["ANDROID_SERIAL"] = self.serial or ""
        os.environ["PATH"] = f"{adb_path.parent}{os.pathsep}{os.environ.get('PATH', '')}"
        try:
            self._u2 = u2.connect(self.serial, port=port)
            self.width, self.height = self._u2.window_size()
        except Exception as exc:
            raise AgentError(f"无法启动 uiautomator2 服务：{exc}") from exc

        self.device_port = port
        self.local_port = _free_port()
        forwarded = self.adb._run("forward", f"tcp:{self.local_port}", f"tcp:{port}")
        if forwarded.returncode != 0:
            detail = forwarded.stderr.decode("utf-8", errors="replace")
            raise AgentError(f"ADB 端口转发失败：{detail}")
        self.session = requests.Session()
        self.session.trust_env = False
        self.session.headers.update({"Content-Type": "application/json", "Connection": "keep-alive"})
        self.url = f"http://127.0.0.1:{self.local_port}/jsonrpc/0"
        self._rpc_id = 0
        self.dumps = 0
        self.taps = 0

    def _rpc(self, method: str, params: list[Any]) -> Any:
        self._rpc_id += 1
        body = {"jsonrpc": "2.0", "id": self._rpc_id, "method": method, "params": params}
        try:
            response = self.session.post(self.url, json=body, timeout=8)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError) as exc:
            raise AgentError(f"uiautomator2 请求失败（{method}）：{exc}") from exc
        if "error" in payload:
            raise AgentError(f"手机端 {method} 返回错误：{payload['error']}")
        return payload.get("result")

    def dump_hierarchy(self) -> str:
        self.dumps += 1
        content = self._rpc("dumpWindowHierarchy", [False, 50])
        if not content or "<hierarchy" not in content:
            raise AgentError("uiautomator2 返回了空控件树。")
        return content

    def hierarchy(self) -> Hierarchy:
        return hierarchy_from_xml(self.dump_hierarchy())

    def tap(self, x: int, y: int) -> None:
        self.taps += 1
        # 避开系统手势区和状态栏，防止边角点击被识别成上滑手势。
        safe_x = min(max(int(x), 20), self.width - 20)
        safe_y = min(max(int(y), 40), self.height - 80)
        self._rpc("click", [safe_x, safe_y])

    def batch_tap(self, points: Iterable[tuple[int, int]]) -> None:
        """固定虚拟键盘使用一次 ADB shell 连点，避免每字母一次电脑进程。"""
        points = list(points)
        if not points:
            return
        self.taps += len(points)
        script = "; ".join(f"input tap {int(x)} {int(y)}" for x, y in points)
        result = self.adb._run("shell", script, timeout=max(10, len(points) * 2))
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace")
            raise AgentError(f"批量点击失败：{detail}")

    def screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._u2.screenshot(str(path))
        except Exception as exc:
            raise AgentError(f"截图失败：{exc}") from exc

    def close(self) -> None:
        self.session.close()
        self.adb._run("forward", "--remove", f"tcp:{self.local_port}")


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _descendant_text(hierarchy: Hierarchy, node: UiNode) -> str:
    return _clean_text(" ".join(n.text for n in hierarchy.descendants(node) if not n.children and n.text))


def _text_nodes(hierarchy: Hierarchy, text: str, contains: bool = False) -> list[UiNode]:
    return [
        n for n in hierarchy.nodes
        if n.visible and ((text in n.text.strip()) if contains else (n.text.strip() == text))
    ]


def page_kind(hierarchy: Hierarchy) -> str:
    # 说明页缓存中也有“首次完成强化练习”等文字，结算标题必须精确匹配。
    if _text_nodes(hierarchy, COMPLETE_TEXT):
        return "complete"
    if _text_nodes(hierarchy, "下一题"):
        return "result"
    if _text_nodes(hierarchy, ANCHOR_TEXT, contains=True):
        return "selection"
    if _text_nodes(hierarchy, KEYBOARD_ANCHOR, contains=True):
        return "keyboard"
    if _text_nodes(hierarchy, "开始"):
        return "entry"
    return "unknown"


def ensure_wechat(hierarchy: Hierarchy, allow_other_apps: bool = False) -> None:
    package = hierarchy.package or next((n.package for n in hierarchy.nodes if n.package), "")
    if package != WECHAT_PACKAGE and not allow_other_apps:
        raise NeedsTakeover(f"当前页面属于 {package or '未知应用'}，不是微信；未执行点击。")


def question_number(hierarchy: Hierarchy) -> int | None:
    """只读取当前题干容器的题号，忽略小程序保留的说明页/旧题缓存。"""
    kind = page_kind(hierarchy)
    if kind not in {"selection", "keyboard", "result"}:
        return None
    sources = [
        n for n in hierarchy.nodes
        if n.visible and n.text.strip().startswith(SOURCE_PREFIX)
    ]
    if kind == "keyboard":
        anchors = _text_nodes(hierarchy, KEYBOARD_ANCHOR, contains=True)
        if not anchors and not sources:
            return None
        source_top = sources[-1].bounds.top if sources else anchors[-1].bounds.top
        return _number_above(hierarchy, source_top)
    anchors = _text_nodes(hierarchy, ANCHOR_TEXT, contains=True)
    if not anchors:
        anchors = _text_nodes(hierarchy, KEYBOARD_ANCHOR, contains=True)
    if not anchors:
        return None
    anchor = anchors[-1]
    source_top = sources[-1].bounds.top if sources else anchor.bounds.top
    return _number_above(hierarchy, source_top)


def _number_above(hierarchy: Hierarchy, source_top: int) -> int | None:
    """题号节点（形如“3.”）位于题干上方；取离“试题来源”最近的一个。"""
    best: tuple[int, int] | None = None
    for node in hierarchy.nodes:
        if not node.visible or node.children:
            continue
        if node.bounds.bottom > source_top:
            continue
        match = NUMBER_RE.match(node.text.strip())
        if not match:
            continue
        bottom = node.bounds.bottom
        if bottom < source_top - 1400:
            continue
        if best is None or bottom > best[0]:
            best = (bottom, int(match.group(1)))
    return best[1] if best is not None else None


def _question_root(hierarchy: Hierarchy, source: UiNode) -> UiNode:
    """“试题来源”可能嵌在题卡内部，按几何包含找同时含英文与来源的最小容器。"""
    candidates = [
        node for node in hierarchy.nodes
        if node.visible
        and node.bounds.left <= source.bounds.left
        and node.bounds.top <= source.bounds.top
        and node.bounds.right >= source.bounds.right
        and node.bounds.bottom >= source.bounds.bottom
        and any(
            _has_english(n.text)
            for n in hierarchy.descendants(node) if not n.children
        )
    ]
    if not candidates:
        raise NeedsTakeover("没有定位到英文题干容器。")
    return min(candidates, key=lambda n: n.bounds.width * n.bounds.height)


def _find_marker_inputs(hierarchy: Hierarchy, anchor: UiNode, submit_top: int) -> list[InputField]:
    """输入区域不可 clickable 时，按①②标记和同一行区域定位。"""
    markers = [
        n for n in hierarchy.nodes
        if n.visible and CIRCLED_RE.fullmatch(n.text.strip())
        and n.bounds.top >= anchor.bounds.bottom and n.bounds.bottom <= submit_top
    ]
    result: list[InputField] = []
    for marker in sorted(markers, key=lambda n: n.bounds.top):
        choices: list[tuple[int, int, UiNode, str | None]] = []
        marker_y = (marker.bounds.top + marker.bounds.bottom) / 2
        for node in hierarchy.nodes:
            if node.key == marker.key or not node.visible:
                continue
            if node.bounds.width < 300 or not (45 <= node.bounds.height <= 300):
                continue
            if node.bounds.left < marker.bounds.right:
                continue
            if not (node.bounds.top - 20 <= marker_y <= node.bounds.bottom + 20):
                continue
            raw = _clean_text(node.text)
            value: str | None = None
            if raw == "点击输入":
                priority = 0
            elif WORD_RE.fullmatch(raw):
                priority, value = 0, raw
            elif not raw:
                priority = 1
            else:
                continue
            choices.append((priority, node.bounds.width * node.bounds.height, node, value))
        if choices:
            _, _, node, value = min(choices, key=lambda item: (item[0], item[1]))
            result.append(InputField(node.bounds, value))
    return result


def _keyboard_question_text_by_ancestor(hierarchy: Hierarchy, source: UiNode) -> str:
    """在“试题来源”的祖先容器里按位置收集题干，适配题干被拆成多行子节点的页面。"""
    by_key = {node.key: node for node in hierarchy.nodes}
    chain: list[UiNode] = []
    key = source.parent
    while key is not None and key in by_key:
        node = by_key[key]
        chain.append(node)
        key = node.parent

    best: list[UiNode] | None = None
    best_area: float | None = None
    for ancestor in chain:
        leaves = [
            n for n in hierarchy.descendants(ancestor)
            if n.visible and not n.children and n.text.strip()
            and n.bounds.bottom <= source.bounds.top
            and not n.text.strip().startswith(SOURCE_PREFIX)
        ]
        has_question = any(
            _has_english(n.text) or CIRCLED_RE.search(n.text) for n in leaves
        )
        if not has_question:
            continue
        area = ancestor.bounds.width * ancestor.bounds.height
        if best_area is None or area < best_area:
            best, best_area = leaves, area
    if not best:
        return ""

    ordered = sorted(best, key=lambda n: n.order)
    start = 0
    numbered = [i for i, n in enumerate(ordered) if NUMBER_RE.match(n.text.strip())]
    if numbered:
        start = numbered[-1]
    parts: list[str] = []
    for node in ordered[start:]:
        text = node.text.strip()
        circled = len(CIRCLED_RE.findall(text))
        if circled and not _has_english(text):
            parts.extend(["____"] * circled)
            continue
        normalized = CIRCLED_RE.sub("____", text)
        if normalized.strip():
            parts.append(normalized)
    return _join_question_parts(parts)


def _keyboard_question_text(hierarchy: Hierarchy, source: UiNode) -> str:
    """按题号到试题来源之间的同级节点顺序拼接键盘题干。"""
    siblings = [
        n for n in hierarchy.nodes
        if n.visible and n.parent == source.parent and n.order < source.order
        and n.bounds.top < source.bounds.top
    ]
    siblings.sort(key=lambda n: n.order)
    start = 0
    numbered = [i for i, n in enumerate(siblings) if NUMBER_RE.match(n.text.strip())]
    if numbered:
        start = numbered[-1]
    parts: list[str] = []
    for node in siblings[start:]:
        descendants = [n for n in hierarchy.descendants(node) if n.visible]
        descendant_text = " ".join(n.text for n in descendants if not n.children)
        circled_count = len(CIRCLED_RE.findall(descendant_text))
        if node.children and circled_count and not any(_has_english(n.text) for n in descendants):
            parts.extend(["____"] * circled_count)
            continue
        for child in descendants:
            if child.key != node.key and child.children:
                continue
            if child.key != node.key and CIRCLED_RE.search(" ".join(
                n.text for n in hierarchy.descendants(node) if not n.children
            )) and not _has_english(descendant_text):
                continue
            if _looks_like_blank(child):
                parts.append("____")
            elif child.text.strip():
                text = CIRCLED_RE.sub("____", child.text.strip())
                # 纯①②节点已经代表空位，不能重复添加。
                if text.strip():
                    parts.append(text)
    return _join_question_parts(parts)


def parse_keyboard_hierarchy(hierarchy: Hierarchy) -> KeyboardQuestion:
    anchors = _text_nodes(hierarchy, KEYBOARD_ANCHOR, contains=True)
    if not anchors:
        raise NeedsTakeover("当前页面没有“按照编号输入答案”，不是支持的键盘填空页。")
    anchor = anchors[-1]
    sources = [
        n for n in hierarchy.nodes
        if n.visible and n.text.strip().startswith(SOURCE_PREFIX)
    ]
    if not sources:
        raise NeedsTakeover("键盘题中未定位到“试题来源”。")
    question_text = _keyboard_question_text(hierarchy, sources[-1])
    if not question_text.strip():
        # 新版页面把题干拆进多个子容器，“试题来源”单独占一行，同级拼接会取不到内容。
        # 此时从“试题来源”的祖先容器里按位置顺序收集题干叶子节点。
        question_text = _keyboard_question_text_by_ancestor(hierarchy, sources[-1])
    parts = [question_text]
    question_text = re.sub(r"(?:____\s*){2,}", lambda m: " ".join(["____"] * m.group(0).count("____")), question_text)

    submit_nodes = _text_nodes(hierarchy, "提交")
    submit_top = min((n.bounds.top for n in submit_nodes), default=10**9)
    candidates: list[UiNode] = []
    excluded = {"上一题", "提交", "下一题", "点击查看答案", "开始", "返回", "再练一次"}
    for node in hierarchy.nodes:
        if not node.visible or not node.clickable or node.children:
            continue
        if node.bounds.top < anchor.bounds.bottom or node.bounds.bottom > submit_top:
            continue
        if node.bounds.width < 300 or not (45 <= node.bounds.height <= 300):
            continue
        text = _descendant_text(hierarchy, node)
        if text in excluded or "点击查看答案" in text or ANSWER_RE.search(text):
            continue
        if node.class_name == "android.widget.Button":
            continue
        candidates.append(node)

    # 某些版本的可点击输入行是容器，文字在子节点中，因此再检查带子节点的容器。
    for node in hierarchy.nodes:
        if not node.visible or not node.clickable or not node.children:
            continue
        if node.bounds.top < anchor.bounds.bottom or node.bounds.bottom > submit_top:
            continue
        if node.bounds.width < 300 or not (45 <= node.bounds.height <= 300):
            continue
        text = _descendant_text(hierarchy, node)
        if text in excluded or "点击查看答案" in text or ANSWER_RE.search(text):
            continue
        if any(word in text for word in ("点击输入",)) or not text or WORD_RE.fullmatch(text.replace("①", "").replace("②", "").strip()):
            candidates.append(node)

    unique: dict[tuple[int, int, int, int], UiNode] = {}
    for node in candidates:
        b = node.bounds
        unique[(b.left, b.top, b.right, b.bottom)] = node
    rows = sorted(unique.values(), key=lambda n: (n.bounds.top, n.bounds.left, -n.bounds.width))
    filtered: list[UiNode] = []
    for node in rows:
        if any(other.bounds.left <= node.bounds.left and other.bounds.top <= node.bounds.top
               and other.bounds.right >= node.bounds.right and other.bounds.bottom >= node.bounds.bottom
               for other in filtered):
            continue
        filtered.append(node)

    inputs: list[InputField] = []
    for node in filtered:
        raw = _descendant_text(hierarchy, node)
        cleaned = CIRCLED_RE.sub("", raw).replace("点击输入", "").strip()
        value = cleaned if WORD_RE.fullmatch(cleaned) else None
        inputs.append(InputField(node.bounds, value))
    if not inputs:
        inputs = _find_marker_inputs(hierarchy, anchor, submit_top)
    if not inputs:
        raise NeedsTakeover("找到了键盘题题干，但没有识别到输入行；请用 inspect --nodes 检查控件。")
    if len(inputs) > 6:
        raise NeedsTakeover(f"识别到 {len(inputs)} 个输入行，数量异常，已停止。")

    blank_count = len(inputs)
    remaining = question_text.count("____")
    if remaining != blank_count:
        # 下划线控件偶尔不可见，但题干中的①②仍可可靠表示空位。
        circled = len(CIRCLED_RE.findall(" ".join(parts)))
        if circled:
            question_text = _join_question_parts([CIRCLED_RE.sub("____", p) for p in parts])
            remaining = question_text.count("____")
    if remaining != blank_count and not (0 < remaining < blank_count):
        raise NeedsTakeover(
            f"题干剩余空位数 {remaining} 与输入行数 {blank_count} 不一致。"
        )
    package = hierarchy.package or next((n.package for n in hierarchy.nodes if n.package), "")
    return KeyboardQuestion(question_text, blank_count, tuple(inputs), package, remaining)


def parse_recovery_progress(
    hierarchy: Hierarchy, known_words: set[str] | None = None
) -> tuple[list[RecoverySlot], tuple[Candidate, ...]]:
    """区分锁定正确词（不可点击）和仍可编辑的槽位（可点击）。"""
    anchors = _text_nodes(hierarchy, ANCHOR_TEXT, contains=True)
    if not anchors:
        raise NeedsTakeover("恢复阶段没有找到候选词区域。")
    anchor = anchors[-1]
    sources = [
        n for n in hierarchy.nodes
        if n.visible and n.text.strip().startswith(SOURCE_PREFIX)
    ]
    if not sources:
        raise NeedsTakeover("恢复阶段没有定位到试题来源。")
    source = sources[-1]
    candidates = extract_candidates(hierarchy)
    words = known_words or {c.word.lower() for c in candidates}

    def is_slot(node: UiNode) -> bool:
        if not node.visible or node.children or not (20 <= node.bounds.width <= 500):
            return False
        if not (20 <= node.bounds.height <= 250):
            return False
        if node.clickable:
            return True
        text = _clean_text(node.text)
        # 锁定正确词通常已从候选区消失；它们是独立高槽位，而普通文字行较矮。
        return bool(
            text
            and WORD_RE.fullmatch(text)
            and node.bounds.height >= 80
            and (text.lower() in words or node.text == node.text.strip())
        )

    # “试题来源”可能嵌在题卡内部，与候选区不同父节点，因此按几何包含关系找题干容器。
    containers = [
        node for node in hierarchy.nodes
        if node.visible
        and node.bounds.left <= source.bounds.left
        and node.bounds.top <= source.bounds.top
        and node.bounds.right >= source.bounds.right
        and node.bounds.bottom >= source.bounds.bottom
    ]
    roots: list[UiNode] = []
    for node in containers:
        subtree = hierarchy.descendants(node)
        slots = [n for n in subtree if is_slot(n)]
        english = any(_has_english(n.text) for n in subtree if not n.children)
        if slots and english:
            roots.append(node)
    if not roots:
        raise NeedsTakeover("恢复阶段没有定位到答题槽位。")
    root = min(roots, key=lambda n: n.bounds.width * n.bounds.height)
    slot_nodes = [n for n in hierarchy.descendants(root) if is_slot(n)]
    slots = [
        RecoverySlot(_clean_text(n.text) or None, not n.clickable, n.bounds)
        for n in slot_nodes
    ]
    editable = sum(not slot.locked for slot in slots)
    if editable != len(candidates):
        raise NeedsTakeover(
            f"可编辑槽位数 {editable} 与剩余候选数 {len(candidates)} 不一致。"
        )
    return slots, candidates


def parse_revealed_answers(hierarchy: Hierarchy, count: int) -> tuple[str, ...] | None:
    matches: list[tuple[int, str]] = []
    for node in hierarchy.nodes:
        if not node.visible or not node.text:
            continue
        for match in ANSWER_RE.finditer(node.text):
            matches.append((int(match.group(1)), match.group(2)))
    # 兼容“1.”和答案分属两个相邻控件的情况。
    joined = " ".join(n.text.strip() for n in hierarchy.nodes if n.visible and n.text.strip())
    for match in ANSWER_RE.finditer(joined):
        matches.append((int(match.group(1)), match.group(2)))
    if not matches:
        return None
    latest: dict[int, str] = {}
    for number, word in matches:
        latest[number] = word
    if all(number in latest for number in range(1, count + 1)):
        return tuple(latest[number] for number in range(1, count + 1))
    return None


def inspect_page(hierarchy: Hierarchy, include_nodes: bool = False) -> dict[str, Any]:
    kind = page_kind(hierarchy)
    result: dict[str, Any] = {
        "ok": True,
        "page": kind,
        "package": hierarchy.package,
        "question_number": question_number(hierarchy),
    }
    try:
        if kind == "selection":
            question = parse_cloze_hierarchy(hierarchy)
            result["question"] = question.text
            result["blank_count"] = question.blank_count
            result["candidates"] = [
                {"word": c.word, "x": c.bounds.center[0], "y": c.bounds.center[1]}
                for c in question.candidates
            ]
        elif kind == "keyboard":
            question = parse_keyboard_hierarchy(hierarchy)
            result["question"] = question.text
            result["blank_count"] = question.blank_count
            result["inputs"] = [
                {"value": field.value, "x": field.bounds.center[0], "y": field.bounds.center[1]}
                for field in question.inputs
            ]
    except AgentError as exc:
        result["parse_warning"] = str(exc)
    button_names = {
        "selection": {"上一题", "提交", "清空选择"},
        "keyboard": {"上一题", "提交", "重填", "完成"},
        "result": {"上一题", "下一题"},
        "entry": {"开始"},
        "complete": {"返回", "再练一次"},
    }.get(kind, set())
    result["buttons"] = [
        {"text": n.text.strip(), "x": n.bounds.center[0], "y": n.bounds.center[1]}
        for n in hierarchy.nodes
        if n.visible and n.text.strip() in button_names
    ]
    if include_nodes:
        result["nodes"] = [
            {
                "key": n.key,
                "parent": n.parent,
                "text": n.text,
                "class": n.class_name,
                "clickable": n.clickable,
                "bounds": [n.bounds.left, n.bounds.top, n.bounds.right, n.bounds.bottom],
            }
            for n in hierarchy.nodes if n.visible
        ]
    return result


class AutoRunner:
    def __init__(
        self,
        device: FastDevice,
        ollama: OllamaClient,
        *,
        recovery: str = "brute",
        keyboard_mode: str = "model",
        use_model: bool = True,
        allow_other_apps: bool = False,
        logger: Callable[[str], None] = print,
    ) -> None:
        self.device = device
        self.ollama = ollama
        self.recovery = recovery
        self.keyboard_mode = keyboard_mode
        self.use_model = use_model
        self.allow_other_apps = allow_other_apps
        self.log = logger
        self._warm_thread: threading.Thread | None = None
        self._warm_error: BaseException | None = None
        self.question_timings: list[dict[str, Any]] = []
        self.passage_sentences: list[str] = []
        self._active_selection_text: str | None = None
        self._pending_completed_text: str | None = None

    def _remember_selection(self, text: str | None) -> None:
        if text and text not in self.passage_sentences:
            self.passage_sentences.append(text)
        self._pending_completed_text = None
        self._active_selection_text = None

    def start_warm(self) -> None:
        if self._warm_thread or not self.use_model:
            return
        def work() -> None:
            try:
                self.ollama.warm()
            except BaseException as exc:  # 实际答题请求会再次报告连接错误
                self._warm_error = exc
        self._warm_thread = threading.Thread(target=work, name="ollama-warm", daemon=True)
        self._warm_thread.start()

    def _wait_warm(self) -> None:
        if self._warm_thread:
            self._warm_thread.join()
            self._warm_thread = None

    def read(self) -> Hierarchy:
        hierarchy = self.device.hierarchy()
        ensure_wechat(hierarchy, self.allow_other_apps)
        return hierarchy

    def wait_known(self, timeout: float = 8) -> Hierarchy:
        deadline = time.monotonic() + timeout
        latest: Hierarchy | None = None
        while time.monotonic() < deadline:
            latest = self.read()
            if page_kind(latest) != "unknown":
                return latest
            time.sleep(0.05)
        raise NeedsTakeover("等待后仍未识别答题页面；未执行点击。")

    def tap_text(self, hierarchy: Hierarchy, text: str) -> None:
        nodes = _text_nodes(hierarchy, text)
        if not nodes:
            raise NeedsTakeover(f"当前页面没有找到“{text}”，已停止。")
        clickable = [n for n in nodes if n.clickable]
        node = (clickable or nodes)[-1]
        self.device.tap(*node.bounds.center)

    def wait_after_submit(self, expected_number: int | None, timeout: float = 6) -> tuple[str, Hierarchy]:
        deadline = time.monotonic() + timeout
        same_since: float | None = None
        latest = self.read()
        while time.monotonic() < deadline:
            latest = self.read()
            kind = page_kind(latest)
            if kind in {"complete", "result"}:
                return "success", latest
            if any(n.visible and "全部答对" in n.text for n in latest.nodes):
                return "success", latest
            number = question_number(latest)
            if kind in {"selection", "keyboard"} and number is not None and number != expected_number:
                return "success", latest
            if kind in {"selection", "keyboard"} and number == expected_number:
                if same_since is None:
                    same_since = time.monotonic()
                if time.monotonic() - same_since >= 0.9:
                    return "failure", latest
            else:
                same_since = None
            time.sleep(0.04)
        raise NeedsTakeover("提交后页面长时间没有明确结果，已停止，避免重复提交。")

    def wait_next_page(self, old_number: int | None, timeout: float = 6) -> Hierarchy:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hierarchy = self.read()
            kind = page_kind(hierarchy)
            if kind == "complete":
                return hierarchy
            if kind in {"selection", "keyboard"} and question_number(hierarchy) != old_number:
                return hierarchy
            time.sleep(0.04)
        raise NeedsTakeover("点击下一题后没有进入新题，已停止。")

    def advance(self, hierarchy: Hierarchy, old_number: int | None) -> Hierarchy:
        if page_kind(hierarchy) == "result":
            self.tap_text(hierarchy, "下一题")
            return self.wait_next_page(old_number)
        if page_kind(hierarchy) == "complete":
            return hierarchy
        return self.wait_next_page(old_number)

    def _selection_solution(
        self, question: ClozeQuestion, answers: list[str] | None
    ) -> Solution:
        if answers is not None:
            try:
                return OllamaClient._map_answers({"answers": answers}, question)
            except ValueError as exc:
                raise AgentError(f"人工答案无法映射到候选词：{exc}") from exc
        self._wait_warm()
        return self.ollama.solve(question, max_attempts=1)

    def fill_selection(
        self, hierarchy: Hierarchy, answers: list[str] | None, submit: bool
    ) -> tuple[str, Hierarchy, ClozeQuestion, Solution]:
        question = parse_cloze_hierarchy(hierarchy)
        self._active_selection_text = question.text
        self._pending_completed_text = None
        solution = self._selection_solution(question, answers)
        self.log("答案顺序：" + " → ".join(question.candidates[i].word for i in solution.order))
        latest = hierarchy
        for step, index in enumerate(solution.order, 1):
            if step > 1:
                latest = self.read()  # 每次点击后重新读取实时坐标，不沿用旧位置。
            expected = question.candidates[index].word
            candidates = extract_candidates(latest)
            matches = [c for c in candidates if c.word == expected]
            if len(matches) != 1:
                raise NeedsTakeover(f"第 {step} 空无法唯一定位候选词 {expected}，已停止。")
            self.device.tap(*matches[0].bounds.center)
        latest = self.read()
        if not submit:
            return "filled", latest, question, solution
        self.tap_text(latest, "提交")
        status, latest = self.wait_after_submit(question_number(hierarchy))
        return status, latest, question, solution

    def do_selection(
        self, hierarchy: Hierarchy, answers: list[str] | None = None, submit: bool = True
    ) -> tuple[str, Hierarchy]:
        if answers is None and not self.use_model:
            if not submit:
                raise NeedsTakeover("无模型模式需要通过提交反馈求解，请同时启用提交。")
            return self.brute_current(question_number(hierarchy))
        try:
            status, latest, question, solution = self.fill_selection(hierarchy, answers, submit)
        except AgentError as exc:
            model_failed = any(marker in str(exc) for marker in (
                "模型答案无法使用", "无法连接本地 Ollama", "Ollama 返回 HTTP"
            ))
            if answers is None and self.recovery == "brute" and model_failed:
                self.log("模型未能给出合法答案，直接切换到无模型求解。")
                return self.brute_current(question_number(hierarchy))
            raise
        if not submit or status == "success":
            if status == "success":
                self._remember_selection(solution.completed)
            return status, latest
        if self.recovery != "brute":
            raise NeedsTakeover("本地模型本题未一次答对；现场已保留，可检查答案后接管。")
        if answers is not None:
            raise NeedsTakeover("人工指定答案提交后未通过；请检查页面和答案。")
        self.log("模型答案未通过，切换到无模型排列恢复；正确答案会保留。")
        return self.brute_current(question_number(hierarchy), assume_evaluated=True)

    def brute_current(
        self, expected_number: int | None, max_attempts: int = 40, assume_evaluated: bool = False
    ) -> tuple[str, Hierarchy]:
        tried: list[set[int]] = []
        bank: list[str] = []
        evaluated = assume_evaluated
        for attempt in range(1, max_attempts + 1):
            hierarchy = self.read()
            kind = page_kind(hierarchy)
            if kind in {"result", "complete"}:
                return "success", hierarchy
            if kind in {"selection", "keyboard"} and question_number(hierarchy) != expected_number:
                return "success", hierarchy
            slots, current_candidates = parse_recovery_progress(
                hierarchy, {w.lower() for w in bank} if bank else None
            )
            if not bank:
                bank = [c.word for c in current_candidates]
                for slot in slots:
                    if slot.locked and slot.value and slot.value.lower() not in {w.lower() for w in bank}:
                        bank.append(slot.value)
                tried = [set() for _ in slots]

            # 只有本程序完整提交过的组合，或明确来自模型提交失败的组合，才记为已试。
            if evaluated:
                for index, slot in enumerate(slots):
                    if slot.locked or not slot.value:
                        continue
                    matches = [i for i, word in enumerate(bank) if word.lower() == slot.value.lower()]
                    if len(matches) == 1:
                        tried[index].add(matches[0])
            evaluated = False

            open_slots = [i for i, slot in enumerate(slots) if not slot.locked]
            if not open_slots:
                status, latest = self.wait_after_submit(expected_number)
                if status == "success":
                    return status, latest
                continue

            # 从空槽开始填比逐个替换残留词可靠；锁定的正确答案由页面保留。
            if any(slots[i].value for i in open_slots):
                cleared = False
                for _ in range(3):
                    self.tap_text(hierarchy, "清空选择")
                    deadline = time.monotonic() + 0.8
                    while True:
                        hierarchy = self.read()
                        slots, current_candidates = parse_recovery_progress(
                            hierarchy, {w.lower() for w in bank}
                        )
                        open_slots = [i for i, slot in enumerate(slots) if not slot.locked]
                        if all(not slots[i].value for i in open_slots):
                            cleared = True
                            break
                        if time.monotonic() >= deadline:
                            break
                        time.sleep(0.05)
                    if cleared:
                        break
                if not cleared:
                    raise NeedsTakeover("清空选择重试后仍有残留答案，未开始新一轮填写。")

            bank_index = {word.lower(): i for i, word in enumerate(bank)}
            available = [bank_index[c.word.lower()] for c in current_candidates]
            assignment = _choose_assignment(open_slots, available, tried)
            self.log(f"恢复第 {attempt} 轮：" + "，".join(f"空{s+1}={bank[c]}" for s, c in assignment.items()))
            latest = hierarchy
            for slot in open_slots:
                slots_now, candidates_now = parse_recovery_progress(latest, {w.lower() for w in bank})
                expected = bank[assignment[slot]]
                matches = [c for c in candidates_now if c.word == expected]
                if len(matches) != 1:
                    raise NeedsTakeover(f"恢复阶段无法定位候选词 {expected}。")
                self.device.tap(*slots_now[slot].bounds.center)
                self.device.tap(*matches[0].bounds.center)
                deadline = time.monotonic() + 1.0
                while True:
                    latest = self.read()
                    check_slots, _ = parse_recovery_progress(latest, {w.lower() for w in bank})
                    value = check_slots[slot].value
                    if value and value.lower() == expected.lower():
                        break
                    if time.monotonic() >= deadline:
                        raise NeedsTakeover(
                            f"空{slot+1}未稳定填入 {expected}，当前为 {value!r}；已停止后续点击。"
                        )
                    time.sleep(0.05)

            # 先等待控件树反映最新值，避免把短暂旧空槽误判为漏点。
            deadline = time.monotonic() + 0.8
            while True:
                slots_now, candidates_now = parse_recovery_progress(latest, {w.lower() for w in bank})
                if all(slots_now[slot].value for slot in open_slots) or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
                latest = self.read()

            # 页面偶尔会在快速连点时漏掉一次；先补漏，绝不提交不完整答案。
            for slot in open_slots:
                slots_now, candidates_now = parse_recovery_progress(latest, {w.lower() for w in bank})
                if slots_now[slot].value:
                    continue
                expected = bank[assignment[slot]]
                matches = [c for c in candidates_now if c.word == expected]
                if len(matches) != 1:
                    raise NeedsTakeover(f"补漏时无法定位候选词 {expected}。")
                self.device.tap(*slots_now[slot].bounds.center)
                self.device.tap(*matches[0].bounds.center)
                deadline = time.monotonic() + 1.0
                while True:
                    latest = self.read()
                    check_slots, _ = parse_recovery_progress(latest, {w.lower() for w in bank})
                    value = check_slots[slot].value
                    if value and value.lower() == expected.lower():
                        break
                    if time.monotonic() >= deadline:
                        raise NeedsTakeover(
                            f"空{slot+1}未稳定填入 {expected}，当前为 {value!r}；已停止后续点击。"
                        )
                    time.sleep(0.05)
            deadline = time.monotonic() + 0.8
            while True:
                slots_now, _ = parse_recovery_progress(latest, {w.lower() for w in bank})
                if all(slots_now[slot].value for slot in open_slots) or time.monotonic() >= deadline:
                    break
                time.sleep(0.05)
                latest = self.read()
            if any(not slots_now[slot].value for slot in open_slots):
                raise NeedsTakeover("连续补填后仍有空槽，未提交，已保留现场。")
            if self._active_selection_text and all(slot.value for slot in slots_now):
                completed_text = self._active_selection_text
                for slot in slots_now:
                    completed_text = completed_text.replace("____", slot.value or "", 1)
                if "____" not in completed_text:
                    self._pending_completed_text = completed_text
            self.tap_text(latest, "提交")
            status, latest = self.wait_after_submit(expected_number)
            evaluated = True
            if status == "success":
                self._remember_selection(self._pending_completed_text)
                return status, latest
        raise NeedsTakeover("无模型恢复达到最大提交轮数，已停止。")

    def wait_keyboard(self, timeout: float = 2.5) -> Hierarchy:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hierarchy = self.read()
            if _text_nodes(hierarchy, "完成"):
                return hierarchy
            time.sleep(0.04)
        raise NeedsTakeover("点击输入行后虚拟键盘没有出现。")

    def wait_keyboard_closed(self, timeout: float = 2.5) -> Hierarchy:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            hierarchy = self.read()
            if not _text_nodes(hierarchy, "完成"):
                return hierarchy
            time.sleep(0.04)
        raise NeedsTakeover("点击完成后虚拟键盘没有关闭。")

    def key_points(self, hierarchy: Hierarchy, word: str) -> list[tuple[int, int]]:
        if not re.fullmatch(r"[a-z]+", word.lower()):
            raise NeedsTakeover(f"虚拟键盘只支持英文字母，无法输入 {word!r}。")
        found: dict[str, Bounds] = {}
        for node in hierarchy.nodes:
            key = node.text.strip().lower()
            if node.visible and len(key) == 1 and key.isalpha() and node.bounds.top > self.device.height * 0.65:
                found[key] = node.bounds
        points: list[tuple[int, int]] = []
        missing = [letter for letter in word.lower() if letter not in found]
        if not missing:
            return [found[letter].center for letter in word.lower()]

        # 控件树读不到键名时使用当前分辨率等比换算的 qwerty 坐标。
        sx, sy = self.device.width / 1260, self.device.height / 2800
        canonical: dict[str, tuple[int, int]] = {}
        rows = [
            (2326, list(zip("qwertyuiop", [77, 203, 324, 448, 568, 693, 814, 938, 1057, 1183]))),
            (2506, list(zip("asdfghjkl", [77, 203, 324, 448, 568, 693, 814, 938, 1057]))),
            (2682, list(zip("zxcvbnm", [199, 322, 444, 567, 689, 812, 934]))),
        ]
        for y, entries in rows:
            for letter, x in entries:
                canonical[letter] = (round(x * sx), round(y * sy))
        points = [canonical[letter] for letter in word.lower()]
        return points

    def fill_keyboard_fields(
        self, hierarchy: Hierarchy, answers: Iterable[str], *, refill: bool = False
    ) -> Hierarchy:
        answers = list(answers)
        question = parse_keyboard_hierarchy(hierarchy)
        if len(answers) != question.blank_count:
            raise AgentError(f"需要 {question.blank_count} 个答案，实际提供 {len(answers)} 个。")
        latest = hierarchy
        for index, answer in enumerate(answers):
            question = parse_keyboard_hierarchy(latest)
            field = question.inputs[index]
            self.device.tap(*field.bounds.center)
            keyboard = self.wait_keyboard()
            if (refill or field.value) and _text_nodes(keyboard, "重填"):
                self.tap_text(keyboard, "重填")
                keyboard = self.read()
            points = self.key_points(keyboard, answer)
            self.device.batch_tap(points)
            self.tap_text(keyboard, "完成")
            latest = self.wait_keyboard_closed()
        return latest

    def reveal_keyboard_answers(self, hierarchy: Hierarchy, count: int) -> tuple[str, ...]:
        answers = parse_revealed_answers(hierarchy, count)
        if answers:
            return answers
        if not _text_nodes(hierarchy, "点击查看答案", contains=True):
            # 部分题目第一次错误只提示订正，第二次错误提交后才开放答案。
            self.tap_text(hierarchy, "提交")
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                hierarchy = self.read()
                answers = parse_revealed_answers(hierarchy, count)
                if answers:
                    return answers
                if _text_nodes(hierarchy, "点击查看答案", contains=True):
                    break
                time.sleep(0.05)
            if not _text_nodes(hierarchy, "点击查看答案", contains=True):
                raise NeedsTakeover("两次提交未通过后仍没有“点击查看答案”。")
        for _ in range(3):
            nodes = _text_nodes(hierarchy, "点击查看答案", contains=True)
            if not nodes:
                break
            node = nodes[-1]
            self.device.batch_tap([node.bounds.center])
            deadline = time.monotonic() + 1.2
            while time.monotonic() < deadline:
                hierarchy = self.read()
                answers = parse_revealed_answers(hierarchy, count)
                if answers:
                    return answers
                time.sleep(0.08)
        raise NeedsTakeover("点击查看答案后没有解析到标准答案。")

    def do_keyboard(
        self,
        hierarchy: Hierarchy,
        answers: list[str] | None = None,
        submit: bool = True,
    ) -> tuple[str, Hierarchy]:
        question = parse_keyboard_hierarchy(hierarchy)
        expected_number = question_number(hierarchy)
        using_standard = False
        if answers is None:
            standard = parse_revealed_answers(hierarchy, question.blank_count)
            if standard or question.remaining_blanks < question.blank_count:
                standard = standard or self.reveal_keyboard_answers(hierarchy, question.blank_count)
                answers = list(standard)
                using_standard = True
                self.log("使用页面标准答案：" + " / ".join(answers))
            elif self.keyboard_mode == "model" and self.use_model:
                self._wait_warm()
                try:
                    answers = list(self.ollama.solve_keyboard(
                        question.text, question.blank_count,
                        context="\n".join(self.passage_sentences[-8:]),
                    ))
                except AgentError as exc:
                    self.log(f"键盘题模型不可用，改用页面答案恢复：{exc}")
                    answers = ["q"] * question.blank_count
            else:
                answers = ["q"] * question.blank_count
        self.log("键盘答案：" + " / ".join(answers))
        latest = self.fill_keyboard_fields(hierarchy, answers, refill=False)
        if not submit:
            return "filled", latest
        latest = self.read()
        self.tap_text(latest, "提交")
        status, latest = self.wait_after_submit(expected_number)
        if status == "success":
            return status, latest
        if using_standard:
            raise NeedsTakeover("页面标准答案提交后仍未通过，已停止。")
        standard = self.reveal_keyboard_answers(latest, question.blank_count)
        self.log("标准答案：" + " / ".join(standard))
        latest = self.fill_keyboard_fields(latest, standard, refill=True)
        latest = self.read()
        self.tap_text(latest, "提交")
        status, latest = self.wait_after_submit(expected_number)
        if status != "success":
            raise NeedsTakeover("按页面标准答案回填后仍未通过，已停止。")
        return status, latest

    def _wait_selection_loaded(self, hierarchy: Hierarchy, seconds: float = 12.0) -> Hierarchy:
        """AI 命题页会先画出空格、稍后才填上句子，题干为空时短暂等待重读。"""
        deadline = time.monotonic() + seconds
        while True:
            try:
                parse_cloze_hierarchy(hierarchy)
                return hierarchy
            except AgentError as exc:
                if "题干解析结果为空" not in str(exc) or time.monotonic() >= deadline:
                    return hierarchy
            time.sleep(0.6)
            hierarchy = self.read()

    def run_set(
        self,
        *,
        auto_start: bool = False,
        max_questions: int = 10,
        answers_by_number: dict[int, list[str]] | None = None,
    ) -> dict[str, Any]:
        started = time.perf_counter()
        self.question_timings = []
        self._active_selection_text = None
        self._pending_completed_text = None
        answers_by_number = {
            int(number): list(values) for number, values in (answers_by_number or {}).items()
        }
        hierarchy = self.wait_known()
        if page_kind(hierarchy) == "entry":
            if not auto_start:
                raise NeedsTakeover("当前是开始页；请使用 --start 允许程序点击开始。")
            self.tap_text(hierarchy, "开始")
            hierarchy = self.wait_next_page(None)
        if question_number(hierarchy) == 1:
            self.passage_sentences.clear()
        completed = 0
        while completed < max_questions:
            kind = page_kind(hierarchy)
            if kind == "complete":
                break
            number = question_number(hierarchy)
            question_started = time.perf_counter()
            answers = answers_by_number.get(number) if number is not None else None
            self.log(f"\n=== 第 {number or completed + 1} 题（{kind}）===")
            if kind == "selection":
                hierarchy = self._wait_selection_loaded(hierarchy)
                # 空页面没有可识别槽位时属于正常新题，不能当作恢复失败终止。
                try:
                    slots, _ = parse_recovery_progress(hierarchy)
                except AgentError:
                    slots = []
                if any(slot.value for slot in slots):
                    self.log("检测到当前题已有答案，先按页面反馈恢复，不重复提交残缺题干。")
                    status, hierarchy = self.brute_current(number)
                else:
                    try:
                        parse_cloze_hierarchy(hierarchy)
                    except AgentError as exc:
                        # 听力题只画空格不渲染句子，无法拼题干时按页面反馈逐轮试填。
                        if "题干解析结果为空" not in str(exc) or not slots:
                            raise
                        self.log("题干未渲染出句子（听力题），改用反馈式试填。")
                        status, hierarchy = self.brute_current(number, max_attempts=60)
                    else:
                        status, hierarchy = self.do_selection(hierarchy, answers, submit=True)
            elif kind == "keyboard":
                status, hierarchy = self.do_keyboard(hierarchy, answers, submit=True)
            elif kind == "result":
                hierarchy = self.advance(hierarchy, number)
                continue
            else:
                raise NeedsTakeover(f"无法识别当前页面（{kind}），已停止。")
            if status != "success":
                raise NeedsTakeover("本题没有得到通过状态，已停止。")
            completed += 1
            elapsed = time.perf_counter() - question_started
            self.question_timings.append({"number": number, "kind": kind, "seconds": round(elapsed, 3)})
            self.log(f"第 {number or completed} 题通过，用时 {elapsed:.2f} 秒。")
            hierarchy = self.advance(hierarchy, number)
        total = time.perf_counter() - started
        result = {
            "ok": True,
            "completed_questions": completed,
            "set_complete": page_kind(hierarchy) == "complete",
            "seconds": round(total, 3),
            "questions": self.question_timings,
            "device_dumps": self.device.dumps,
            "device_taps": self.device.taps,
        }
        self.log(f"\n整套结束：完成 {completed} 题，总耗时 {total:.2f} 秒。")
        return result

    def run_set_with_retries(
        self,
        *,
        auto_start: bool = False,
        max_questions: int = 10,
        answers_by_number: dict[int, list[str]] | None = None,
        max_retries: int = 3,
    ) -> dict[str, Any]:
        """指定残留错误最多自动重跑三次，复用设备并保留已通过题目的统计。"""
        if max_retries < 0:
            raise ValueError("max_retries 不能小于 0")
        started = time.perf_counter()
        questions: list[dict[str, Any]] = []
        retries = 0
        while True:
            remaining = max_questions - len(questions)
            try:
                result = self.run_set(
                    auto_start=auto_start,
                    max_questions=remaining,
                    answers_by_number=answers_by_number,
                )
            except AgentError as exc:
                questions.extend(self.question_timings)
                if not any(marker in str(exc) for marker in RETRYABLE_ERRORS):
                    raise
                if retries >= max_retries:
                    self.log(f"自动重跑 {max_retries} 次后仍未恢复，停止后续点击。")
                    raise
                retries += 1
                self.log(
                    f"检测到页面状态异常，自动重跑当前整套流程"
                    f"（第 {retries}/{max_retries} 次重试），从手机当前题继续。"
                )
                continue
            questions.extend(result["questions"])
            result["completed_questions"] = len(questions)
            result["questions"] = questions
            result["seconds"] = round(time.perf_counter() - started, 3)
            result["retries"] = retries
            if retries:
                self.log(
                    f"自动重跑完成：本次共通过 {len(questions)} 题，"
                    f"重试 {retries} 次，总耗时 {result['seconds']:.2f} 秒。"
                )
            return result


def capture_debug(device: FastDevice, reason: str) -> dict[str, str]:
    directory = Path(__file__).resolve().parent / "debug"
    directory.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    xml_path = directory / f"takeover_{stamp}.xml"
    png_path = directory / f"takeover_{stamp}.png"
    try:
        xml_path.write_text(device.dump_hierarchy(), encoding="utf-8")
        device.screenshot(png_path)
    except Exception:
        pass
    (directory / f"takeover_{stamp}.txt").write_text(reason, encoding="utf-8")
    return {"xml": str(xml_path), "screenshot": str(png_path)}


def load_answers_file(path: str | None) -> dict[int, list[str]]:
    if not path:
        return {}
    data = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    result: dict[int, list[str]] = {}
    if isinstance(data, dict):
        for key, value in data.items():
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise AgentError("答案文件的每个题号都必须对应字符串数组。")
            result[int(key)] = value
    elif isinstance(data, list):
        for index, value in enumerate(data, 1):
            if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
                raise AgentError("答案文件列表中的每一项都必须是字符串数组。")
            result[index] = value
    else:
        raise AgentError("答案文件必须是题号到答案数组的对象，或按题号排列的数组。")
    return result


def make_device(args: argparse.Namespace) -> FastDevice:
    return FastDevice(find_adb(args.adb), args.device)


def make_ollama(args: argparse.Namespace) -> OllamaClient:
    return OllamaClient(args.ollama_url, args.model, args.timeout)


def command_inspect(args: argparse.Namespace) -> int:
    device = make_device(args)
    try:
        hierarchy = device.hierarchy()
        ensure_wechat(hierarchy, args.allow_other_apps)
        result = inspect_page(hierarchy, args.nodes)
        if args.solve and result["page"] == "selection":
            question = parse_cloze_hierarchy(hierarchy)
            solution = make_ollama(args).solve(question)
            result["answers"] = [question.candidates[i].word for i in solution.order]
            result["completed"] = solution.completed
        elif args.solve and result["page"] == "keyboard":
            question = parse_keyboard_hierarchy(hierarchy)
            result["answers"] = list(make_ollama(args).solve_keyboard(question.text, question.blank_count))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    finally:
        device.close()


def command_fill(args: argparse.Namespace) -> int:
    device = make_device(args)
    try:
        runner = AutoRunner(
            device, make_ollama(args), recovery=args.recovery,
            use_model=not args.no_model, allow_other_apps=args.allow_other_apps,
        )
        hierarchy = runner.read()
        kind = page_kind(hierarchy)
        if kind == "selection":
            status, latest = runner.do_selection(hierarchy, args.answers, args.submit)
        elif kind == "keyboard":
            status, latest = runner.do_keyboard(hierarchy, args.answers, args.submit)
        else:
            raise NeedsTakeover(f"当前页面为 {kind}，不是可填写页面。")
        print(json.dumps({"ok": True, "status": status, "page": inspect_page(latest)}, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        paths = capture_debug(device, str(exc))
        print(f"需要接管：{exc}\n现场：{paths['screenshot']}", file=sys.stderr)
        raise
    finally:
        device.close()


def command_set(args: argparse.Namespace) -> int:
    device = make_device(args)
    try:
        runner = AutoRunner(
            device, make_ollama(args), recovery=args.recovery,
            keyboard_mode=args.keyboard_mode, use_model=not args.no_model,
            allow_other_apps=args.allow_other_apps,
        )
        if not args.no_warm:
            runner.start_warm()
        result = runner.run_set_with_retries(
            auto_start=args.start,
            max_questions=args.max_questions,
            answers_by_number=load_answers_file(args.answers_file),
            max_retries=args.retries,
        )
        print("\n" + json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        paths = capture_debug(device, str(exc))
        print(f"\n需要接管：{exc}\n现场截图：{paths['screenshot']}\n现场控件：{paths['xml']}", file=sys.stderr)
        raise
    finally:
        device.close()


def command_click_text(args: argparse.Namespace) -> int:
    device = make_device(args)
    try:
        runner = AutoRunner(device, make_ollama(args), allow_other_apps=args.allow_other_apps)
        hierarchy = runner.read()
        runner.tap_text(hierarchy, args.text)
        print(json.dumps({"ok": True, "clicked": args.text}, ensure_ascii=False))
        return 0
    finally:
        device.close()


def command_tap(args: argparse.Namespace) -> int:
    device = make_device(args)
    try:
        hierarchy = device.hierarchy()
        ensure_wechat(hierarchy, args.allow_other_apps)
        device.tap(args.x, args.y)
        print(json.dumps({"ok": True, "x": args.x, "y": args.y}, ensure_ascii=False))
        return 0
    finally:
        device.close()


def command_screenshot(args: argparse.Namespace) -> int:
    device = make_device(args)
    try:
        output = Path(args.output).expanduser().resolve()
        device.screenshot(output)
        print(json.dumps({"ok": True, "path": str(output)}, ensure_ascii=False))
        return 0
    finally:
        device.close()


def command_serve(args: argparse.Namespace) -> int:
    """一条输入一个 JSON 请求，一条输出一个 JSON 响应；日志只写 stderr。"""
    device = make_device(args)
    runner = AutoRunner(
        device, make_ollama(args), recovery=args.recovery,
        keyboard_mode=args.keyboard_mode, use_model=not args.no_model,
        allow_other_apps=args.allow_other_apps,
        logger=lambda message: print(message, file=sys.stderr, flush=True),
    )
    print(json.dumps({"ok": True, "ready": True}, ensure_ascii=False), flush=True)
    try:
        for line in sys.stdin:
            request_id = None
            try:
                request = json.loads(line)
                request_id = request.get("id")
                action = request["action"]
                if action == "inspect":
                    result = inspect_page(runner.read(), bool(request.get("nodes")))
                elif action == "fill":
                    hierarchy = runner.read()
                    answers = request.get("answers")
                    kind = page_kind(hierarchy)
                    if kind == "selection":
                        status, latest = runner.do_selection(hierarchy, answers, bool(request.get("submit")))
                    elif kind == "keyboard":
                        status, latest = runner.do_keyboard(hierarchy, answers, bool(request.get("submit")))
                    else:
                        raise NeedsTakeover(f"当前页面 {kind} 不可填写。")
                    result = {"status": status, "page": inspect_page(latest)}
                elif action == "click_text":
                    runner.tap_text(runner.read(), str(request["text"]))
                    result = {"clicked": request["text"]}
                elif action == "tap":
                    hierarchy = runner.read()
                    ensure_wechat(hierarchy, args.allow_other_apps)
                    device.tap(int(request["x"]), int(request["y"]))
                    result = {"clicked": [request["x"], request["y"]]}
                elif action == "screenshot":
                    output = Path(request.get("output", "debug/control.png")).expanduser().resolve()
                    device.screenshot(output)
                    result = {"path": str(output)}
                elif action == "auto_set":
                    if request.get("warm", True):
                        runner.start_warm()
                    result = runner.run_set_with_retries(
                        auto_start=bool(request.get("start")),
                        max_questions=int(request.get("max_questions", 10)),
                        answers_by_number=request.get("answers_by_number") or {},
                        max_retries=int(request.get("retries", 3)),
                    )
                elif action == "stop":
                    print(json.dumps({"id": request_id, "ok": True, "stopped": True}), flush=True)
                    break
                else:
                    raise AgentError(f"未知 action：{action}")
                print(json.dumps({"id": request_id, "ok": True, "result": result}, ensure_ascii=False), flush=True)
            except Exception as exc:
                paths = capture_debug(device, str(exc))
                print(json.dumps({
                    "id": request_id, "ok": False, "error": str(exc), "debug": paths,
                }, ensure_ascii=False), flush=True)
        return 0
    finally:
        device.close()


def add_common(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--device", help="ADB 设备序列号；只有一台设备时无需填写")
    parser.add_argument("--adb", help="adb.exe 路径；默认自动寻找项目内或系统 ADB")
    parser.add_argument("--model", default="qwen3.5:9b", help="Ollama 模型，默认 qwen3.5:9b")
    parser.add_argument("--ollama-url", default="http://127.0.0.1:11434", help="本地 Ollama 地址")
    parser.add_argument("--timeout", type=int, default=180, help="模型请求超时秒数")
    parser.add_argument("--allow-other-apps", action="store_true", help="允许非微信页面（不建议）")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="常驻 uiautomator2 + Ollama 整套填空助手")
    sub = parser.add_subparsers(dest="command", required=True)

    inspect_cmd = sub.add_parser("inspect", help="只读取当前页面，不点击")
    add_common(inspect_cmd)
    inspect_cmd.add_argument("--nodes", action="store_true", help="包含所有可见控件")
    inspect_cmd.add_argument("--solve", action="store_true", help="同时调用模型给出答案，不点击")
    inspect_cmd.set_defaults(func=command_inspect)

    fill = sub.add_parser("fill", help="填写当前题；默认由模型生成答案")
    add_common(fill)
    fill.add_argument("--answers", nargs="*", help="按空格顺序给出答案；提供后不调用模型")
    fill.add_argument("--submit", action="store_true", help="填写后提交")
    fill.add_argument("--recovery", choices=["brute", "stop"], default="brute", help="选词题答错后的恢复方式")
    fill.add_argument("--no-model", action="store_true", help="完全不调用 Ollama，依靠提交反馈求解")
    fill.set_defaults(func=command_fill)

    set_cmd = sub.add_parser("set", help="连续完成一整套题")
    add_common(set_cmd)
    set_cmd.add_argument("--start", action="store_true", help="当前为开始页时允许点击开始")
    set_cmd.add_argument("--max-questions", type=int, default=10)
    set_cmd.add_argument("--retries", type=int, default=3, help="候选残留错误自动重跑次数，默认3次")
    set_cmd.add_argument("--recovery", choices=["brute", "stop"], default="brute")
    set_cmd.add_argument("--keyboard-mode", choices=["model", "reveal"], default="model")
    set_cmd.add_argument("--answers-file", help="可选：人工/其他 AI 预写的 JSON 答案")
    set_cmd.add_argument("--no-warm", action="store_true", help="不在连接手机时并行预热模型")
    set_cmd.add_argument("--no-model", action="store_true", help="完全不调用 Ollama，依靠提交反馈求解")
    set_cmd.set_defaults(func=command_set)

    click_cmd = sub.add_parser("click-text", help="按当前控件文字点击一次")
    add_common(click_cmd)
    click_cmd.add_argument("text")
    click_cmd.set_defaults(func=command_click_text)

    tap = sub.add_parser("tap", help="点击当前微信页面中的指定像素坐标")
    add_common(tap)
    tap.add_argument("x", type=int)
    tap.add_argument("y", type=int)
    tap.set_defaults(func=command_tap)

    shot = sub.add_parser("screenshot", help="保存当前手机截图")
    add_common(shot)
    shot.add_argument("output")
    shot.set_defaults(func=command_screenshot)

    serve = sub.add_parser("serve", help="stdin/stdout JSON Lines，供其他 AI 常驻控制")
    add_common(serve)
    serve.add_argument("--recovery", choices=["brute", "stop"], default="brute")
    serve.add_argument("--keyboard-mode", choices=["model", "reveal"], default="model")
    serve.add_argument("--no-model", action="store_true", help="完全不调用 Ollama，依靠提交反馈求解")
    serve.set_defaults(func=command_serve)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except AgentError as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("用户已中止，后续点击未执行。", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"未预期错误：{exc}", file=sys.stderr)
        if os.environ.get("CLOZE_DEBUG"):
            traceback.print_exc()
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
