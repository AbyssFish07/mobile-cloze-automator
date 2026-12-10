from __future__ import annotations

import sys
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from phone_cloze_agent import AgentError, hierarchy_from_xml, load_gkd_snapshot  # noqa: E402
from phone_cloze_fast import (  # noqa: E402
    FastDevice,
    AutoRunner,
    PERMUTATION_RETRY_ERROR,
    RESIDUAL_RETRY_ERROR,
    inspect_page,
    page_kind,
    parse_keyboard_hierarchy,
    parse_revealed_answers,
    question_number,
)

SAMPLE = PROJECT / "samples" / "wechat_gkd_snapshot.zip"


def keyboard_xml() -> str:
    root = ET.Element("hierarchy", {"rotation": "0"})
    page = ET.SubElement(root, "node", {
        "text": "", "class": "android.view.ViewGroup", "package": "com.tencent.mm",
        "clickable": "false", "visible-to-user": "true", "bounds": "[0,0][1260,2800]",
    })
    question = ET.SubElement(page, "node", {
        "text": "", "class": "android.view.ViewGroup", "package": "com.tencent.mm",
        "clickable": "false", "visible-to-user": "true", "bounds": "[70,500][1190,1000]",
    })
    pieces = [
        ("9. I need a ", "[100,600][400,700]", "false"),
        ("", "[400,600][600,700]", "true"),
        (" and a helpful ", "[100,720][500,820]", "false"),
        ("", "[500,720][700,820]", "true"),
        (".", "[700,720][730,820]", "false"),
    ]
    for text, bounds, clickable in pieces:
        ET.SubElement(question, "node", {
            "text": text, "class": "android.widget.TextView", "package": "com.tencent.mm",
            "clickable": clickable, "visible-to-user": "true", "bounds": bounds,
        })
    for text, bounds in [
        ("试题来源：Section A 1-4", "[70,1050][800,1120]"),
        ("按照编号输入答案", "[70,1200][800,1280]"),
    ]:
        ET.SubElement(page, "node", {
            "text": text, "class": "android.widget.TextView", "package": "com.tencent.mm",
            "clickable": "false", "visible-to-user": "true", "bounds": bounds,
        })
    for number, top in [("①", 1350), ("②", 1600)]:
        row = ET.SubElement(page, "node", {
            "text": "", "class": "android.view.ViewGroup", "package": "com.tencent.mm",
            "clickable": "true", "visible-to-user": "true", "bounds": f"[70,{top}][1190,{top+160}]",
        })
        ET.SubElement(row, "node", {
            "text": f"{number} 点击输入", "class": "android.widget.TextView", "package": "com.tencent.mm",
            "clickable": "false", "visible-to-user": "true", "bounds": f"[100,{top+30}][900,{top+120}]",
        })
    ET.SubElement(page, "node", {
        "text": "提交", "class": "android.widget.Button", "package": "com.tencent.mm",
        "clickable": "true", "visible-to-user": "true", "bounds": "[654,2583][1207,2716]",
    })
    return ET.tostring(root, encoding="unicode")


class FastParsingTests(unittest.TestCase):
    def test_real_selection_snapshot_and_cached_instruction(self) -> None:
        hierarchy = load_gkd_snapshot(SAMPLE)
        self.assertEqual(page_kind(hierarchy), "selection")
        self.assertEqual(question_number(hierarchy), 3)
        self.assertEqual(inspect_page(hierarchy)["blank_count"], 6)

    def test_completion_instruction_is_not_completion_page(self) -> None:
        xml = """<hierarchy><node text="2. 首次完成强化练习，即可获得对应星星。"
        class="android.widget.TextView" package="com.tencent.mm" clickable="false"
        visible-to-user="true" bounds="[0,0][500,100]" /></hierarchy>"""
        self.assertNotEqual(page_kind(hierarchy_from_xml(xml)), "complete")

    def test_keyboard_question_and_inputs(self) -> None:
        hierarchy = hierarchy_from_xml(keyboard_xml())
        self.assertEqual(page_kind(hierarchy), "keyboard")
        question = parse_keyboard_hierarchy(hierarchy)
        self.assertEqual(question.blank_count, 2)
        self.assertEqual(question.remaining_blanks, 2)
        self.assertEqual(question.text, "9. I need a ____ and a helpful ____.")
        self.assertEqual(len(question.inputs), 2)
        self.assertEqual(question.inputs[0].bounds.center, (630, 1430))
        self.assertIsNone(question.inputs[0].value)

    def test_partially_correct_keyboard(self) -> None:
        root = ET.fromstring(keyboard_xml())
        page = root[0]
        question_node = page[0]
        first_blank = next(n for n in question_node if n.attrib["clickable"] == "true")
        first_blank.attrib["clickable"] = "false"
        first_blank.attrib["text"] = "helpful"
        for node in page.iter("node"):
            if node.attrib.get("text") == "① 点击输入":
                node.attrib["text"] = "① answer"
        ET.SubElement(page, "node", {
            "text": "1. answer 2. solution", "class": "android.widget.TextView",
            "package": "com.tencent.mm", "clickable": "false", "visible-to-user": "true",
            "bounds": "[70,1800][900,1900]",
        })
        hierarchy = hierarchy_from_xml(ET.tostring(root, encoding="unicode"))
        question = parse_keyboard_hierarchy(hierarchy)
        self.assertEqual(question.blank_count, 2)
        self.assertEqual(question.remaining_blanks, 1)
        self.assertEqual(parse_revealed_answers(hierarchy, 2), ("answer", "solution"))

    def test_revealed_answers(self) -> None:
        xml = """<hierarchy><node text="1. subway 2. horrible" class="android.widget.TextView"
        package="com.tencent.mm" clickable="false" visible-to-user="true"
        bounds="[0,0][800,100]" /></hierarchy>"""
        self.assertEqual(parse_revealed_answers(hierarchy_from_xml(xml), 2), ("subway", "horrible"))

    def test_keyboard_coordinate_fallback(self) -> None:
        device = object.__new__(FastDevice)
        device.width, device.height = 1260, 2800
        runner = object.__new__(AutoRunner)
        runner.device = device
        points = runner.key_points(hierarchy_from_xml(keyboard_xml()), "qaz")
        self.assertEqual(points, [(77, 2326), (77, 2506), (199, 2682)])


class RetryTests(unittest.TestCase):
    @staticmethod
    def fake_runner(outcomes):
        runner = object.__new__(AutoRunner)
        runner.log = lambda message: None
        calls = []

        def run_set(**kwargs):
            calls.append(kwargs)
            runner.question_timings = []
            outcome = outcomes[len(calls) - 1]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        runner.run_set = run_set
        return runner, calls

    def test_residual_error_retries_then_succeeds(self):
        success = {
            "ok": True, "completed_questions": 1, "set_complete": True, "seconds": 0.1,
            "questions": [{"number": 1, "kind": "selection", "seconds": 0.1}],
        }
        runner, calls = self.fake_runner([AgentError(RESIDUAL_RETRY_ERROR), success])
        result = runner.run_set_with_retries(max_questions=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["retries"], 1)
        self.assertEqual(result["completed_questions"], 1)

    def test_permutation_error_retries_then_succeeds(self):
        success = {
            "ok": True, "completed_questions": 1, "set_complete": True, "seconds": 0.1,
            "questions": [{"number": 1, "kind": "selection", "seconds": 0.1}],
        }
        runner, calls = self.fake_runner([AgentError(PERMUTATION_RETRY_ERROR), success])
        result = runner.run_set_with_retries(max_questions=1)
        self.assertEqual(len(calls), 2)
        self.assertEqual(result["retries"], 1)

    def test_residual_error_stops_after_three_retries(self):
        runner, calls = self.fake_runner([AgentError(RESIDUAL_RETRY_ERROR)] * 4)
        with self.assertRaisesRegex(AgentError, "剩余候选无法覆盖所有空"):
            runner.run_set_with_retries(max_questions=1)
        self.assertEqual(len(calls), 4)

    def test_other_error_is_not_retried(self):
        runner, calls = self.fake_runner([AgentError("其他页面错误")])
        with self.assertRaisesRegex(AgentError, "其他页面错误"):
            runner.run_set_with_retries(max_questions=1)
        self.assertEqual(len(calls), 1)


if __name__ == "__main__":
    unittest.main()
