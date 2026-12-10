#!/usr/bin/env python3
"""自动遍历任务首页，把每套强化练习补足到指定累计轮次。

复用 phone_cloze_fast 的单轮答题状态机；每轮结束后返回说明页，以页面上的
“累计完成轮次”为唯一完成依据。进度实时写入 JSON，异常后可从当前手机页面续跑。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable

from phone_cloze_agent import (
    DEFAULT_MODEL,
    DEFAULT_OLLAMA_URL,
    AgentError,
    Hierarchy,
    OllamaClient,
    UiNode,
    find_adb,
)
from phone_cloze_fast import (
    AutoRunner,
    FastDevice,
    NeedsTakeover,
    _text_nodes,
    capture_debug,
    page_kind,
)
from settings import load_settings

ROOT = Path(__file__).resolve().parent
TASK_RE = re.compile(r"^\s*(\d{1,2})-")
ROUND_RE = re.compile(r"累计完成轮次\s*[：:]\s*(\d+)")
ACTIVE_QUESTION_PAGES = {"selection", "keyboard", "result"}


def visible_tasks(hierarchy: Hierarchy) -> dict[int, UiNode]:
    """读取首页任务编号；只接受“11-...”形式的任务标题。"""
    result: dict[int, UiNode] = {}
    for node in hierarchy.nodes:
        if not node.visible:
            continue
        match = TASK_RE.match(node.text.strip())
        if match:
            result[int(match.group(1))] = node
    return result


def is_detail_page(hierarchy: Hierarchy) -> bool:
    return any(
        node.visible and node.clickable and node.text.strip() == "强化练习"
        for node in hierarchy.nodes
    )


def outer_page_kind(hierarchy: Hierarchy) -> str:
    """识别外层页面，并避免把详情/说明页缓存的首页误认为当前首页。"""
    kind = page_kind(hierarchy)
    if kind != "unknown":
        return kind
    if is_detail_page(hierarchy):
        return "detail"
    if visible_tasks(hierarchy):
        return "home"
    return "unknown"


def parse_completed_rounds(hierarchy: Hierarchy) -> int:
    """兼容合并文本和“标签 + 同行数字”两种控件结构。"""
    for node in hierarchy.nodes:
        match = ROUND_RE.search(node.text)
        if node.visible and match:
            return int(match.group(1))

    labels = [
        node for node in hierarchy.nodes
        if node.visible and node.text.strip().startswith("累计完成轮次")
    ]
    if not labels:
        raise NeedsTakeover("当前说明页没有找到“累计完成轮次”。")
    label = labels[-1]
    label_y = (label.bounds.top + label.bounds.bottom) / 2
    choices: list[tuple[int, int]] = []
    for node in hierarchy.nodes:
        text = node.text.strip()
        if not node.visible or not re.fullmatch(r"\d+", text):
            continue
        node_y = (node.bounds.top + node.bounds.bottom) / 2
        if abs(node_y - label_y) > max(45, label.bounds.height):
            continue
        if not (label.bounds.right - 8 <= node.bounds.left <= label.bounds.right + 260):
            continue
        choices.append((node.bounds.left, int(text)))
    if not choices:
        raise NeedsTakeover("找到了“累计完成轮次”标签，但没有识别到右侧数值。")
    return min(choices)[1]


def parse_set_numbers(value: str) -> list[int]:
    """解析 1-15、1,3,5 或 1-3,7,9-10。"""
    numbers: set[int] = set()
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        match = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", part)
        if not match:
            raise argparse.ArgumentTypeError(f"无法解析套题范围：{part}")
        start = int(match.group(1))
        end = int(match.group(2) or start)
        if start < 1 or end < start or end > 99:
            raise argparse.ArgumentTypeError(f"套题范围无效：{part}")
        numbers.update(range(start, end + 1))
    if not numbers:
        raise argparse.ArgumentTypeError("至少需要一套题。")
    return sorted(numbers)


class CampaignProgress:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.data: dict[str, Any] = {
            "version": 1,
            "current_set": None,
            "sets": {},
            "updated_at": None,
        }
        if path.exists():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError) as exc:
                raise AgentError(f"进度文件无法读取：{path}；请先检查该文件。") from exc
            if not isinstance(loaded, dict) or not isinstance(loaded.get("sets"), dict):
                raise AgentError(f"进度文件格式不正确：{path}")
            self.data.update(loaded)

    def save(self) -> None:
        self.data["updated_at"] = datetime.now().isoformat(timespec="seconds")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(self.data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        temporary.replace(self.path)

    def set_current(self, number: int | None) -> None:
        self.data["current_set"] = number
        self.save()

    def record_rounds(self, number: int, rounds: int, target: int) -> None:
        sets = self.data.setdefault("sets", {})
        item = sets.setdefault(str(number), {})
        item["rounds"] = rounds
        item["complete"] = rounds >= target
        item["verified_at"] = datetime.now().isoformat(timespec="seconds")
        # 有实际进展说明错误已被跨过，避免看板继续显示旧异常。
        self.data.pop("last_error", None)
        self.save()

    def rounds(self, number: int) -> int:
        item = self.data.get("sets", {}).get(str(number), {})
        return int(item.get("rounds", 0))

    def is_complete(self, number: int, target: int) -> bool:
        item = self.data.get("sets", {}).get(str(number), {})
        return bool(item.get("complete")) and int(item.get("rounds", 0)) >= target


class CampaignRunner:
    def __init__(
        self,
        runner: AutoRunner,
        progress: CampaignProgress,
        set_numbers: Iterable[int],
        *,
        target_rounds: int | None = None,
        max_retries: int = 3,
        max_questions: int = 10,
        logger: Callable[[str], None] = print,
    ) -> None:
        self.runner = runner
        self.device = runner.device
        self.progress = progress
        self.set_numbers = list(set_numbers)
        self.target_rounds = (
            target_rounds if target_rounds is not None else load_settings()["target_rounds"]
        )
        self.max_retries = max_retries
        self.max_questions = max_questions
        self.log = logger

    def read(self) -> Hierarchy:
        return self.runner.read()

    def wait_outer(self, expected: set[str], timeout: float = 15) -> Hierarchy:
        deadline = time.monotonic() + timeout
        latest: Hierarchy | None = None
        while time.monotonic() < deadline:
            latest = self.read()
            if outer_page_kind(latest) in expected:
                return latest
            time.sleep(0.12)
        actual = outer_page_kind(latest) if latest is not None else "unknown"
        raise NeedsTakeover(f"等待页面 {sorted(expected)} 超时，当前为 {actual}。")

    def back(self) -> None:
        result = self.device.adb._run("shell", "input", "keyevent", "4")
        if result.returncode != 0:
            raise AgentError("ADB 返回键执行失败。")
        time.sleep(0.55)

    def foreground_package(self) -> str:
        result = self.device.adb._run("shell", "dumpsys", "window", "windows")
        text = result.stdout.decode("utf-8", errors="replace")
        matches = re.findall(r"mCurrentFocus=Window\{[^}]*?\s(com\.[\w.]+)/", text)
        return matches[-1] if matches else ""

    def ensure_foreground(self) -> None:
        """系统面板抢占前台时回到微信：最多两次返回，之后只把微信拉回前台。"""
        for _ in range(2):
            if self.foreground_package() == "com.tencent.mm":
                return
            self.back()
        if self.foreground_package() == "com.tencent.mm":
            return
        self.device.adb._run(
            "shell", "monkey", "-p", "com.tencent.mm",
            "-c", "android.intent.category.LAUNCHER", "1",
        )
        time.sleep(1.5)
        if self.foreground_package() != "com.tencent.mm":
            raise NeedsTakeover("无法把微信拉回前台，已停止，避免继续乱按返回键。")

    def swipe(self, *, downwards: bool) -> None:
        # 只落在任务卡片区域，避免在顶部横幅或标签栏上触发点击。
        x = self.device.width // 2
        near, far = int(self.device.height * 0.52), int(self.device.height * 0.82)
        start, end = (near, far) if downwards else (far, near)
        result = self.device.adb._run(
            "shell", "input", "swipe", str(x), str(start), str(x), str(end), "500"
        )
        if result.returncode != 0:
            raise AgentError("ADB 滑动任务列表失败。")
        time.sleep(0.8)

    def go_home(self) -> Hierarchy:
        for _ in range(6):
            hierarchy = self.read()
            kind = outer_page_kind(hierarchy)
            if kind == "home":
                return hierarchy
            if kind == "complete":
                self.runner.tap_text(hierarchy, "返回")
                time.sleep(0.55)
            elif kind in {"entry", "detail"}:
                self.back()
            else:
                raise NeedsTakeover(f"无法从当前 {kind} 页面安全返回任务首页。")
        raise NeedsTakeover("连续返回后仍未到任务首页。")

    def _signature(self, tasks: dict[int, UiNode]) -> tuple[Any, ...]:
        return tuple(
            (n, tasks[n].bounds.top) for n in sorted(tasks)
        )

    def scroll_to_top(self) -> None:
        previous = None
        for _ in range(12):
            tasks = visible_tasks(self.read())
            signature = self._signature(tasks)
            if signature == previous:
                return
            previous = signature
            self.swipe(downwards=True)

    def locate_task(self, number: int) -> tuple[Hierarchy, UiNode]:
        # 由前向后扫一遍；到底后回到顶部再扫一遍，覆盖列表首尾相邻的情况。
        for sweep in range(2):
            if sweep:
                self.scroll_to_top()
            previous = None
            for _ in range(40):
                hierarchy = self.read()
                if outer_page_kind(hierarchy) != "home":
                    raise NeedsTakeover("查找套题时当前不在任务首页。")
                tasks = visible_tasks(hierarchy)
                if number in tasks:
                    return hierarchy, tasks[number]
                if not tasks:
                    raise NeedsTakeover("任务首页没有识别到带序号的套题卡片。")
                signature = self._signature(tasks)
                if signature == previous:
                    break
                previous = signature
                self.swipe(downwards=False)
        raise NeedsTakeover(f"来回滚动任务列表后仍未找到第 {number} 套。")

    def enter_set(self, number: int) -> tuple[Hierarchy, int]:
        self.log(f"\n########## 第 {number} 套：进入强化练习 ##########")
        hierarchy, task = self.locate_task(number)
        self.progress.set_current(number)
        self.device.tap(*task.bounds.center)
        detail = self.wait_outer({"detail"})
        self.runner.tap_text(detail, "强化练习")
        entry = self.wait_outer({"entry"})
        rounds = parse_completed_rounds(entry)
        self.progress.record_rounds(number, rounds, self.target_rounds)
        self.log(f"第 {number} 套当前累计完成轮次：{rounds}/{self.target_rounds}")
        return entry, rounds

    def return_to_entry(self, number: int, complete: Hierarchy) -> Hierarchy:
        self.runner.tap_text(complete, "返回")
        hierarchy = self.wait_outer({"entry", "detail", "home"})
        kind = outer_page_kind(hierarchy)
        if kind == "detail":
            self.runner.tap_text(hierarchy, "强化练习")
            hierarchy = self.wait_outer({"entry"})
        elif kind == "home":
            hierarchy, _ = self.enter_set(number)
        return hierarchy

    def process_set(self, number: int, *, resume_inside: bool = False) -> None:
        if resume_inside:
            hierarchy = self.read()
            kind = outer_page_kind(hierarchy)
            if kind == "home":
                hierarchy, rounds = self.enter_set(number)
            elif kind == "detail":
                self.runner.tap_text(hierarchy, "强化练习")
                hierarchy = self.wait_outer({"entry"})
                rounds = parse_completed_rounds(hierarchy)
            elif kind == "entry":
                # 说明页就在眼前，以页面数值为准，不信任旧记录。
                rounds = parse_completed_rounds(hierarchy)
                self.progress.record_rounds(number, rounds, self.target_rounds)
            else:
                rounds = self.progress.rounds(number)
        else:
            hierarchy, rounds = self.enter_set(number)

        recoveries = 0
        while rounds < self.target_rounds:
            kind = outer_page_kind(hierarchy)
            if kind in ACTIVE_QUESTION_PAGES | {"entry"}:
                self.log(
                    f"\n-------- 第 {number} 套，第 {rounds + 1}/{self.target_rounds} 轮 --------"
                )
                try:
                    result = self.runner.run_set_with_retries(
                        auto_start=True,
                        max_questions=self.max_questions,
                        max_retries=self.max_retries,
                    )
                except AgentError as exc:
                    if "不是微信" in str(exc) and recoveries < 3:
                        recoveries += 1
                        self.log("系统界面抢占了前台，先退回微信并重试本轮。")
                        capture_debug(self.device, str(exc))
                        self.ensure_foreground()
                        time.sleep(1.2)
                        hierarchy = self.read()
                        if outer_page_kind(hierarchy) == "unknown":
                            hierarchy = self.wait_outer(
                                {"entry", "detail", "home", "selection", "keyboard", "result", "complete"}
                            )
                        continue
                    raise
                if not result.get("set_complete"):
                    raise NeedsTakeover("本轮答题结束但未识别到结算页，暂停批量流程。")
                hierarchy = self.wait_outer({"complete"})
            elif kind != "complete":
                raise NeedsTakeover(f"第 {number} 套当前页面为 {kind}，无法继续本轮。")

            previous = rounds
            hierarchy = self.return_to_entry(number, hierarchy)
            rounds = parse_completed_rounds(hierarchy)
            if rounds <= previous:
                raise NeedsTakeover(
                    f"第 {number} 套完成一轮后累计轮次未增加（仍为 {rounds}），已停止。"
                )
            self.progress.record_rounds(number, rounds, self.target_rounds)
            self.log(f"第 {number} 套已核验累计完成轮次：{rounds}/{self.target_rounds}")

        self.progress.record_rounds(number, rounds, self.target_rounds)
        self.log(f"第 {number} 套目标完成，返回任务首页。")
        self.go_home()
        self.progress.set_current(None)

    def run(self) -> dict[str, Any]:
        current = self.progress.data.get("current_set")
        if current is not None:
            current = int(current)
            self.log(f"检测到上次进度，优先续跑第 {current} 套。")
            self.process_set(current, resume_inside=True)
        else:
            kind = outer_page_kind(self.read())
            if kind in {"entry", "detail", "complete"}:
                self.log("当前位于套题内部但没有未完成任务记录，先安全返回首页。")
                self.go_home()
            elif kind in ACTIVE_QUESTION_PAGES:
                raise NeedsTakeover("当前正在答题但没有套题进度记录，无法安全确定套号。")

        for number in self.set_numbers:
            if self.progress.is_complete(number, self.target_rounds):
                self.log(f"第 {number} 套已有完成记录，跳过。")
                continue
            self.process_set(number)

        summary = {
            str(number): self.progress.rounds(number) for number in self.set_numbers
        }
        incomplete = [
            number for number in self.set_numbers
            if not self.progress.is_complete(number, self.target_rounds)
        ]
        if incomplete:
            raise AgentError(f"以下套题尚未达到目标轮次：{incomplete}")
        self.log("\n全部目标完成：" + json.dumps(summary, ensure_ascii=False))
        return {"ok": True, "target_rounds": self.target_rounds, "sets": summary}


def build_parser() -> argparse.ArgumentParser:
    settings = load_settings()
    parser = argparse.ArgumentParser(description="自动完成多套强化练习并核验累计轮次")
    parser.add_argument("--adb", help="adb.exe 路径；默认使用项目内 ADB")
    parser.add_argument("--serial", help="手机序列号；只有一台设备时可省略")
    parser.add_argument("--ollama", default=DEFAULT_OLLAMA_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--model-timeout", type=int, default=180)
    parser.add_argument("--sets", type=parse_set_numbers, default=parse_set_numbers(settings["sets"]))
    parser.add_argument("--target-rounds", type=int, default=settings["target_rounds"])
    parser.add_argument("--retries", type=int, default=3)
    parser.add_argument("--max-questions", type=int, default=10)
    parser.add_argument("--progress", type=Path, default=ROOT / "强化训练进度.json")
    parser.add_argument("--keyboard-mode", choices=["model", "reveal"], default="model")
    parser.add_argument("--recovery", choices=["brute", "stop"], default="brute")
    parser.add_argument("--no-model", action="store_true")
    parser.add_argument("--no-warm", action="store_true")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.target_rounds < 1 or args.retries < 0 or args.max_questions < 1:
        raise AgentError("target-rounds、max-questions 必须为正数，retries 不能小于 0。")
    progress = CampaignProgress(args.progress.expanduser().resolve())
    device = FastDevice(find_adb(args.adb), args.serial)
    try:
        ollama = OllamaClient(args.ollama, args.model, timeout=args.model_timeout)
        runner = AutoRunner(
            device,
            ollama,
            recovery=args.recovery,
            keyboard_mode=args.keyboard_mode,
            use_model=not args.no_model,
        )
        if not args.no_warm:
            runner.start_warm()
        campaign = CampaignRunner(
            runner,
            progress,
            args.sets,
            target_rounds=args.target_rounds,
            max_retries=args.retries,
            max_questions=args.max_questions,
        )
        result = campaign.run()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except AgentError as exc:
        progress.data["last_error"] = str(exc)
        progress.save()
        paths = capture_debug(device, str(exc))
        print(f"错误：{exc}", file=sys.stderr)
        print(f"已保留进度：{progress.path}", file=sys.stderr)
        print(f"已保存现场：{paths}", file=sys.stderr)
        return 2
    finally:
        device.close()


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("用户中断；进度已保留，可重新运行续跑。", file=sys.stderr)
        raise SystemExit(130)
