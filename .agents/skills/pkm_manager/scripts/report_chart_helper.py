#!/usr/bin/env python
"""Institutional Research Chart Helper & Obsidian PNG Renderer for My-PKM / portfolio-cio.

Provides a unified publication-grade Matplotlib theme, Korean font auto-configuration,
Obsidian attachment path & naming helpers, PNG size optimization (target <= 500 KB
for 4-device Google Drive sync), and declarative JSON / portfolio-cio `charts[]`
rendering into `My-Wiki/900. config/910. Attached/<topic_slug>_<YYYY-MM-DD>/`.

Usage (CLI):
    # 1) Render charts from one or more portfolio-cio CLI JSON envelopes
    python report_chart_helper.py --from-cio-json scratch/overview.json scratch/perf.json \\
        --vault ./My-Wiki --topic 포트폴리오_분기점검 --prefix 분기점검 --date 2026-12-02

    # 2) Render custom declarative chart spec JSON (single object or {"charts": [...]})
    python report_chart_helper.py --spec scratch/chart_spec.json \\
        --vault ./My-Wiki --topic 금투자_분석 --prefix 금투자 --date 2026-12-02

Usage (Python Library for bespoke multi-panel figures):
    import report_chart_helper as rch

    rch.apply_style()
    fig, ax = plt.subplots(figsize=(11, 5.5))
    ...
    rch.add_header_footer(fig, title="...", subtitle="...", source="...")
    out_dir = rch.resolve_attachment_dir("./My-Wiki", "귀금속_금투자_분석", "2026-12-02")
    fname = rch.build_chart_filename("금투자", 1, "금값추이_환율_매매타점")
    meta = rch.save_chart(fig, out_dir / fname)
    print(rch.format_obsidian_embed(fname, 1, "차트 설명 캡션"))
"""

from __future__ import annotations

import argparse
from datetime import date as date_cls
import json
import math
import os
from pathlib import Path
import re
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

# Ensure UTF-8 streams on Windows console
if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass
if hasattr(sys.stderr, "reconfigure"):
    try:
        sys.stderr.reconfigure(encoding="utf-8")
    except Exception:
        pass

import matplotlib

matplotlib.use("Agg")
import matplotlib.font_manager as fm
import matplotlib.pyplot as plt
import matplotlib.ticker as mticker
import numpy as np
from PIL import Image

# Institutional Research Color Palette (high contrast on opaque white canvas)
PALETTE: Dict[str, str] = {
    "navy": "#1E3A5F",
    "amber": "#D97706",
    "blue": "#2563EB",
    "emerald": "#059669",
    "red": "#DC2626",
    "purple": "#7C3AED",
    "teal": "#0D9488",
    "slate": "#64748B",
    "coral": "#EA580C",
    "indigo": "#4338CA",
    "text_primary": "#0F172A",
    "text_secondary": "#475569",
    "text_muted": "#64748B",
    "grid": "#E2E8F0",
    "spine": "#CBD5E1",
    "axes_bg": "#FAFBFD",
    "fig_bg": "#FFFFFF",
}

SERIES_COLORS: List[str] = [
    PALETTE["navy"],
    PALETTE["amber"],
    PALETTE["blue"],
    PALETTE["emerald"],
    PALETTE["red"],
    PALETTE["purple"],
    PALETTE["teal"],
    PALETTE["coral"],
    PALETTE["slate"],
    PALETTE["indigo"],
]

KOREAN_FONT_CANDIDATES: List[str] = [
    "Malgun Gothic",
    "Noto Sans KR",
    "NanumGothic",
    "NanumBarunGothic",
    "AppleGothic",
    "Pretendard",
    "Gulim",
    "DejaVu Sans",
]

_ACTIVE_FONT: Optional[str] = None


def detect_korean_font() -> str:
    """Select the crispest available Korean-capable font on the current OS."""
    global _ACTIVE_FONT
    if _ACTIVE_FONT is not None:
        return _ACTIVE_FONT
    installed = {f.name for f in fm.fontManager.ttflist}
    for candidate in KOREAN_FONT_CANDIDATES:
        if candidate in installed:
            _ACTIVE_FONT = candidate
            return candidate
    _ACTIVE_FONT = "DejaVu Sans"
    return _ACTIVE_FONT


def apply_style(base_font_size: float = 10.0) -> str:
    """Apply standardized institutional research Matplotlib styling."""
    font_name = detect_korean_font()
    plt.rcParams.update(
        {
            "font.family": "sans-serif",
            "font.sans-serif": [font_name, "DejaVu Sans"],
            "axes.unicode_minus": False,
            "font.size": base_font_size,
            "axes.titlesize": base_font_size + 2.0,
            "axes.titleweight": "bold",
            "axes.labelsize": base_font_size,
            "axes.labelcolor": PALETTE["text_primary"],
            "axes.edgecolor": PALETTE["spine"],
            "axes.linewidth": 0.9,
            "axes.facecolor": PALETTE["axes_bg"],
            "axes.grid": True,
            "axes.axisbelow": True,
            "grid.color": PALETTE["grid"],
            "grid.linestyle": "--",
            "grid.linewidth": 0.7,
            "grid.alpha": 0.85,
            "xtick.color": PALETTE["text_secondary"],
            "ytick.color": PALETTE["text_secondary"],
            "xtick.labelsize": base_font_size - 0.8,
            "ytick.labelsize": base_font_size - 0.8,
            "figure.facecolor": PALETTE["fig_bg"],
            "savefig.facecolor": PALETTE["fig_bg"],
            "savefig.edgecolor": PALETTE["fig_bg"],
            "legend.frameon": True,
            "legend.facecolor": "#FFFFFF",
            "legend.edgecolor": PALETTE["grid"],
            "legend.framealpha": 0.95,
            "legend.fontsize": base_font_size - 1.0,
        }
    )
    return font_name


def style_axes(ax: plt.Axes, hide_top: bool = True, hide_right: bool = True, grid_axis: str = "y") -> None:
    """Apply clean institutional spine and grid polish to an Axes."""
    if hide_top:
        ax.spines["top"].set_visible(False)
    if hide_right:
        ax.spines["right"].set_visible(False)
    ax.spines["left"].set_color(PALETTE["spine"])
    ax.spines["bottom"].set_color(PALETTE["spine"])
    ax.grid(False)
    if grid_axis in ("x", "y", "both"):
        ax.grid(True, axis=grid_axis, linestyle="--", linewidth=0.7, color=PALETTE["grid"], alpha=0.85)
    ax.set_axisbelow(True)


def add_header_footer(
    fig: plt.Figure,
    title: str,
    subtitle: str = "",
    source: str = "",
    title_x: float = 0.02,
    top_margin: Optional[float] = None,
    bottom_margin: Optional[float] = None,
) -> None:
    """Add crisp left-aligned institutional title, subtitle, and source footer."""
    has_sub = bool(subtitle and subtitle.strip())
    has_src = bool(source and source.strip())

    if top_margin is None:
        top_margin = 0.85 if has_sub else 0.90
    if bottom_margin is None:
        bottom_margin = 0.11 if has_src else 0.08

    fig.subplots_adjust(top=top_margin, bottom=bottom_margin)

    fig.text(
        title_x,
        0.965,
        title.strip(),
        fontsize=14.0,
        fontweight="bold",
        color=PALETTE["text_primary"],
        ha="left",
        va="top",
    )
    if has_sub:
        fig.text(
            title_x,
            0.915,
            subtitle.strip(),
            fontsize=9.8,
            color=PALETTE["text_secondary"],
            ha="left",
            va="top",
        )
    if has_src:
        fig.text(
            title_x,
            0.012,
            source.strip(),
            fontsize=8.3,
            color=PALETTE["text_muted"],
            ha="left",
            va="bottom",
        )


def resolve_vault_root(vault_path: Optional[str | Path] = None) -> Path:
    """Locate the My-Wiki vault directory across My-PKM, my_asset_js, and Google Drive."""
    candidates: List[Optional[Path]] = [
        Path(vault_path) if vault_path else None,
        Path(os.environ["MY_WIKI_PATH"]) if os.environ.get("MY_WIKI_PATH") else None,
        Path("./My-Wiki"),
        Path(r"c:\Users\infomax\Documents\My-PKM\My-Wiki"),
        Path(r"G:\내 드라이브\My-Wiki"),
        Path(r"G:\My Drive\My-Wiki"),
    ]
    for p in candidates:
        if p and p.exists() and p.is_dir():
            return p.resolve()
    if vault_path:
        return Path(vault_path).resolve()
    raise FileNotFoundError(
        "My-Wiki vault directory not found. Pass --vault explicitly or set MY_WIKI_PATH."
    )


def sanitize_token(text: str, max_len: int = 48) -> str:
    """Sanitize Korean/English slug or filename segment for Windows + Obsidian safety."""
    cleaned = re.sub(r'[\\/:*?"<>|\[\]#^%]+', "_", str(text).strip())
    cleaned = re.sub(r"[\s·•]+", "_", cleaned)
    cleaned = re.sub(r"_+", "_", cleaned).strip("._ ")
    if not cleaned:
        cleaned = "chart"
    if len(cleaned) > max_len:
        cleaned = cleaned[:max_len].rstrip("._ ")
    return cleaned


def resolve_attachment_dir(
    vault_root: str | Path,
    topic_slug: str,
    report_date: Optional[str] = None,
    create: bool = True,
) -> Path:
    """Resolve `My-Wiki/900. config/910. Attached/<topic_slug>_<YYYY-MM-DD>/`."""
    vault = Path(vault_root).resolve()
    date_str = (report_date or date_cls.today().isoformat()).strip()
    slug_clean = sanitize_token(topic_slug, max_len=56)

    if re.search(r"\d{4}-\d{2}-\d{2}$", slug_clean):
        folder_name = slug_clean
    else:
        folder_name = f"{slug_clean}_{date_str}"

    # Match existing case on disk (`900. config` vs `900. Config`)
    config_dir = vault / "900. config"
    if not config_dir.exists() and (vault / "900. Config").exists():
        config_dir = vault / "900. Config"

    target_dir = config_dir / "910. Attached" / folder_name
    if create:
        target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def build_chart_filename(prefix: str, index: int, short_title: str) -> str:
    """Build globally unique Obsidian chart filename: `<prefix>_<NN>_<short_title>.png`."""
    p_clean = sanitize_token(prefix, max_len=24)
    t_clean = sanitize_token(short_title, max_len=44)
    return f"{p_clean}_{index:02d}_{t_clean}.png"


def format_obsidian_embed(filename: str, index: int, caption: str) -> str:
    """Format standardized Obsidian image embed + italicized chart caption."""
    fname = Path(filename).name
    cap = caption.strip()
    return f"![[{fname}]]\n*▲ [차트 {index}] {cap}*"


def _optimize_png(path: Path, max_kb: int = 500) -> Tuple[float, Tuple[int, int], bool]:
    """Optimize PNG in-place; quantize to 256 adaptive colors if above max_kb."""
    quantized = False
    with Image.open(path) as img:
        size_wh = img.size
        rgb = img.convert("RGB")
        rgb.save(path, format="PNG", optimize=True, compress_level=9)

    size_kb = path.stat().st_size / 1024.0
    if size_kb > max_kb:
        with Image.open(path) as img:
            rgb = img.convert("RGB")
            pal = rgb.quantize(colors=256, method=Image.Quantize.FASTOCTREE, dither=Image.Dither.NONE)
            pal.save(path, format="PNG", optimize=True, compress_level=9)
            size_wh = pal.size
            quantized = True
        size_kb = path.stat().st_size / 1024.0

    return round(size_kb, 1), size_wh, quantized


def save_chart(
    fig: plt.Figure,
    output_path: str | Path,
    dpi: int = 190,
    max_kb: int = 500,
    optimize: bool = True,
    close: bool = True,
) -> Dict[str, Any]:
    """Save figure as opaque white PNG with DriveSync size optimization (<= max_kb target)."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    dpi_used = dpi
    fig.savefig(
        out,
        dpi=dpi_used,
        facecolor=PALETTE["fig_bg"],
        edgecolor=PALETTE["fig_bg"],
        transparent=False,
        bbox_inches="tight",
        pad_inches=0.22,
    )

    quantized = False
    if optimize:
        size_kb, (w, h), quantized = _optimize_png(out, max_kb=max_kb)
        if size_kb > max_kb and dpi_used > 155:
            dpi_used = 155
            fig.savefig(
                out,
                dpi=dpi_used,
                facecolor=PALETTE["fig_bg"],
                edgecolor=PALETTE["fig_bg"],
                transparent=False,
                bbox_inches="tight",
                pad_inches=0.20,
            )
            size_kb, (w, h), quantized = _optimize_png(out, max_kb=max_kb)
    else:
        with Image.open(out) as img:
            w, h = img.size
        size_kb = round(out.stat().st_size / 1024.0, 1)

    if close:
        plt.close(fig)

    return {
        "path": str(out.resolve()),
        "filename": out.name,
        "size_kb": size_kb,
        "width": w,
        "height": h,
        "dpi_used": dpi_used,
        "quantized": quantized,
        "within_budget": size_kb <= max_kb,
    }


def _to_float_array(values: Sequence[Any]) -> np.ndarray:
    arr: List[float] = []
    for v in values:
        if v is None:
            arr.append(np.nan)
        elif isinstance(v, dict) and "value" in v:
            try:
                arr.append(float(v["value"]))
            except (TypeError, ValueError):
                arr.append(np.nan)
        else:
            try:
                arr.append(float(v))
            except (TypeError, ValueError):
                arr.append(np.nan)
    return np.array(arr, dtype=float)


def _format_num(val: float, fmt: str = "") -> str:
    if math.isnan(val) or math.isinf(val):
        return ""
    if fmt:
        try:
            return fmt.format(val)
        except Exception:
            pass
    if abs(val) >= 1000:
        return f"{val:,.0f}"
    if abs(val) >= 100:
        return f"{val:,.1f}"
    return f"{val:.1f}"


def _apply_ref_lines(ax: plt.Axes, ref_lines: Optional[List[Dict[str, Any]]], axis: str = "y") -> None:
    if not ref_lines:
        return
    for rl in ref_lines:
        val = rl.get("value")
        if val is None:
            continue
        color = rl.get("color", PALETTE["red"])
        ls = rl.get("linestyle", "--")
        lw = float(rl.get("linewidth", 1.1))
        label = rl.get("label", "")
        if axis == "y":
            ax.axhline(float(val), color=color, linestyle=ls, linewidth=lw, alpha=0.85, label=label or None)
        else:
            ax.axvline(float(val), color=color, linestyle=ls, linewidth=lw, alpha=0.85, label=label or None)


def _thin_x_ticks(ax: plt.Axes, labels: Sequence[str], max_ticks: int = 10, rotation: int = 0) -> None:
    n = len(labels)
    if n == 0:
        return
    if n <= max_ticks:
        idxs = list(range(n))
    else:
        step = max(1, math.ceil(n / max_ticks))
        idxs = list(range(0, n, step))
        if (n - 1) not in idxs:
            idxs.append(n - 1)
    ax.set_xticks(idxs)
    ax.set_xticklabels([str(labels[i]) for i in idxs], rotation=rotation, ha="right" if rotation else "center")


def render_chart_spec(
    spec: Dict[str, Any],
    output_path: str | Path,
    dpi: int = 190,
    max_kb: int = 500,
) -> Dict[str, Any]:
    """Render a declarative chart spec (or portfolio-cio chart object) to PNG."""
    apply_style()

    chart_type = str(spec.get("type", "bar")).lower().strip()
    title = str(spec.get("title", "분석 차트")).strip()
    subtitle = str(spec.get("subtitle", "")).strip()
    source = str(spec.get("source", "")).strip()
    x_axis = [str(x) for x in (spec.get("x_axis") or [])]
    series = list(spec.get("series") or [])
    y_label = str(spec.get("y_label", "")).strip()
    y2_label = str(spec.get("y2_label", "")).strip()
    x_label = str(spec.get("x_label", "")).strip()
    value_fmt = str(spec.get("value_fmt", "")).strip()
    show_values = bool(spec.get("show_values", True))
    ref_lines = spec.get("ref_lines") or []
    figsize = spec.get("figsize")

    # Auto-upgrade crowded single-series bars with long Korean labels to horizontal bar (barh)
    if (
        chart_type == "bar"
        and len(series) == 1
        and len(x_axis) >= 6
        and max((len(lbl) for lbl in x_axis), default=0) >= 10
    ):
        chart_type = "barh"

    if figsize and len(figsize) == 2:
        fig_w, fig_h = float(figsize[0]), float(figsize[1])
    elif chart_type == "barh":
        fig_w, fig_h = 10.5, max(5.0, min(9.5, 2.2 + 0.45 * max(len(x_axis), 4)))
    elif chart_type in ("pie", "donut"):
        fig_w, fig_h = 9.0, 5.4
    elif chart_type == "heatmap":
        fig_w, fig_h = 9.8, 5.8
    else:
        fig_w, fig_h = 10.8, 5.4

    fig, ax = plt.subplots(figsize=(fig_w, fig_h))
    bottom_margin: Optional[float] = None
    max_x_line_len = max(
        (len(part) for lbl in x_axis for part in (lbl.splitlines() or [""])),
        default=0,
    )
    has_multiline_x = any("\n" in lbl for lbl in x_axis)

    if chart_type in ("line", "dual_line"):
        style_axes(ax, hide_right=(chart_type != "dual_line"), grid_axis="y")
        x_idx = np.arange(len(x_axis))
        ax2 = ax.twinx() if chart_type == "dual_line" else None
        if ax2 is not None:
            ax2.spines["top"].set_visible(False)
            ax2.spines["right"].set_color(PALETTE["spine"])
            ax2.grid(False)

        # Optional shaded band (e.g., fan chart min~max or regime highlight)
        for band in spec.get("bands") or []:
            low = _to_float_array(band.get("low", []))
            high = _to_float_array(band.get("high", []))
            if len(low) == len(x_idx) and len(high) == len(x_idx):
                ax.fill_between(
                    x_idx,
                    low,
                    high,
                    color=band.get("color", PALETTE["blue"]),
                    alpha=float(band.get("alpha", 0.14)),
                    label=band.get("label") or None,
                )

        handles_all, labels_all = [], []
        for idx, s in enumerate(series):
            vals = _to_float_array(s.get("data", []))
            if len(vals) == 0:
                continue
            target_ax = ax2 if (ax2 is not None and s.get("y_axis_index", 0) == 1) else ax
            color = s.get("color") or SERIES_COLORS[idx % len(SERIES_COLORS)]
            ls = s.get("linestyle", "-")
            lw = float(s.get("linewidth", 2.1))
            marker = s.get("marker", "o" if len(vals) <= 15 else None)
            ms = float(s.get("markersize", 4.5))
            line = target_ax.plot(
                np.arange(len(vals)),
                vals,
                color=color,
                linestyle=ls,
                linewidth=lw,
                marker=marker,
                markersize=ms,
                label=s.get("name", f"Series {idx + 1}"),
            )[0]
            handles_all.append(line)
            labels_all.append(s.get("name", f"Series {idx + 1}"))

            # Annotate final non-NaN endpoint for readability
            valid_pos = np.where(~np.isnan(vals))[0]
            if len(valid_pos) > 0 and spec.get("annotate_last", True) and len(series) <= 5:
                last_i = int(valid_pos[-1])
                last_v = float(vals[last_i])
                target_ax.annotate(
                    _format_num(last_v, value_fmt),
                    xy=(last_i, last_v),
                    xytext=(6, 0),
                    textcoords="offset points",
                    fontsize=8.5,
                    fontweight="bold",
                    color=color,
                    va="center",
                )

        _apply_ref_lines(ax, ref_lines, axis="y")
        rotation = 28 if (len(x_axis) > 8 and max_x_line_len >= 7) else 0
        _thin_x_ticks(ax, x_axis, max_ticks=10, rotation=rotation)
        if rotation or has_multiline_x:
            bottom_margin = 0.20 if source else 0.16
        if y_label:
            ax.set_ylabel(y_label)
        if ax2 is not None and y2_label:
            ax2.set_ylabel(y2_label)
        if x_label:
            ax.set_xlabel(x_label)
        if handles_all:
            ax.legend(handles_all, labels_all, loc="upper left", ncol=min(len(labels_all), 4))
        ax.margins(x=0.06, y=0.12)

    elif chart_type in ("bar", "grouped_bar", "bar_line", "stacked_bar"):
        style_axes(ax, grid_axis="y")
        x_idx = np.arange(len(x_axis))
        bar_series = [s for s in series if str(s.get("type", "bar")).lower() != "line"]
        line_series = [s for s in series if str(s.get("type", "bar")).lower() == "line"]

        all_vals = np.concatenate([_to_float_array(s.get("data", [])) for s in series]) if series else np.array([0.0])
        y_span = max(float(np.nanmax(all_vals) - min(0.0, float(np.nanmin(all_vals)))), 1.0)
        line_vals_by_x: Dict[int, List[float]] = {}
        for ls_s in line_series:
            for xi, lv in enumerate(_to_float_array(ls_s.get("data", []))):
                if not math.isnan(lv):
                    line_vals_by_x.setdefault(xi, []).append(float(lv))

        n_bars = max(len(bar_series), 1)
        if chart_type == "stacked_bar":
            pos_bottom = np.zeros(len(x_idx))
            neg_bottom = np.zeros(len(x_idx))
            for idx, s in enumerate(bar_series):
                vals = np.nan_to_num(_to_float_array(s.get("data", [])), nan=0.0)
                color = s.get("color") or SERIES_COLORS[idx % len(SERIES_COLORS)]
                bottoms = np.where(vals >= 0, pos_bottom, neg_bottom)
                ax.bar(x_idx, vals, width=0.58, bottom=bottoms, color=color, alpha=0.92, label=s.get("name", ""))
                pos_bottom = np.where(vals >= 0, pos_bottom + vals, pos_bottom)
                neg_bottom = np.where(vals < 0, neg_bottom + vals, neg_bottom)
        else:
            total_w = 0.74 if n_bars > 1 else 0.54
            bar_w = total_w / n_bars
            for idx, s in enumerate(bar_series):
                vals = _to_float_array(s.get("data", []))
                offset = (idx - (n_bars - 1) / 2.0) * bar_w
                if n_bars == 1 and not s.get("color") and np.nanmin(vals) < 0 < np.nanmax(vals):
                    colors = [PALETTE["emerald"] if v >= 0 else PALETTE["red"] for v in vals]
                else:
                    colors = s.get("color") or SERIES_COLORS[idx % len(SERIES_COLORS)]
                bars = ax.bar(
                    x_idx + offset,
                    np.nan_to_num(vals, nan=0.0),
                    width=bar_w * 0.90,
                    color=colors,
                    alpha=0.92,
                    label=s.get("name", f"Series {idx + 1}"),
                )
                if show_values and len(x_idx) * n_bars <= 28:
                    for xi, (b, v) in enumerate(zip(bars, vals)):
                        if math.isnan(v):
                            continue
                        # Avoid overlapping an overlaid line marker centered near the bar top
                        collides_line = any(abs(v - lv) <= 0.08 * y_span for lv in line_vals_by_x.get(xi, []))
                        if collides_line and abs(v) >= 0.18 * y_span:
                            ax.annotate(
                                _format_num(v, value_fmt),
                                xy=(b.get_x() + b.get_width() / 2.0, v * 0.86),
                                ha="center",
                                va="center",
                                fontsize=7.6,
                                fontweight="bold",
                                color="#FFFFFF",
                            )
                        else:
                            va = "bottom" if v >= 0 else "top"
                            dy = 3 if v >= 0 else -3
                            ax.annotate(
                                _format_num(v, value_fmt),
                                xy=(b.get_x() + b.get_width() / 2.0, v),
                                xytext=(0, dy),
                                textcoords="offset points",
                                ha="center",
                                va=va,
                                fontsize=7.8,
                                color=PALETTE["text_primary"],
                            )

        for l_idx, s in enumerate(line_series):
            vals = _to_float_array(s.get("data", []))
            color = s.get("color") or PALETTE["red"]
            ax.plot(
                x_idx,
                vals,
                color=color,
                linewidth=1.9,
                linestyle=s.get("linestyle", "--"),
                marker="D",
                markersize=4.5,
                label=s.get("name", f"Line {l_idx + 1}"),
                zorder=5,
            )

        # Draw zero line if data spans negative and positive
        if np.nanmin(all_vals) < 0:
            ax.axhline(0, color=PALETTE["text_secondary"], linewidth=0.9, alpha=0.8)

        _apply_ref_lines(ax, ref_lines, axis="y")
        rotation = 22 if (len(x_axis) >= 8 or max_x_line_len >= 10) else 0
        _thin_x_ticks(ax, x_axis, max_ticks=14, rotation=rotation)
        if rotation or has_multiline_x:
            bottom_margin = 0.22 if source else 0.16
        elif source:
            bottom_margin = 0.14
        if y_label:
            ax.set_ylabel(y_label)
        if x_label:
            ax.set_xlabel(x_label)
        if len(series) > 1 or ref_lines:
            ax.legend(loc="upper right", ncol=min(len(series) + len(ref_lines), 4))
        ax.margins(y=0.18)

    elif chart_type == "barh":
        style_axes(ax, grid_axis="x")
        s = series[0] if series else {"data": []}
        vals = _to_float_array(s.get("data", []))
        y_idx = np.arange(len(x_axis))
        if not s.get("color") and len(vals) > 0 and np.nanmin(vals) < 0:
            colors = [PALETTE["emerald"] if v >= 0 else PALETTE["red"] for v in vals]
        else:
            colors = s.get("color") or PALETTE["navy"]

        bars = ax.barh(y_idx, np.nan_to_num(vals, nan=0.0), height=0.62, color=colors, alpha=0.92)
        ax.set_yticks(y_idx)
        ax.set_yticklabels(x_axis)
        ax.invert_yaxis()
        ax.axvline(0, color=PALETTE["text_secondary"], linewidth=0.9, alpha=0.8)

        if show_values:
            for b, v in zip(bars, vals):
                if math.isnan(v):
                    continue
                ha = "left" if v >= 0 else "right"
                dx = 5 if v >= 0 else -5
                ax.annotate(
                    _format_num(v, value_fmt),
                    xy=(v, b.get_y() + b.get_height() / 2.0),
                    xytext=(dx, 0),
                    textcoords="offset points",
                    ha=ha,
                    va="center",
                    fontsize=8.5,
                    fontweight="bold",
                    color=PALETTE["text_primary"],
                )
        if x_label:
            ax.set_xlabel(x_label)
        ax.margins(x=0.18)

    elif chart_type == "waterfall":
        style_axes(ax, grid_axis="y")
        s = series[0] if series else {"data": []}
        vals = np.nan_to_num(_to_float_array(s.get("data", [])), nan=0.0)
        is_total = spec.get("is_total") or [False] * len(vals)
        x_idx = np.arange(len(x_axis))

        running = 0.0
        bottoms, heights, colors = [], [], []
        for i, v in enumerate(vals):
            total_flag = bool(is_total[i]) if i < len(is_total) else False
            if total_flag:
                bottoms.append(0.0 if v >= 0 else v)
                heights.append(abs(v))
                colors.append(PALETTE["navy"])
                running = v
            else:
                bottoms.append(running if v >= 0 else running + v)
                heights.append(abs(v))
                colors.append(PALETTE["emerald"] if v >= 0 else PALETTE["red"])
                running += v

        bars = ax.bar(x_idx, heights, bottom=bottoms, width=0.54, color=colors, alpha=0.92, edgecolor="#FFFFFF")
        ax.axhline(0, color=PALETTE["text_secondary"], linewidth=0.9, alpha=0.8)

        # Explicitly pad y-axis limits so bottom/top value labels never spill outside the frame
        y_low = min(0.0, float(np.min(bottoms))) if bottoms else 0.0
        y_high = max(0.0, float(np.max([b + h for b, h in zip(bottoms, heights)]))) if bottoms else 1.0
        wf_span = max(y_high - y_low, 1.0)
        pad_low = 0.16 * wf_span if y_low < 0 else 0.06 * wf_span
        pad_high = 0.16 * wf_span if y_high > 0 else 0.08 * wf_span
        ax.set_ylim(y_low - pad_low, y_high + pad_high)

        # Draw step connectors and labels
        cum = 0.0
        for i, v in enumerate(vals):
            total_flag = bool(is_total[i]) if i < len(is_total) else False
            end_y = v if total_flag else (cum + v)
            if i < len(vals) - 1:
                ax.plot([i + 0.27, i + 0.73], [end_y, end_y], color=PALETTE["slate"], linestyle=":", linewidth=1.0)
            if v >= 0:
                label_y = bottoms[i] + heights[i]
                va, dy = "bottom", 5
            else:
                label_y = bottoms[i]
                va, dy = "top", -5
            sign = "+" if (v > 0 and not total_flag) else ""
            ax.annotate(
                f"{sign}{_format_num(v, value_fmt)}",
                xy=(i, label_y),
                xytext=(0, dy),
                textcoords="offset points",
                ha="center",
                va=va,
                fontsize=9.0,
                fontweight="bold",
                color=PALETTE["text_primary"],
            )
            cum = end_y

        rotation = 20 if (len(x_axis) >= 7 or max_x_line_len >= 13) else 0
        _thin_x_ticks(ax, x_axis, max_ticks=12, rotation=rotation)
        if rotation or has_multiline_x:
            bottom_margin = 0.19 if source else 0.14
        elif source:
            bottom_margin = 0.14
        if y_label:
            ax.set_ylabel(y_label)

    elif chart_type == "heatmap":
        style_axes(ax, hide_top=False, hide_right=False, grid_axis="none")
        matrix = np.array(spec.get("matrix") or [], dtype=float)
        y_labels = [str(y) for y in (spec.get("y_axis") or [])]
        cmap_name = str(spec.get("cmap", "RdYlGn"))
        vmin = spec.get("vmin")
        vmax = spec.get("vmax")
        im = ax.imshow(matrix, cmap=cmap_name, aspect="auto", vmin=vmin, vmax=vmax)
        ax.set_xticks(np.arange(len(x_axis)))
        ax.set_xticklabels(x_axis, rotation=25, ha="right")
        ax.set_yticks(np.arange(len(y_labels)))
        ax.set_yticklabels(y_labels)

        if matrix.size > 0:
            mid = (np.nanmax(matrix) + np.nanmin(matrix)) / 2.0
            span = max(np.nanmax(matrix) - np.nanmin(matrix), 1e-9)
            for r in range(matrix.shape[0]):
                for c in range(matrix.shape[1]):
                    val = matrix[r, c]
                    if math.isnan(val):
                        continue
                    dist = abs(val - mid) / (span / 2.0)
                    txt_color = "#FFFFFF" if dist > 0.55 else PALETTE["text_primary"]
                    ax.text(
                        c,
                        r,
                        _format_num(val, value_fmt),
                        ha="center",
                        va="center",
                        fontsize=8.8,
                        fontweight="bold",
                        color=txt_color,
                    )
        cbar = fig.colorbar(im, ax=ax, fraction=0.04, pad=0.03)
        if y_label:
            cbar.set_label(y_label, fontsize=9.0)

    elif chart_type in ("pie", "donut"):
        ax.set_facecolor(PALETTE["fig_bg"])
        raw_data = series[0].get("data", []) if series else []
        labels, values = [], []
        for idx, item in enumerate(raw_data):
            if isinstance(item, dict):
                v = float(item.get("value") or 0.0)
                if v > 0:
                    labels.append(str(item.get("name", f"Item {idx + 1}")))
                    values.append(v)
            else:
                v = float(item or 0.0)
                if v > 0:
                    labels.append(x_axis[idx] if idx < len(x_axis) else f"Item {idx + 1}")
                    values.append(v)

        total = sum(values) or 1.0
        colors = [SERIES_COLORS[i % len(SERIES_COLORS)] for i in range(len(values))]
        wedges, _, autotexts = ax.pie(
            values,
            labels=None,
            autopct=lambda pct: f"{pct:.1f}%" if pct >= 3.5 else "",
            startangle=90,
            counterclock=False,
            colors=colors,
            pctdistance=0.77,
            wedgeprops={"width": 0.44, "edgecolor": "#FFFFFF", "linewidth": 2.0},
        )
        for at in autotexts:
            at.set_color("#FFFFFF")
            at.set_fontweight("bold")
            at.set_fontsize(9.0)
        legend_labels = [f"{lbl}  ({val / total * 100:.1f}%)" for lbl, val in zip(labels, values)]
        ax.legend(wedges, legend_labels, loc="center left", bbox_to_anchor=(1.02, 0.5), frameon=False, fontsize=9.5)
        ax.set_aspect("equal")

    elif chart_type == "scatter":
        style_axes(ax, grid_axis="both")
        points = spec.get("points") or []
        for idx, pt in enumerate(points):
            px = float(pt.get("x", 0.0))
            py = float(pt.get("y", 0.0))
            sz = float(pt.get("size", 90.0))
            color = pt.get("color") or SERIES_COLORS[idx % len(SERIES_COLORS)]
            ax.scatter([px], [py], s=sz, color=color, alpha=0.88, edgecolors="#FFFFFF", linewidth=1.2, zorder=4)
            lbl = str(pt.get("label", "")).strip()
            if lbl:
                ax.annotate(
                    lbl,
                    xy=(px, py),
                    xytext=(6, 4),
                    textcoords="offset points",
                    fontsize=8.5,
                    color=PALETTE["text_primary"],
                )
        _apply_ref_lines(ax, ref_lines, axis="y")
        _apply_ref_lines(ax, spec.get("x_ref_lines"), axis="x")
        if x_label:
            ax.set_xlabel(x_label)
        if y_label:
            ax.set_ylabel(y_label)
        ax.margins(x=0.14, y=0.14)

    else:
        raise ValueError(f"Unsupported chart type: {chart_type}")

    add_header_footer(fig, title=title, subtitle=subtitle, source=source, bottom_margin=bottom_margin)
    return save_chart(fig, output_path=output_path, dpi=dpi, max_kb=max_kb)


def render_from_cio_envelopes(
    envelopes: List[Dict[str, Any]],
    vault_root: str | Path,
    topic_slug: str,
    prefix: str,
    report_date: Optional[str] = None,
    chart_ids: Optional[Sequence[str]] = None,
    start_index: int = 1,
    dpi: int = 190,
    max_kb: int = 500,
) -> List[Dict[str, Any]]:
    """Render `charts[]` from one or more portfolio-cio JSON envelopes to Obsidian attachments."""
    inferred_date = report_date
    if not inferred_date:
        for env in envelopes:
            d = (env.get("meta") or {}).get("as_of_date")
            if d:
                inferred_date = str(d)
                break
    inferred_date = inferred_date or date_cls.today().isoformat()

    out_dir = resolve_attachment_dir(vault_root, topic_slug, inferred_date, create=True)
    selected = set(chart_ids) if chart_ids else None

    results: List[Dict[str, Any]] = []
    idx = start_index
    for env in envelopes:
        cmd_name = env.get("command", "portfolio-cio")
        meta = env.get("meta") or {}
        as_of = meta.get("as_of_date") or inferred_date
        for ch in env.get("charts") or []:
            cid = str(ch.get("id", f"chart_{idx}"))
            if selected is not None and cid not in selected:
                continue
            spec = dict(ch)
            spec.setdefault("source", f"출처: portfolio-cio ({cmd_name}) · Supabase 운영 DB (기준일: {as_of})")
            filename = build_chart_filename(prefix, idx, cid)
            saved = render_chart_spec(spec, out_dir / filename, dpi=dpi, max_kb=max_kb)
            caption = str(spec.get("caption") or spec.get("title") or cid)
            saved["chart_id"] = cid
            saved["index"] = idx
            saved["caption"] = caption
            saved["embed_md"] = format_obsidian_embed(filename, idx, caption)
            results.append(saved)
            idx += 1

    return results


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Institutional Research Chart Helper & Obsidian PNG Renderer"
    )
    parser.add_argument("--vault", default=None, help="Path to My-Wiki vault (auto-detected if omitted)")
    parser.add_argument("--topic", required=True, help="Report topic slug for attachment subfolder")
    parser.add_argument("--prefix", required=True, help="Short filename prefix (e.g. 금투자, 분기점검)")
    parser.add_argument("--date", default=None, help="Report date YYYY-MM-DD (default: today or envelope as_of_date)")
    parser.add_argument("--spec", default=None, help="Path to declarative chart spec JSON")
    parser.add_argument("--from-cio-json", nargs="+", default=None, help="One or more portfolio-cio JSON output files")
    parser.add_argument("--chart-ids", default=None, help="Comma-separated chart IDs to render from CIO JSON")
    parser.add_argument("--start-index", type=int, default=1, help="Starting chart number (default: 1)")
    parser.add_argument("--dpi", type=int, default=190, help="Target DPI (recommended: 180~200)")
    parser.add_argument("--max-kb", type=int, default=500, help="Target max PNG size in KB (default: 500)")

    args = parser.parse_args()
    vault_root = resolve_vault_root(args.vault)

    rendered: List[Dict[str, Any]] = []
    if args.from_cio_json:
        envelopes = [json.loads(Path(p).read_text(encoding="utf-8")) for p in args.from_cio_json]
        chart_ids = [c.strip() for c in args.chart_ids.split(",") if c.strip()] if args.chart_ids else None
        rendered = render_from_cio_envelopes(
            envelopes=envelopes,
            vault_root=vault_root,
            topic_slug=args.topic,
            prefix=args.prefix,
            report_date=args.date,
            chart_ids=chart_ids,
            start_index=args.start_index,
            dpi=args.dpi,
            max_kb=args.max_kb,
        )
    elif args.spec:
        raw = json.loads(Path(args.spec).read_text(encoding="utf-8"))
        specs = raw["charts"] if isinstance(raw, dict) and "charts" in raw else (raw if isinstance(raw, list) else [raw])
        out_dir = resolve_attachment_dir(vault_root, args.topic, args.date, create=True)
        idx = args.start_index
        for sp in specs:
            short_name = str(sp.get("filename_slug") or sp.get("id") or f"chart_{idx}")
            filename = build_chart_filename(args.prefix, idx, short_name)
            saved = render_chart_spec(sp, out_dir / filename, dpi=args.dpi, max_kb=args.max_kb)
            caption = str(sp.get("caption") or sp.get("title") or short_name)
            saved["chart_id"] = sp.get("id", short_name)
            saved["index"] = idx
            saved["caption"] = caption
            saved["embed_md"] = format_obsidian_embed(filename, idx, caption)
            rendered.append(saved)
            idx += 1
    else:
        parser.error("Specify either --spec or --from-cio-json")

    print(
        json.dumps(
            {
                "vault": str(vault_root),
                "font": detect_korean_font(),
                "count": len(rendered),
                "charts": rendered,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
