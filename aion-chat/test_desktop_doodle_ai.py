import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import desktop_doodle_ai


class DesktopDoodleAiTests(unittest.TestCase):
    def test_sanitize_doodle_color_rejects_chroma_and_brightens_dark(self):
        self.assertEqual(desktop_doodle_ai.sanitize_doodle_color("#010203", "#4CE09B"), "#4CE09B")
        self.assertEqual(desktop_doodle_ai.sanitize_doodle_color("#0a0a0a", "#4CE09B"), "#E2E8F0")
        self.assertEqual(desktop_doodle_ai.sanitize_doodle_color("#f8a", "#4CE09B"), "#FF88AA")

        bright = desktop_doodle_ai.sanitize_doodle_color("#102040", "#4CE09B")
        r, g, b = int(bright[1:3], 16), int(bright[3:5], 16), int(bright[5:7], 16)
        lum = 0.299 * r + 0.587 * g + 0.114 * b
        self.assertGreaterEqual(lum, 120.0)

    def test_compile_freehand_strokes_primitives_and_aspect_fit(self):
        raw = [
            {"type": "ellipse", "cx": 40, "cy": 50, "rx": 30, "ry": 15, "color": "#FFD166", "width": 8},
            {"type": "arc", "cx": 40, "cy": 52, "rx": 14, "ry": 8, "start": 10, "end": 170, "color": "#4CE09B", "width": 7},
            {"type": "dot", "x": 30, "y": 46, "color": "#010203", "width": 10},
            {"points": [[10, 50], [70, 50], [40, 20]], "color": "#FF8FAB", "width": 9, "closed": True, "smooth": False},
            {"type": "bad_empty"},
            "not_a_stroke",
        ]
        compiled = desktop_doodle_ai.compile_freehand_strokes(raw, default_color="#62B0FF", wobble_seed=7)
        self.assertEqual(len(compiled), 4)
        # Ellipse closed with 25 points
        self.assertEqual(len(compiled[0]["points"]), 25)
        self.assertEqual(compiled[0]["points"][0], compiled[0]["points"][-1])
        # Dot has smooth=False and rejects chroma key
        self.assertFalse(compiled[2]["smooth"])
        self.assertEqual(compiled[2]["color"], "#62B0FF")
        # Closed polyline closes back to start and respects smooth=False
        self.assertEqual(compiled[3]["points"][0], compiled[3]["points"][-1])
        self.assertFalse(compiled[3]["smooth"])

        # Uniform bounding box centered at 0.5 within [0.02, 0.98]
        xs = [p[0] for st in compiled for p in st["points"]]
        ys = [p[1] for st in compiled for p in st["points"]]
        self.assertAlmostEqual(min(xs), 0.08, delta=0.02)
        self.assertAlmostEqual(max(xs), 0.92, delta=0.02)
        self.assertAlmostEqual((min(ys) + max(ys)) / 2.0, 0.5, delta=0.02)

    def test_generate_freehand_doodle_llm_and_fallback(self):
        async def _run():
            async def _good_llm(_prompt: str):
                return json.dumps({
                    "title": "小草莓",
                    "strokes": [
                        {"type": "ellipse", "cx": 50, "cy": 55, "rx": 22, "ry": 26, "color": "#FF6B8B", "width": 9},
                        {"type": "dot", "x": 44, "y": 50, "color": "#FFD166", "width": 8},
                        {"type": "dot", "x": 56, "y": 56, "color": "#FFD166", "width": 8},
                        {"points": [[36, 32], [50, 22], [64, 32]], "color": "#4CE09B", "width": 8, "smooth": True},
                    ],
                }, ensure_ascii=False)

            res = await desktop_doodle_ai.generate_freehand_doodle(
                subject="一颗小草莓",
                actor="aion",
                call_llm_fn=_good_llm,
            )
            self.assertEqual(res["source"], "llm")
            self.assertEqual(res["title"], "小草莓")
            self.assertEqual(len(res["strokes"]), 4)

            # Fallback on bad output picks procedural varied sketch (not heart)
            async def _bad_llm(_prompt: str):
                raise RuntimeError("boom")

            fb = await desktop_doodle_ai.generate_freehand_doodle(
                subject="一只戴墨镜的企鹅",
                actor="connor",
                call_llm_fn=_bad_llm,
            )
            self.assertEqual(fb["source"], "fallback")
            self.assertGreaterEqual(len(fb["strokes"]), 5)
            self.assertEqual(fb["title"], "一只戴墨镜的企鹅")

            # Legacy canonical alias falls back to preset strokes
            presets = {"clock": [[[0.2, 0.2], [0.8, 0.2], [0.8, 0.8], [0.2, 0.8], [0.2, 0.2]], [[0.5, 0.5], [0.5, 0.3]]]}
            fb_preset = await desktop_doodle_ai.generate_freehand_doodle(
                subject="clock",
                actor="aion",
                canonical_shape="clock",
                preset_shapes=presets,
                call_llm_fn=_bad_llm,
            )
            self.assertEqual(fb_preset["source"], "fallback")
            self.assertEqual(len(fb_preset["strokes"]), 2)

        asyncio.run(_run())

    def test_actor_model_is_primary_and_sentinel_is_fallback(self):
        async def _run():
            valid_json = json.dumps({
                "title": "热可可",
                "strokes": [
                    {"points": [[20, 40], [20, 80], [70, 80], [70, 40]], "color": "#FFF3D6", "width": 8, "closed": True},
                    {"type": "arc", "cx": 70, "cy": 60, "rx": 10, "ry": 12, "start": -90, "end": 90, "color": "#4CE09B", "width": 7},
                ],
            }, ensure_ascii=False)

            mock_actor = AsyncMock(return_value=valid_json)
            mock_sentinel = AsyncMock(return_value=valid_json)
            with patch("desktop_doodle_ai._call_actor_doodle_llm", mock_actor), \
                 patch("desktop_doodle_ai._call_sentinel_doodle_llm", mock_sentinel):
                res = await desktop_doodle_ai.generate_freehand_doodle(subject="热可可", actor="aion")
            self.assertEqual(res["source"], "actor_llm")
            self.assertEqual(res["title"], "热可可")
            mock_actor.assert_awaited_once()
            mock_sentinel.assert_not_awaited()

            # Actor failure falls back to sentinel
            mock_actor_fail = AsyncMock(side_effect=RuntimeError("actor down"))
            mock_sentinel_ok = AsyncMock(return_value=valid_json)
            with patch("desktop_doodle_ai._call_actor_doodle_llm", mock_actor_fail), \
                 patch("desktop_doodle_ai._call_sentinel_doodle_llm", mock_sentinel_ok):
                res_fb = await desktop_doodle_ai.generate_freehand_doodle(subject="热可可", actor="connor")
            self.assertEqual(res_fb["source"], "sentinel_llm")
            mock_actor_fail.assert_awaited_once()
            mock_sentinel_ok.assert_awaited_once()

        asyncio.run(_run())

    def test_sentinel_doodle_llm_uses_non_blocking_codex_sentinel(self):
        async def _run():
            mock_sentinel = AsyncMock(return_value='{"title":"测试","strokes":[]}')
            with patch(
                "config.get_sentinel_config",
                return_value={"ready": True, "provider": "codex", "model": "gpt-6-luna"},
            ), patch("ai_providers.call_codex_sentinel", mock_sentinel):
                raw = await desktop_doodle_ai._call_sentinel_doodle_llm("画个杯子")
            self.assertEqual(raw, '{"title":"测试","strokes":[]}')
            mock_sentinel.assert_awaited_once()
            kwargs = mock_sentinel.call_args.kwargs
            self.assertIs(kwargs.get("use_chat_slot"), False)
            self.assertGreaterEqual(kwargs.get("timeout", 0), 30)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
