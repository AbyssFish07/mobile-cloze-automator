from __future__ import annotations

import json
import sys
import unittest
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from phone_cloze_agent import (  # noqa: E402
    Bounds,
    Candidate,
    ClozeQuestion,
    OllamaClient,
    hierarchy_from_xml,
    load_gkd_snapshot,
    parse_cloze_hierarchy,
)

SAMPLE = PROJECT / "samples" / "wechat_gkd_snapshot.zip"


def gkd_json() -> dict:
    with zipfile.ZipFile(SAMPLE) as archive:
        name = next(name for name in archive.namelist() if name.endswith(".json"))
        with archive.open(name) as file:
            return json.load(file)


def gkd_as_uiautomator_xml() -> str:
    data = gkd_json()
    root = ET.Element("hierarchy", {"rotation": "0"})
    elements: dict[int, ET.Element] = {}
    for raw in data["nodes"]:
        attr = raw["attr"]
        bounds = f"[{attr['left']},{attr['top']}][{attr['right']},{attr['bottom']}]"
        elements[raw["id"]] = ET.Element(
            "node",
            {
                "text": attr.get("text") or "",
                "resource-id": str(attr.get("id") or ""),
                "class": attr.get("name") or "",
                "package": data["appId"],
                "clickable": str(bool(attr.get("clickable"))).lower(),
                "visible-to-user": str(bool(attr.get("visibleToUser", True))).lower(),
                "bounds": bounds,
            },
        )
    for raw in data["nodes"]:
        element = elements[raw["id"]]
        parent = elements.get(raw.get("pid"))
        (parent if parent is not None else root).append(element)
    return ET.tostring(root, encoding="unicode")


class HierarchyTests(unittest.TestCase):
    def assert_sample(self, question) -> None:
        self.assertEqual(question.blank_count, 6)
        self.assertEqual(
            question.text,
            "3. Besides, I could ____ him ____ of the ____ from my ____ as a ____ ____.",
        )
        self.assertEqual(
            [candidate.word for candidate in question.candidates],
            ["teach", "some", "player", "time", "basics", "badminton"],
        )
        self.assertEqual(question.candidates[0].bounds.center, (322, 1370))
        self.assertEqual(question.candidates[5].bounds.center, (938, 1760))

    def test_parse_real_gkd_snapshot(self) -> None:
        self.assert_sample(parse_cloze_hierarchy(load_gkd_snapshot(SAMPLE)))

    def test_parse_live_style_xml(self) -> None:
        self.assert_sample(parse_cloze_hierarchy(hierarchy_from_xml(gkd_as_uiautomator_xml())))


def make_question(text: str, words: list[str]) -> ClozeQuestion:
    candidates = tuple(Candidate(i, word, Bounds(0, 0, 10, 10)) for i, word in enumerate(words))
    return ClozeQuestion(text, candidates, text.count("____"), "com.tencent.mm")


class MapAnswersTests(unittest.TestCase):
    def test_sample_sentence(self) -> None:
        question = make_question(
            "3. Besides, I could ____ him ____ of the ____ from my ____ as a ____ ____.",
            ["teach", "some", "player", "time", "basics", "badminton"],
        )
        value = {"answers": ["teach", "some", "basics", "time", "badminton", "player"]}
        solution = OllamaClient._map_answers(value, question)
        self.assertEqual(solution.order, (0, 1, 4, 3, 5, 2))

    def test_consecutive_blanks_and_word_already_in_stem(self) -> None:
        # they 同时出现在题干和候选词里，按位置映射即可避免歧义。
        question = make_question(
            "3. The ____ aimed to ____ disconnects between how healthily ____ ____ ____ eat and how they ____ do.",
            ["actually", "identify", "study", "Americans", "think", "they"],
        )
        value = {"answers": ["study", "identify", "Americans", "think", "they", "actually"]}
        solution = OllamaClient._map_answers(value, question)
        self.assertEqual(solution.order, (2, 1, 3, 4, 5, 0))
        self.assertIn("Americans think they eat", solution.completed)

    def test_word_not_in_candidates_is_rejected(self) -> None:
        question = make_question(
            "The ____ aimed to ____ disconnects between how healthily ____ ____ ____ eat and how they ____ do.",
            ["actually", "identify", "study", "Americans", "think", "they"],
        )
        value = {"answers": ["study", "identify", "Americans", "eat", "they", "actually"]}
        with self.assertRaises(ValueError):
            OllamaClient._map_answers(value, question)

    def test_duplicate_word_is_rejected(self) -> None:
        question = make_question("____ ____.", ["a", "b"])
        with self.assertRaises(ValueError):
            OllamaClient._map_answers({"answers": ["a", "a"]}, question)


if __name__ == "__main__":
    unittest.main()
