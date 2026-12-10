import argparse
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))

from phone_cloze_agent import Bounds, Hierarchy, UiNode
from phone_cloze_campaign import (
    CampaignProgress,
    outer_page_kind,
    parse_completed_rounds,
    parse_set_numbers,
    visible_tasks,
)


def node(key, text, left, top, right, bottom, *, clickable=False):
    return UiNode(
        key=key,
        parent=None,
        order=key,
        text=text,
        class_name="android.widget.TextView",
        clickable=clickable,
        visible=True,
        bounds=Bounds(left, top, right, bottom),
        package="com.tencent.mm",
    )


class CampaignParsingTests(unittest.TestCase):
    def test_split_round_label_and_number(self):
        hierarchy = Hierarchy([
            node(1, "累计完成轮次：", 210, 1564, 581, 1634),
            node(2, "2", 595, 1557, 640, 1627),
            node(3, "98%", 630, 658, 885, 777),
        ], "com.tencent.mm")
        self.assertEqual(parse_completed_rounds(hierarchy), 2)

    def test_combined_round_text(self):
        hierarchy = Hierarchy([node(1, "累计完成轮次：3", 210, 1564, 700, 1634)])
        self.assertEqual(parse_completed_rounds(hierarchy), 3)

    def test_visible_task_numbers(self):
        hierarchy = Hierarchy([
            node(1, "11-2026年秋季全国高校大学英语听力学习大赛", 126, 1358, 829, 1442),
            node(2, "12-2026年秋季全国高校大学英语听力学习大赛", 126, 1855, 829, 1932),
            node(3, "15/15", 126, 658, 381, 777),
        ])
        self.assertEqual(sorted(visible_tasks(hierarchy)), [11, 12])

    def test_detail_wins_over_cached_home_tasks(self):
        hierarchy = Hierarchy([
            node(1, "11-2026年秋季全国高校大学英语听力学习大赛", 126, 1358, 829, 1442),
            node(2, "强化练习", 490, 2499, 1207, 2684, clickable=True),
        ], "com.tencent.mm")
        self.assertEqual(outer_page_kind(hierarchy), "detail")

    def test_home_with_tasks(self):
        hierarchy = Hierarchy([
            node(1, "1-2026年秋季全国高校大学英语听力学习大赛", 126, 1358, 829, 1442),
        ], "com.tencent.mm")
        self.assertEqual(outer_page_kind(hierarchy), "home")


class CampaignConfigurationTests(unittest.TestCase):
    def test_set_ranges(self):
        self.assertEqual(parse_set_numbers("1-3,7,9-10"), [1, 2, 3, 7, 9, 10])

    def test_invalid_range(self):
        with self.assertRaises(argparse.ArgumentTypeError):
            parse_set_numbers("5-2")

    def test_progress_is_persistent_and_atomic(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "progress.json"
            progress = CampaignProgress(path)
            progress.set_current(4)
            progress.record_rounds(4, 3, 3)
            progress.set_current(None)
            loaded = CampaignProgress(path)
            self.assertTrue(loaded.is_complete(4, 3))
            self.assertEqual(loaded.rounds(4), 3)
            self.assertIsNone(loaded.data["current_set"])
            self.assertFalse(path.with_suffix(".json.tmp").exists())


if __name__ == "__main__":
    unittest.main()
