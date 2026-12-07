"""Unit tests for report_chart_helper.py (Obsidian PNG chart generation & optimization)."""

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from PIL import Image

PROJECT_ROOT = Path(__file__).resolve().parents[1]
HELPER_PATH = (
    PROJECT_ROOT
    / ".agents"
    / "skills"
    / "pkm_manager"
    / "scripts"
    / "report_chart_helper.py"
)
CIO_RENDERER_PATH = Path(
    r"c:\Users\infomax\Documents\my_asset_js\.agents\skills\portfolio_cio\scripts\chart_renderer.py"
)


class TestReportChartHelper(unittest.TestCase):
    """Verify institutional chart rendering, Korean fonts, naming, size budget, and CIO JSON ingestion."""

    def setUp(self):
        self.assertTrue(HELPER_PATH.exists(), f"Missing helper at {HELPER_PATH}")

    def test_render_cio_envelope_and_spec_types(self):
        """Render bar+line, pie/donut, waterfall, heatmap, and line charts to a temporary vault."""
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            vault = tmp / "My-Wiki"
            (vault / "900. config" / "910. Attached").mkdir(parents=True)

            # 1) Mock portfolio-cio JSON envelope (bar+line + donut)
            cio_json = tmp / "mock_overview.json"
            cio_json.write_text(
                json.dumps(
                    {
                        "command": "overview",
                        "meta": {"as_of_date": "2026-12-02"},
                        "charts": [
                            {
                                "id": "major7_vs_taa",
                                "type": "bar",
                                "title": "7대 전략 자산군 평잔·현재 비중 vs TAA 목표(%)",
                                "x_axis": ["해외주식", "국내주식", "실물자산", "인컴자산", "만기채", "시장채", "현금성"],
                                "series": [
                                    {"name": "연중 평잔(%)", "type": "bar", "data": [37.9, 21.3, 15.9, 6.0, 9.1, 1.2, 8.7]},
                                    {"name": "현재 비중(%)", "type": "bar", "data": [44.4, 21.0, 18.9, 6.1, 3.1, 1.6, 5.0]},
                                    {"name": "TAA 목표(%)", "type": "bar", "data": [45.5, 19.5, 5.8, 3.2, 17.0, 3.0, 6.0]},
                                    {"name": "SAA 목표(%)", "type": "line", "data": [45.5, 19.5, 8.5, 4.6, 17.4, 2.6, 2.0]},
                                ],
                            },
                            {
                                "id": "lookthrough_fx_pie",
                                "type": "pie",
                                "title": "실질 통화 노출 비중(%)",
                                "x_axis": ["KRW", "USD", "JPY"],
                                "series": [
                                    {
                                        "name": "실질통화",
                                        "type": "pie",
                                        "data": [
                                            {"name": "KRW(원화)", "value": 240000000},
                                            {"name": "USD(달러)", "value": 220000000},
                                            {"name": "JPY(엔화)", "value": 46000000},
                                        ],
                                    }
                                ],
                            },
                        ],
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            res = subprocess.run(
                [
                    sys.executable,
                    str(HELPER_PATH),
                    "--from-cio-json",
                    str(cio_json),
                    "--vault",
                    str(vault),
                    "--topic",
                    "분기_포트폴리오_건강검진",
                    "--prefix",
                    "분기검진",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res.returncode, 0, f"CLI failed: {res.stderr}\n{res.stdout}")
            manifest = json.loads(res.stdout)
            self.assertEqual(manifest["count"], 2)

            for item in manifest["charts"]:
                img_path = Path(item["path"])
                self.assertTrue(img_path.exists())
                self.assertIn("분기_포트폴리오_건강검진_2026-12-02", str(img_path.parent))
                self.assertTrue(item["filename"].startswith("분기검진_0"))
                self.assertLessEqual(item["size_kb"], 500.0)
                self.assertIn(f"![[{item['filename']}]]", item["embed_md"])
                self.assertIn("*▲ [차트 ", item["embed_md"])
                with Image.open(img_path) as im:
                    self.assertGreater(im.width, 600)
                    self.assertGreater(im.height, 300)
                    # Verify opaque white corner pixel (non-transparent for Obsidian dark mode safety)
                    rgb = im.convert("RGB")
                    self.assertEqual(rgb.getpixel((2, 2)), (255, 255, 255))

            # 2) Custom declarative specs: waterfall + heatmap
            spec_json = tmp / "custom_spec.json"
            spec_json.write_text(
                json.dumps(
                    {
                        "charts": [
                            {
                                "id": "손익귀인_워터폴",
                                "type": "waterfall",
                                "title": "KRX 금현물 손실 3요인 귀인 (만원)",
                                "subtitle": "국제금가·원화강세·김프 소멸 분해",
                                "x_axis": ["국제금가", "원화강세", "김프소멸", "합계"],
                                "series": [{"name": "귀인", "data": [-1423, -607, -154, -2184]}],
                                "is_total": [False, False, False, True],
                                "y_label": "손익 (만원)",
                                "source": "출처: 단위 테스트 픽스처",
                            },
                            {
                                "id": "민감도_히트맵",
                                "type": "heatmap",
                                "title": "환율 × 국제금가 손익 민감도 (%)",
                                "x_axis": ["1,300원", "1,350원", "1,400원"],
                                "y_axis": ["$3,600", "$4,200", "$4,800"],
                                "matrix": [[-30.1, -27.4, -24.7], [-18.5, -15.3, -12.2], [-6.8, -3.2, 0.4]],
                                "value_fmt": "{:+.1f}%",
                                "y_label": "수익률 (%)",
                            },
                        ]
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
            res2 = subprocess.run(
                [
                    sys.executable,
                    str(HELPER_PATH),
                    "--spec",
                    str(spec_json),
                    "--vault",
                    str(vault),
                    "--topic",
                    "귀금속_분석",
                    "--prefix",
                    "금투자",
                    "--date",
                    "2026-12-02",
                    "--start-index",
                    "3",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            self.assertEqual(res2.returncode, 0, f"Spec CLI failed: {res2.stderr}\n{res2.stdout}")
            m2 = json.loads(res2.stdout)
            self.assertEqual(m2["count"], 2)
            self.assertEqual(m2["charts"][0]["filename"], "금투자_03_손익귀인_워터폴.png")
            self.assertEqual(m2["charts"][1]["filename"], "금투자_04_민감도_히트맵.png")

            # 3) Cross-check portfolio_cio chart_renderer.py if co-located
            if CIO_RENDERER_PATH.exists():
                res3 = subprocess.run(
                    [
                        sys.executable,
                        str(CIO_RENDERER_PATH),
                        "--from-cio-json",
                        str(cio_json),
                        "--vault",
                        str(vault),
                        "--topic",
                        "CIO_연동검증",
                        "--prefix",
                        "CIO",
                        "--chart-ids",
                        "major7_vs_taa",
                    ],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    check=False,
                )
                self.assertEqual(res3.returncode, 0, f"CIO renderer failed: {res3.stderr}\n{res3.stdout}")
                m3 = json.loads(res3.stdout)
                self.assertEqual(m3["count"], 1)
                self.assertTrue(Path(m3["charts"][0]["path"]).exists())


if __name__ == "__main__":
    unittest.main()
