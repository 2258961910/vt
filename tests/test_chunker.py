"""VAD 分块规划的单测（纯标准库，不需要 torch/numpy）。"""

from __future__ import annotations

import unittest

from vt.chunker import build_chunks, merge_regions, speech_stats


class MergeRegionsTest(unittest.TestCase):
    def test_merges_close_spans(self):
        spans = [(1.0, 2.0), (2.2, 3.0), (5.0, 6.0)]
        self.assertEqual(merge_regions(spans, 0.3), [(1.0, 3.0), (5.0, 6.0)])

    def test_keeps_real_pauses(self):
        spans = [(1.0, 2.0), (3.0, 4.0)]
        self.assertEqual(merge_regions(spans, 0.3), [(1.0, 2.0), (3.0, 4.0)])

    def test_unsorted_input_is_sorted(self):
        self.assertEqual(merge_regions([(5.0, 6.0), (1.0, 2.0)], 0.3),
                         [(1.0, 2.0), (5.0, 6.0)])


class BuildChunksTest(unittest.TestCase):
    def test_accumulates_short_sentences_into_one_chunk(self):
        """句间 0.9 秒的停顿不该切开，否则每块只有 1~2 秒，模型容易幻觉。"""
        spans = merge_regions([(0.0, 2.0), (2.9, 4.5), (5.4, 7.8), (8.7, 11.0)], 0.35)
        chunks = build_chunks(spans, max_sec=25, target=12, hard_gap=1.8, min_sec=0.6)
        self.assertEqual(len(chunks), 1)
        self.assertAlmostEqual(chunks[0][0], 0.0)
        self.assertAlmostEqual(chunks[0][1], 11.0)

    def test_long_silence_splits(self):
        spans = merge_regions([(0.0, 4.0), (14.0, 18.0)], 0.35)
        chunks = build_chunks(spans, max_sec=25, target=12, hard_gap=1.8)
        self.assertEqual(chunks, [(0.0, 4.0), (14.0, 18.0)])

    def test_cuts_once_target_reached_at_a_pause(self):
        spans = [(0.0, 7.0), (7.4, 14.0), (14.4, 20.0)]
        chunks = build_chunks(spans, max_sec=25, target=12, hard_gap=1.8)
        self.assertEqual(len(chunks), 2)
        self.assertAlmostEqual(chunks[0][1], 14.0)

    def test_never_exceeds_max_chunk(self):
        spans = [(0.0, 100.0)]
        chunks = build_chunks(spans, max_sec=25, target=12, hard_gap=1.8)
        self.assertGreater(len(chunks), 1)
        for s, e in chunks:
            self.assertLessEqual(e - s, 25.0 + 1e-6)
        self.assertAlmostEqual(chunks[0][0], 0.0)
        self.assertAlmostEqual(chunks[-1][1], 100.0)

    def test_quiet_callback_moves_cut_point(self):
        """有能量回调时切点应跟随回调返回值，且不越界。"""
        calls = []

        def quiet(lo, hi, target):
            calls.append((lo, hi, target))
            return target - 1.0

        chunks = build_chunks([(0.0, 60.0)], max_sec=25, target=12, quiet=quiet)
        self.assertTrue(calls)
        self.assertLess(chunks[0][1], 25.0)
        for s, e in chunks:
            self.assertLessEqual(e - s, 25.0 + 1e-6)

    def test_bad_cut_point_falls_back(self):
        """回调返回无效值（切在起点）时必须退回硬切，不能死循环。"""
        chunks = build_chunks([(0.0, 60.0)], max_sec=25, quiet=lambda lo, hi, t: lo)
        self.assertGreater(len(chunks), 1)

    def test_short_fragments_are_dropped(self):
        chunks = build_chunks([(0.0, 0.2), (5.0, 6.0)], min_sec=0.6)
        self.assertEqual(chunks, [(5.0, 6.0)])

    def test_empty_input(self):
        self.assertEqual(build_chunks([]), [])


class SpeechStatsTest(unittest.TestCase):
    def test_ratio(self):
        stats = speech_stats([(0.0, 10.0), (20.0, 30.0)], 100.0)
        self.assertEqual(stats["regions"], 2)
        self.assertAlmostEqual(stats["speech_sec"], 20.0)
        self.assertAlmostEqual(stats["speech_ratio"], 0.2)


if __name__ == "__main__":
    unittest.main()
