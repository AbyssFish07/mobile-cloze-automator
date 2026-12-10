#!/usr/bin/env python3
"""用本地 Ollama 和 Android 控件树完成微信选词填空。

默认仅识别；只有显式传入 --tap 才会点击候选词，--submit 可自动提交。
仅使用 Python 标准库，电脑端需要 ADB，手机需要开启 USB 调试。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

APP_NAME = "手机选词填空助手"
DEFAULT_MODEL = "qwen3.5:9b"
DEFAULT_OLLAMA_URL = "http://127.0.0.1:11434"
ANCHOR_TEXT = "点击单词填入选中的空格"
SOURCE_PREFIX = "试题来源"
WORD_RE = re.compile(r"[A-Za-z]+(?:[-'][A-Za-z]+)*")
BOUNDS_RE = re.compile(r"\[(\d+),(\d+)]\[(\d+),(\d+)]")


class AgentError(RuntimeError):
    """可直接展示给用户的运行错误。"""


@dataclass(frozen=True)
class Bounds:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def center(self) -> tuple[int, int]:
        return (self.left + self.right) // 2, (self.top + self.bottom) // 2

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top


@dataclass
class UiNode:
    key: int
    parent: int | None
    order: int
    text: str
    class_name: str
    clickable: bool
    visible: bool
    bounds: Bounds
    resource_id: str = ""
    package: str = ""
    children: list[int] = field(default_factory=list)


@dataclass(frozen=True)
class Candidate:
    index: int
    word: str
    bounds: Bounds


@dataclass(frozen=True)
class ClozeQuestion:
    text: str
    candidates: tuple[Candidate, ...]
    blank_count: int
    package: str


class Hierarchy:
    def __init__(self, nodes: list[UiNode], package: str = "") -> None:
        self.nodes = nodes
        self.by_key = {node.key: node for node in nodes}
        self.package = package

    def descendants(self, root: UiNode) -> list[UiNode]:
        result: list[UiNode] = []

        def visit(node: UiNode) -> None:
            result.append(node)
            for child_key in node.children:
                visit(self.by_key[child_key])

        visit(root)
        return result


def _bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).lower() == "true"


def _clean_text(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip()


def _looks_like_blank(node: UiNode) -> bool:
    return (
        node.visible
        and node.clickable
        and not node.children
        and not node.text.strip()
        and 20 <= node.bounds.width <= 500
        and 20 <= node.bounds.height <= 250
    )


def _has_english(text: str) -> bool:
    return bool(re.search(r"[A-Za-z]", text))


def _join_question_parts(parts: Iterable[str]) -> str:
    text = " ".join(_clean_text(part) for part in parts if _clean_text(part))
    text = re.sub(r"\s+([.,!?;:])", r"\1", text)
    return text.strip()


def extract_candidates(hierarchy: Hierarchy) -> tuple[Candidate, ...]:
    """提取当前候选词及其实时坐标；已填写部分空格后也可单独调用。"""
    anchors = [n for n in hierarchy.nodes if n.visible and ANCHOR_TEXT in n.text]
    if not anchors:
        raise AgentError("当前控件树中没有找到候选词提示，页面可能已切换。")
    anchor = anchors[-1]
    candidate_nodes: list[UiNode] = []
    for node in hierarchy.nodes:
        word = _clean_text(node.text)
        if (
            node.visible
            and node.parent == anchor.parent
            and node.order > anchor.order
            and node.bounds.top >= anchor.bounds.top
            and not node.children
            and node.bounds.width >= 50
            and node.bounds.height >= 30
            and WORD_RE.fullmatch(word)
        ):
            candidate_nodes.append(node)
    candidate_nodes.sort(key=lambda n: n.order)
    return tuple(
        Candidate(index=index, word=_clean_text(node.text), bounds=node.bounds)
        for index, node in enumerate(candidate_nodes)
    )


def parse_brute_progress(hierarchy: Hierarchy, known_words: set[str] | None = None
                         ) -> tuple[list[str | None], tuple[Candidate, ...], list[Bounds]]:
    """读取全部槽位；答对词即使从候选区消失，也保留在题干原位置。"""
    nodes = hierarchy.nodes
    anchors = [n for n in nodes if n.visible and ANCHOR_TEXT in n.text]
    if not anchors:
        raise AgentError("没有找到候选词区域，请停在选词填空页面。")
    anchor = anchors[-1]
    sources = [n for n in nodes if n.visible and n.parent == anchor.parent
               and n.text.strip().startswith(SOURCE_PREFIX)]
    if not sources:
        raise AgentError("没有定位到试题来源，无法读取答题进度。")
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
        # 已提交并保留的正确答案会变成不可点击 TextView。
        return bool(_clean_text(node.text)) and _clean_text(node.text).lower() in words

    roots: list[UiNode] = []
    for node in nodes:
        if node.parent != source.parent or node.order >= source.order:
            continue
        if node.bounds.top >= source.bounds.top:
            continue
        subtree = hierarchy.descendants(node)
        slot_nodes = [n for n in subtree if is_slot(n)]
        english = any(_has_english(n.text) for n in subtree if not n.children)
        if slot_nodes and english:
            roots.append(node)
    if not roots:
        raise AgentError("没有定位到答题槽位。")

    slot_nodes = [node for node in hierarchy.descendants(roots[-1]) if is_slot(node)]
    slots = [_clean_text(node.text) or None for node in slot_nodes]
    empty_count = sum(word is None for word in slots)
    if empty_count != len(candidates):
        raise AgentError(
            f"空槽数 {empty_count} 与剩余候选数 {len(candidates)} 不一致；请先清空未提交残留。"
        )
    return slots, candidates, [node.bounds for node in slot_nodes]


def parse_cloze_hierarchy(hierarchy: Hierarchy) -> ClozeQuestion:
    nodes = hierarchy.nodes
    anchors = [n for n in nodes if n.visible and ANCHOR_TEXT in n.text]
    if not anchors:
        raise AgentError("当前控件树中没有找到‘点击单词填入选中的空格’，请先把手机停在选词填空页面。")
    anchor = anchors[-1]

    sources = [
        n for n in nodes
        if n.visible and n.text.strip().startswith(SOURCE_PREFIX)
    ]
    if not sources:
        raise AgentError("找到了候选词区域，但没有定位到‘试题来源’，无法可靠拼接题干。")
    source = sources[-1]

    # “试题来源”可能嵌在题卡内部，与候选区不同父节点，因此按几何包含关系找题干容器。
    containers = [
        node for node in nodes
        if node.visible
        and node.bounds.left <= source.bounds.left
        and node.bounds.top <= source.bounds.top
        and node.bounds.right >= source.bounds.right
        and node.bounds.bottom >= source.bounds.bottom
    ]
    roots: list[UiNode] = []
    for node in containers:
        subtree = hierarchy.descendants(node)
        blanks = sum(_looks_like_blank(n) for n in subtree)
        english = any(_has_english(n.text) for n in subtree if not n.children)
        if blanks and english:
            roots.append(node)
    if not roots:
        raise AgentError("没有定位到带空格的题干容器；请保存实时 XML 以便调整解析规则。")
    question_root = min(roots, key=lambda n: n.bounds.width * n.bounds.height)

    parts: list[str] = []
    blank_count = 0
    skip_keys: set[int] = {
        node.key for node in hierarchy.descendants(source)
    } | {source.key}
    for node in hierarchy.descendants(question_root):
        if node.key == question_root.key or not node.visible:
            continue
        if node.key in skip_keys:
            continue
        # 候选区（含“点击单词…”提示与候选词）在题干下方，按位置截断，避免混入题干。
        if node.bounds.top >= anchor.bounds.top:
            continue
        if _looks_like_blank(node):
            parts.append("____")
            blank_count += 1
        elif not node.children and node.text.strip():
            parts.append(node.text)

    question_text = _join_question_parts(parts)
    if blank_count == 0 or not _has_english(question_text):
        raise AgentError("题干解析结果为空，已停止，避免误操作。")

    candidates = extract_candidates(hierarchy)
    if not candidates:
        raise AgentError("没有读取到候选单词。")
    if len(candidates) != blank_count:
        raise AgentError(
            f"安全检查未通过：识别到 {blank_count} 个空格，却有 {len(candidates)} 个候选词。"
            "这可能不是支持的题型，程序未执行点击。"
        )

    package = hierarchy.package or next((n.package for n in nodes if n.package), "")
    return ClozeQuestion(question_text, candidates, blank_count, package)


def hierarchy_from_gkd(data: dict[str, Any]) -> Hierarchy:
    raw_nodes = data.get("nodes")
    if not isinstance(raw_nodes, list):
        raise AgentError("GKD JSON 中没有 nodes 列表。")

    nodes: list[UiNode] = []
    for order, raw in enumerate(raw_nodes):
        attr = raw.get("attr", {})
        try:
            bounds = Bounds(
                int(attr["left"]), int(attr["top"]), int(attr["right"]), int(attr["bottom"])
            )
        except (KeyError, TypeError, ValueError) as exc:
            raise AgentError(f"GKD 第 {order} 个节点缺少有效坐标。") from exc
        nodes.append(
            UiNode(
                key=int(raw.get("id", order)),
                parent=raw.get("pid"),
                order=order,
                text=str(attr.get("text") or ""),
                class_name=str(attr.get("name") or ""),
                clickable=_bool(attr.get("clickable")),
                visible=_bool(attr.get("visibleToUser"), True),
                bounds=bounds,
                resource_id=str(attr.get("id") or ""),
            )
        )

    by_key = {node.key: node for node in nodes}
    for node in nodes:
        if node.parent in by_key:
            by_key[node.parent].children.append(node.key)
    for node in nodes:
        node.children.sort(key=lambda key: by_key[key].order)
    return Hierarchy(nodes, str(data.get("appId") or ""))


def load_gkd_snapshot(path: Path) -> Hierarchy:
    if not path.exists():
        raise AgentError(f"快照不存在：{path}")
    try:
        if path.suffix.lower() == ".zip":
            with zipfile.ZipFile(path) as archive:
                names = [name for name in archive.namelist() if name.lower().endswith(".json")]
                if not names:
                    raise AgentError("ZIP 中没有 GKD JSON 文件。")
                with archive.open(names[0]) as file:
                    data = json.load(file)
        else:
            with path.open("r", encoding="utf-8-sig") as file:
                data = json.load(file)
    except (OSError, zipfile.BadZipFile, json.JSONDecodeError) as exc:
        raise AgentError(f"读取 GKD 快照失败：{exc}") from exc
    return hierarchy_from_gkd(data)


def hierarchy_from_xml(xml_text: str) -> Hierarchy:
    try:
        xml_root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise AgentError(f"UIAutomator XML 解析失败：{exc}") from exc

    nodes: list[UiNode] = []
    packages: list[str] = []

    def visit(element: ET.Element, parent: int | None) -> None:
        if element.tag != "node":
            for child in element:
                visit(child, parent)
            return
        attr = element.attrib
        match = BOUNDS_RE.fullmatch(attr.get("bounds", ""))
        if not match:
            return
        left, top, right, bottom = (int(value) for value in match.groups())
        key = len(nodes)
        node = UiNode(
            key=key,
            parent=parent,
            order=key,
            text=attr.get("text", ""),
            class_name=attr.get("class", ""),
            clickable=_bool(attr.get("clickable")),
            visible=_bool(attr.get("visible-to-user"), True),
            bounds=Bounds(left, top, right, bottom),
            resource_id=attr.get("resource-id", ""),
            package=attr.get("package", ""),
        )
        nodes.append(node)
        if parent is not None:
            nodes[parent].children.append(key)
        if node.package:
            packages.append(node.package)
        for child in element:
            visit(child, key)

    visit(xml_root, None)
    if not nodes:
        raise AgentError("实时 XML 中没有可用控件节点。")
    package = next((p for p in packages if p == "com.tencent.mm"), packages[0] if packages else "")
    return Hierarchy(nodes, package)


@dataclass(frozen=True)
class Solution:
    order: tuple[int, ...]
    completed: str


class OllamaClient:
    def __init__(self, base_url: str, model: str, timeout: int = 180) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout

    @staticmethod
    def _numbered_text(question: ClozeQuestion) -> str:
        """把每个 ____ 替换为 [1]、[2]……，让模型逐个空格作答。"""
        text = question.text
        for number in range(1, question.blank_count + 1):
            text = text.replace("____", f"[{number}]", 1)
        return text

    @staticmethod
    def _build_prompt(question: ClozeQuestion) -> str:
        candidate_lines = ", ".join(c.word for c in question.candidates)
        numbered = OllamaClient._numbered_text(question)
        return f"""Give the word for EACH numbered blank of this English sentence.
Rules:
- Return exactly {question.blank_count} words, in blank order [1] to [{question.blank_count}].
- Each answer must be copied from the candidate list; use every candidate exactly once.
- Consecutive numbers like [3] [4] [5] are separate words: never merge or skip them.
- Read the whole sentence first so the result is natural, grammatical English.
Return JSON only: {{"answers":["word1","word2","..."]}}.

Sentence with numbered blanks:
{numbered}

Candidates ({question.blank_count} words):
{candidate_lines}
"""

    @staticmethod
    def _normalize_word(value: str) -> str:
        return re.sub(r"[^a-z]+", "", value.lower())

    @classmethod
    def _map_answers(cls, value: Any, question: ClozeQuestion) -> Solution:
        """逐空答案 → 候选编号顺序；本地映射，无需模型输出编号。"""
        if not isinstance(value, dict) or not isinstance(value.get("answers"), list):
            raise ValueError("缺少 answers 数组")
        answers = value["answers"]
        size = len(question.candidates)
        if len(answers) != size:
            raise ValueError(f"需要 {size} 个答案，实际得到 {len(answers)} 个")
        if any(not isinstance(item, str) for item in answers):
            raise ValueError("答案必须全部是字符串")

        remaining = list(range(size))
        order: list[int] = []
        for position, answer in enumerate(answers, 1):
            normalized = cls._normalize_word(answer)
            matches = [i for i in remaining
                       if cls._normalize_word(question.candidates[i].word) == normalized]
            if len(matches) != 1:
                raise ValueError(f"第 {position} 个答案 {answer!r} 不在剩余候选词中")
            order.append(matches[0])
            remaining.remove(matches[0])

        filled = question.text
        for index in order:
            filled = filled.replace("____", question.candidates[index].word, 1)
        return Solution(tuple(order), filled)

    def solve(self, question: ClozeQuestion, max_attempts: int = 1) -> Solution:
        prompt = self._build_prompt(question)
        last_error = "未知错误"
        size = len(question.candidates)
        for attempt in range(1, max_attempts + 1):
            if attempt > 1:
                prompt += (
                    f"\nPrevious response invalid: {last_error}. "
                    f"Return exactly {size} separate words, one per blank."
                )
            body = {
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "stream": False,
                "think": False,
                "format": {
                    "type": "object",
                    "properties": {
                        "answers": {
                            "type": "array",
                            "items": {"type": "string", "enum": [c.word for c in question.candidates]},
                            "minItems": size,
                            "maxItems": size,
                        }
                    },
                    "required": ["answers"],
                    "additionalProperties": False,
                },
                "options": {"temperature": 0, "num_predict": 128},
                "keep_alive": "30m",
            }
            request = urllib.request.Request(
                f"{self.base_url}/api/chat",
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    payload = json.load(response)
                content = payload["message"]["content"]
                parsed = json.loads(content)
                return self._map_answers(parsed, question)
            except urllib.error.HTTPError as exc:
                detail = exc.read().decode("utf-8", errors="replace")
                raise AgentError(f"Ollama 返回 HTTP {exc.code}：{detail[:500]}") from exc
            except urllib.error.URLError as exc:
                raise AgentError(
                    f"无法连接本地 Ollama。请先启动 Ollama，并确认 {self.model} 模型存在。"
                ) from exc
            except (KeyError, json.JSONDecodeError, ValueError) as exc:
                last_error = str(exc)
        raise AgentError(f"模型答案无法使用：{last_error}。未执行点击。")

    def solve_keyboard(self, question_text: str, blank_count: int, context: str = "") -> tuple[str, ...]:
        """没有候选词时，按编号生成指定数量的英文单词。"""
        numbered = question_text
        for number in range(1, blank_count + 1):
            numbered = numbered.replace("____", f"[{number}]", 1)
        context_block = ""
        if context.strip():
            context_block = (
                "These earlier sentences from the SAME exercise were submitted and accepted as correct.\n"
                "Use their vocabulary and facts when they help answer the new blanks.\n"
                f"{context.strip()}\n"
            )
        prompt = f"""Complete this English sentence with one natural word for EACH numbered blank.
Rules:
- Return exactly {blank_count} words in blank order [1] to [{blank_count}].
- Use grammatically correct, common English words from the sentence context.
- Do not explain and do not add any other text.
Return JSON only: {{"answers":["word1","word2"]}}.

{context_block}
Sentence:
{numbered}
"""
        body = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "stream": False,
            "think": False,
            "format": {
                "type": "object",
                "properties": {
                    "answers": {
                        "type": "array",
                        "items": {"type": "string"},
                        "minItems": blank_count,
                        "maxItems": blank_count,
                    }
                },
                "required": ["answers"],
                "additionalProperties": False,
            },
            "options": {"temperature": 0.2, "num_predict": 96},
            "keep_alive": "30m",
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/chat",
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                payload = json.load(response)
            answers = json.loads(payload["message"]["content"])["answers"]
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise AgentError(f"Ollama 返回 HTTP {exc.code}：{detail[:500]}") from exc
        except urllib.error.URLError as exc:
            raise AgentError(f"无法连接本地 Ollama：{exc}") from exc
        except (KeyError, json.JSONDecodeError, TypeError) as exc:
            raise AgentError(f"模型键盘题答案格式无效：{exc}") from exc
        if not isinstance(answers, list) or len(answers) != blank_count:
            raise AgentError(f"键盘题需要 {blank_count} 个答案，模型输出数量不符。")
        normalized: list[str] = []
        for answer in answers:
            if not isinstance(answer, str) or not WORD_RE.fullmatch(answer.strip()):
                raise AgentError(f"键盘题答案不是单个英文单词：{answer!r}")
            normalized.append(answer.strip())
        return tuple(normalized)

    def warm(self) -> None:
        """把模型保留在内存中；只用于预热，不生成答题内容。"""
        body = {
            "model": self.model,
            "prompt": "OK",
            "stream": False,
            "options": {"num_predict": 1},
            "keep_alive": "30m",
        }
        request = urllib.request.Request(
            f"{self.base_url}/api/generate",
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(request, timeout=self.timeout) as response:
            response.read()


class AdbDevice:
    def __init__(self, adb_path: Path, serial: str | None = None) -> None:
        self.adb_path = adb_path
        self.serial = serial

    def _command(self, *args: str) -> list[str]:
        command = [str(self.adb_path)]
        if self.serial:
            command.extend(["-s", self.serial])
        command.extend(args)
        return command

    def _run(self, *args: str, timeout: int = 30) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                self._command(*args),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise AgentError(f"找不到 ADB：{self.adb_path}") from exc
        except subprocess.TimeoutExpired as exc:
            raise AgentError(f"ADB 命令超时：{' '.join(args)}") from exc

    @staticmethod
    def list_devices(adb_path: Path) -> list[tuple[str, str]]:
        temp = AdbDevice(adb_path)
        result = temp._run("devices")
        output = result.stdout.decode("utf-8", errors="replace")
        devices: list[tuple[str, str]] = []
        for line in output.splitlines()[1:]:
            fields = line.strip().split()
            if len(fields) >= 2:
                devices.append((fields[0], fields[1]))
        return devices

    def select_device(self) -> None:
        if self.serial:
            return
        devices = self.list_devices(self.adb_path)
        unauthorized = [serial for serial, state in devices if state != "device"]
        if unauthorized:
            raise AgentError("手机已连接但未授权或处于离线状态，请在手机上允许 USB 调试后重试。")
        ready = [serial for serial, state in devices if state == "device"]
        if not ready:
            raise AgentError("没有检测到已授权的安卓设备，请连接数据线并开启 USB 调试。")
        if len(ready) > 1:
            raise AgentError("检测到多台安卓设备，请使用 --device 参数指定其中一台。")
        self.serial = ready[0]

    def dump_hierarchy(self) -> str:
        remote_path = "/data/local/tmp/cloze_agent_window.xml"
        dumped = self._run("shell", "uiautomator", "dump", remote_path, timeout=45)
        if dumped.returncode != 0:
            detail = dumped.stderr.decode("utf-8", errors="replace")
            raise AgentError(f"导出实时控件树失败：{detail}")
        result = self._run("exec-out", "cat", remote_path, timeout=30)
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace")
            raise AgentError(f"读取实时控件树失败：{detail}")
        xml_text = result.stdout.decode("utf-8", errors="replace")
        if "<hierarchy" not in xml_text:
            raise AgentError("ADB 返回的内容不是有效控件树。")
        return xml_text

    def tap(self, x: int, y: int) -> None:
        result = self._run("shell", "input", "tap", str(x), str(y))
        if result.returncode != 0:
            detail = result.stderr.decode("utf-8", errors="replace")
            raise AgentError(f"点击 ({x}, {y}) 失败：{detail}")


def find_adb(explicit: str | None = None) -> Path:
    candidates: list[str] = []
    if explicit:
        candidates.append(explicit)
    if os.environ.get("ADB_PATH"):
        candidates.append(os.environ["ADB_PATH"])
    which = shutil.which("adb")
    if which:
        candidates.append(which)
    executable = "adb.exe" if os.name == "nt" else "adb"
    candidates.append(str(Path(__file__).resolve().parent / ".tools" / "platform-tools" / executable))
    if os.name == "nt":
        local_app_data = os.environ.get("LOCALAPPDATA", "")
        if local_app_data:
            candidates.append(str(Path(local_app_data) / "Android" / "Sdk" / "platform-tools" / "adb.exe"))
    else:
        candidates.extend(["/usr/bin/adb", "/usr/local/bin/adb"])

    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file():
            return path.resolve()
    raise AgentError("找不到 ADB。请运行项目中的 setup_adb.ps1，或用 --adb 指定 adb.exe。")


def print_plan(question: ClozeQuestion, solution: Solution) -> None:
    print("\n=== 识别到的题干 ===")
    print(question.text)
    print("\n=== 候选词 ===")
    for candidate in question.candidates:
        print(f"  {candidate.index}: {candidate.word}  中心={candidate.bounds.center}")
    print("\n=== 模型补全的句子 ===")
    print(solution.completed)
    print("\n=== 对应的点击顺序 ===")
    for step, index in enumerate(solution.order, 1):
        candidate = question.candidates[index]
        print(f"  {step}. {candidate.word}  点击={candidate.bounds.center}")


def tap_submit(adb: AdbDevice) -> None:
    """重新读取页面并点击提交，避免使用填写前的旧坐标。"""
    hierarchy = hierarchy_from_xml(adb.dump_hierarchy())
    buttons = [
        node
        for node in hierarchy.nodes
        if node.visible
        and node.clickable
        and node.text.strip() == "提交"
        and node.bounds.width >= 100
        and node.bounds.height >= 40
    ]
    if not buttons:
        raise AgentError("填写后没有找到可点击的‘提交’按钮；单词已填入，请手动检查并提交。")
    x, y = buttons[-1].bounds.center
    adb.tap(x, y)
    print(f"已自动点击提交，实时坐标=({x}, {y})")


def add_ollama_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--model", default=DEFAULT_MODEL, help=f"Ollama 模型，默认 {DEFAULT_MODEL}")
    parser.add_argument("--ollama-url", default=DEFAULT_OLLAMA_URL, help="本地 Ollama 地址")
    parser.add_argument("--timeout", type=int, default=180, help="模型请求超时秒数")
    parser.add_argument("--attempts", type=int, default=1, help="模型答案不可用时的尝试次数，默认 1 次（速度优先）")


def command_snapshot(args: argparse.Namespace) -> int:
    hierarchy = load_gkd_snapshot(Path(args.snapshot).expanduser())
    question = parse_cloze_hierarchy(hierarchy)
    print(f"已读取 GKD 快照，应用：{question.package or '未知'}")
    solution = OllamaClient(args.ollama_url, args.model, args.timeout).solve(question, args.attempts)
    print_plan(question, solution)
    print("\n快照模式只验证识别和答题，不会操作手机。")
    return 0


def _tap_text_current(adb: AdbDevice, hierarchy: Hierarchy, text: str) -> None:
    nodes = [n for n in hierarchy.nodes if n.visible and n.text.strip() == text]
    clickable = [n for n in nodes if n.clickable]
    nodes = clickable or nodes
    if not nodes:
        raise AgentError(f"当前页面没有找到‘{text}’。")
    x, y = nodes[-1].bounds.center
    adb.tap(x, y)


def _choose_assignment(open_slots: list[int], available: list[int],
                       tried: list[set[int]]) -> dict[int, int]:
    """为所有未锁定空分配一个尚未试过的候选词，且本轮不重复用词。"""
    options = {slot: [c for c in available if c not in tried[slot]] for slot in open_slots}
    if any(not values for values in options.values()):
        raise AgentError("剩余候选无法覆盖所有空；可能存在未提交的残留答案，请先清空选择。")

    assignment: dict[int, int] = {}
    used: set[int] = set()

    def dfs() -> bool:
        if len(assignment) == len(open_slots):
            return True
        remaining_slots = [s for s in open_slots if s not in assignment]
        slot = min(remaining_slots, key=lambda s: len(options[s]))
        for candidate in options[slot]:
            if candidate in used:
                continue
            assignment[slot] = candidate
            used.add(candidate)
            if dfs():
                return True
            used.remove(candidate)
            del assignment[slot]
        return False

    if not dfs():
        raise AgentError("无法生成新的候选词排列，请先清空选择后重试。")
    return assignment


def command_brute(args: argparse.Namespace) -> int:
    """不调用模型：每轮填满所有空再提交，正确项保留，剩余空换新排列。"""
    adb = AdbDevice(find_adb(args.adb), args.device)
    adb.select_device()
    tried: list[set[int]] = []
    previous: dict[int, int] = {}
    bank: list[str] = []
    started = time.time()

    for attempt in range(1, args.max_attempts + 1):
        hierarchy = hierarchy_from_xml(adb.dump_hierarchy())
        if args.reset and attempt == 1:
            _tap_text_current(adb, hierarchy, "清空选择")
            time.sleep(args.submit_delay)
            hierarchy = hierarchy_from_xml(adb.dump_hierarchy())
        if any(n.visible and n.text.strip() == "下一题" for n in hierarchy.nodes):
            print(f"本题已全部答对，共提交 {attempt - 1} 轮，耗时 {time.time() - started:.1f} 秒。")
            return 0

        try:
            slots, current_candidates, slot_bounds = parse_brute_progress(
                hierarchy, {word.lower() for word in bank} if bank else None
            )
        except AgentError as exc:
            if "空槽数" not in str(exc):
                raise
            # 有词已填入但尚未提交成功，不能把它们当作已确认答案。
            print("检测到未提交残留，清空后重试本轮。")
            _tap_text_current(adb, hierarchy, "清空选择")
            previous = {}
            time.sleep(args.submit_delay)
            continue
        if not bank:
            bank = [candidate.word for candidate in current_candidates]
            for word in slots:
                if word and word.lower() not in {item.lower() for item in bank}:
                    bank.append(word)
        elif any(candidate.word.lower() not in {item.lower() for item in bank}
                 for candidate in current_candidates):
            print(f"页面已进入新题，上一题完成，耗时 {time.time() - started:.1f} 秒。")
            return 0
        if not tried:
            tried = [set() for _ in slots]
        for slot, candidate in previous.items():
            if not slots[slot]:
                tried[slot].add(candidate)

        open_slots = [i for i, word in enumerate(slots) if not word]
        if not open_slots:
            # 上次提交可能尚未生效：保留 previous，提交成功后仍需记录失败词。
            _tap_text_current(adb, hierarchy, "提交")
            time.sleep(args.submit_delay)
            continue
        previous = {}

        # 已保留的词不再分配给其他空。
        used: set[int] = set()
        for word in slots:
            if not word:
                continue
            found = [i for i, candidate_word in enumerate(bank)
                     if i not in used and candidate_word.lower() == word.lower()]
            if found:
                used.add(found[0])
        available = [i for i in range(len(bank)) if i not in used]
        assignment = _choose_assignment(open_slots, available, tried)
        print(f"第 {attempt} 轮：" + "，".join(
            f"空{slot + 1}={bank[candidate]}"
            for slot, candidate in assignment.items()
        ))

        # 候选词会按空格先后顺序自动填入；每次点击前刷新位移后的坐标。
        latest = hierarchy
        for slot in open_slots:
            expected = bank[assignment[slot]]
            current_candidates = extract_candidates(latest)
            matches = [c for c in current_candidates if c.word == expected]
            if len(matches) != 1:
                raise AgentError(f"无法定位候选词 {expected}，已停止。")
            # 先选中目标空，避免页面沿用上次提交前的选中位置。
            target_x, target_y = slot_bounds[slot].center
            adb.tap(target_x, target_y)
            time.sleep(0.12)
            x, y = matches[0].bounds.center
            adb.tap(x, y)
            time.sleep(args.tap_delay)
            latest = hierarchy_from_xml(adb.dump_hierarchy())

        _tap_text_current(adb, latest, "提交")
        previous = assignment
        time.sleep(args.submit_delay)

    raise AgentError(f"已达到 {args.max_attempts} 轮提交上限，停止操作。")


def command_run(args: argparse.Namespace) -> int:
    adb = AdbDevice(find_adb(args.adb), args.device)
    adb.select_device()
    xml_text = adb.dump_hierarchy()
    if args.save_xml:
        output = Path(args.save_xml).expanduser().resolve()
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(xml_text, encoding="utf-8")
        print(f"实时 XML 已保存到：{output}")

    question = parse_cloze_hierarchy(hierarchy_from_xml(xml_text))
    if question.package != "com.tencent.mm" and not args.allow_other_apps:
        raise AgentError(f"当前页面属于 {question.package or '未知应用'}，不是微信；已停止点击。")

    print(f"已读取手机实时控件树，共 {question.blank_count} 个空格。")
    solution = OllamaClient(args.ollama_url, args.model, args.timeout).solve(question, args.attempts)
    print_plan(question, solution)

    if not args.tap:
        print("\n当前是仅识别模式，没有点击手机。确认识别无误后使用 --tap 自动填写。")
        return 0

    print("\n开始自动填写……")
    current_candidates = question.candidates
    for step, index in enumerate(solution.order, 1):
        if step > 1:
            # 单词填入后题干可能增高，按钮会移动；每次点击前都刷新实时坐标。
            current_candidates = extract_candidates(hierarchy_from_xml(adb.dump_hierarchy()))
            if len(current_candidates) != len(question.candidates):
                raise AgentError("点击过程中候选词数量发生变化，已停止后续点击。")

        expected_word = question.candidates[index].word
        candidate = current_candidates[index]
        if candidate.word != expected_word:
            matches = [item for item in current_candidates if item.word == expected_word]
            if len(matches) != 1:
                raise AgentError(f"点击过程中无法重新定位候选词 {expected_word}，已停止。")
            candidate = matches[0]

        x, y = candidate.bounds.center
        adb.tap(x, y)
        print(f"  已点击 {step}/{len(solution.order)}：{candidate.word}，实时坐标=({x}, {y})")
        time.sleep(args.tap_delay)
    if args.submit:
        tap_submit(adb)
    else:
        print("填写动作已执行完毕，请在手机上检查后手动提交。")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=f"{APP_NAME}：本地 Ollama + ADB，无需付费 API")
    subparsers = parser.add_subparsers(dest="command", required=True)

    snapshot = subparsers.add_parser("snapshot", help="解析 GKD ZIP/JSON，仅测试识别和答题")
    snapshot.add_argument("snapshot", help="GKD 快照 ZIP 或 JSON 路径")
    add_ollama_arguments(snapshot)
    snapshot.set_defaults(func=command_snapshot)

    run = subparsers.add_parser("run", help="读取手机当前页面；默认不点击")
    run.add_argument("--tap", action="store_true", help="按模型答案点击候选词")
    run.add_argument("--submit", action="store_true", help="与 --tap 配合，填写后自动点击提交")
    run.add_argument("--dry-run", action="store_true", help="仅识别；与默认行为相同，便于明确表达")
    run.add_argument("--device", help="ADB 设备序列号；只有一台设备时无需填写")
    run.add_argument("--adb", help="adb.exe 路径；默认自动寻找项目内或系统 ADB")
    run.add_argument("--tap-delay", type=float, default=0.45, help="两次点击间隔秒数，默认 0.45")
    run.add_argument("--save-xml", help="可选：保存实时 UIAutomator XML 以便调试")
    run.add_argument("--allow-other-apps", action="store_true", help="允许非微信页面（不建议）")
    add_ollama_arguments(run)
    run.set_defaults(func=command_run)

    brute = subparsers.add_parser("brute", help="无模型逐空尝试，提交后正确答案保留，直至本题完成")
    brute.add_argument("--device", help="ADB 设备序列号；只有一台设备时无需填写")
    brute.add_argument("--adb", help="adb.exe 路径；默认自动寻找")
    brute.add_argument("--tap-delay", type=float, default=0.2, help="点击候选词后的等待秒数")
    brute.add_argument("--submit-delay", type=float, default=0.8, help="提交后的页面刷新等待秒数")
    brute.add_argument("--max-attempts", type=int, default=20, help="最大提交轮数，默认 20")
    brute.add_argument("--reset", action="store_true", help="开始前清空所有选择，用于清除未提交残留")
    brute.set_defaults(func=command_brute)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if getattr(args, "tap_delay", 0.45) < 0.15:
        parser.error("--tap-delay 不能小于 0.15 秒")
    if getattr(args, "attempts", 3) < 1:
        parser.error("--attempts 必须至少为 1")
    if getattr(args, "submit", False) and not getattr(args, "tap", False):
        parser.error("--submit 必须与 --tap 一起使用")
    try:
        return int(args.func(args))
    except AgentError as exc:
        print(f"\n错误：{exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\n用户已中止，后续点击未执行。", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
