"""軌跡グラフ（Plotly）。

配色（dataviz スキルの検証スクリプトで確認済み）:
    マイナー6階層は青の段階色（順序つき）、MLB だけオレンジ（到達を目立たせる）。
    ライト: Rk→AAA が薄→濃。ダーク: Rk→AAA が暗→明（上の階層ほど目立つ）。
    色だけに頼らないよう、各点に階層名のラベルを付け、表も併せて出す。

横軸:
    「年度」または「年齢」。1年を1単位とし、同じ年の中では階層が上がるほど右に置く
    （昇格は時間とともに進むので、おおよその時系列になる）。
    移籍イベントは実際の日付の位置に置く。
"""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from bbdash.statsapi import MINORS_CANCELLED_SEASONS

LEVELS = ["Rk", "A-", "A", "A+", "AA", "AAA", "MLB"]  # 低い順（A- は2020年までの Short-Season A）

PALETTE = {
    "light": {
        "levels": {"Rk": "#84b9f3", "A-": "#5ba2ef", "A": "#338ced", "A+": "#2370cd", "AA": "#1757ac", "AAA": "#0e3d7e", "MLB": "#f47230"},
        "surface": "#ffffff",
        "ink": "#191919",
        "ink2": "#666666",
        "grid": "#e6e6e6",
        "path": "rgba(102,102,102,0.45)",
    },
    "dark": {
        "levels": {"Rk": "#1757ac", "A-": "#2370cd", "A": "#338ced", "A+": "#6aabf1", "AA": "#9dc8f7", "AAA": "#cce3fd", "MLB": "#e76624"},
        "surface": "#0e1117",  # Streamlit のダークテーマの背景
        "ink": "#efefef",
        "ink2": "#9c9c9c",
        "grid": "#2a2e36",
        "path": "rgba(156,156,156,0.45)",
    },
}

# 同じ年の中での位置（階層が上がるほど右）
LEVEL_OFFSET = {lv: 0.12 + 0.76 / (len(LEVELS) - 1) * i for i, lv in enumerate(LEVELS)}

# グラフに描く移籍イベント（行、記号、日本語名）
EVENT_ROWS = ["昇格", "降格", "移籍・契約", "故障"]
EVENTS = {
    "promoted": ("昇格", "triangle-up", "昇格"),
    "call_up": ("昇格", "triangle-up", "MLB 昇格"),
    "demoted": ("降格", "triangle-down", "降格"),
    "optioned": ("降格", "triangle-down", "オプション（マイナーへ）"),
    "outrighted": ("降格", "triangle-down-open", "outright（40人枠外へ）"),
    "trade": ("移籍・契約", "diamond", "トレード"),
    "claimed": ("移籍・契約", "diamond-open", "ウェーバーで移籍"),
    "rule5": ("移籍・契約", "diamond-open", "ルール5ドラフト"),
    "returned": ("移籍・契約", "diamond-open", "ルール5返却"),
    "signed": ("移籍・契約", "star", "契約"),
    "released": ("移籍・契約", "x-thin-open", "解雇"),
    "free_agent": ("移籍・契約", "circle-open", "FA"),
    "retired": ("移籍・契約", "square-open", "引退"),
    "il_placed": ("故障", "x", "IL 入り"),
}
# 表にだけ出すイベント（issue #8）。リハビリは白抜きの点で、DFA は多くの場合その後の動き
# （outright、ウェーバー、解雇など）でわかる。残りは件数が多く、軌跡を読む助けになりにくい。
TABLE_ONLY_EVENTS = {
    "il_activated": "IL から復帰",
    "rehab": "リハビリ出場",
    "dfa": "DFA",
    "assigned": "割り当て",
    "lateral": "同じ階層での移動",
}
EVENT_LABELS = {event: label for event, (_, _, label) in EVENTS.items()} | TABLE_ONLY_EVENTS

# 球団組織が変わるイベント。成績のグラフにも縦線を引く
ORG_CHANGE_EVENTS = {"trade", "claimed", "rule5", "returned"}


@dataclass(frozen=True)
class Metric:
    col: str
    label: str
    fmt: str  # plotly の d3 書式
    ref: float | None = None  # 基準線（リーグ平均=100 など）
    lower_is_better: bool = False


def statcast_figure(df: pd.DataFrame, metric: Metric, *, theme: str) -> go.Figure:
    """MLB の年度別 Statcast 指標。選手（線と点）と MLB 平均（点線）。df は queries.statcast の結果。"""
    pal = PALETTE["dark" if theme == "dark" else "light"]
    df = df[df[metric.col].notna()]
    fig = go.Figure()
    # データのない年度（MLB に出ていない年）は線をつながない
    full = df.set_index("season").reindex(range(int(df["season"].min()), int(df["season"].max()) + 1))
    if f"lg_{metric.col}" in full:
        fig.add_trace(go.Scatter(
            x=full.index, y=full[f"lg_{metric.col}"], mode="lines+markers", name="MLB 平均",
            line=dict(color=pal["ink2"], width=1.5, dash="dot"), marker=dict(size=5, color=pal["ink2"]),
            hovertemplate="%{x} MLB 平均: %{y:" + metric.fmt + "}<extra></extra>",
        ))
    fig.add_trace(go.Scatter(
        x=full.index, y=full[metric.col], mode="lines+markers", name="選手",
        line=dict(color=pal["levels"]["MLB"], width=2), marker=dict(size=9, color=pal["levels"]["MLB"]),
        hovertemplate="<b>%{x}</b> " + metric.label + ": %{y:" + metric.fmt + "}<extra></extra>",
    ))
    fig.update_xaxes(tickvals=list(full.index), tickformat="d", showgrid=False, tickfont=dict(color=pal["ink2"]))
    fig.update_yaxes(
        title=dict(text=metric.label + ("（低いほど良い）" if metric.lower_is_better else ""), font=dict(color=pal["ink2"])),
        tickformat=metric.fmt, gridcolor=pal["grid"], zeroline=False, tickfont=dict(color=pal["ink2"]), automargin=True,
    )
    fig.update_layout(
        height=300, margin=dict(l=70, r=20, t=30, b=30), hovermode="closest",
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(color=pal["ink2"])),
        plot_bgcolor="rgba(0,0,0,0)", paper_bgcolor="rgba(0,0,0,0)", font=dict(color=pal["ink"]),
    )
    return fig


def season_unit(year: int, birth_date: dt.date | None, axis: str) -> float:
    """年度を横軸の単位に直す。年齢軸では、その年の6月30日時点の年齢（MLB の「シーズン年齢」）。"""
    if axis == "season" or birth_date is None:
        return float(year)
    age = year - birth_date.year - (1 if (birth_date.month, birth_date.day) > (6, 30) else 0)
    return float(age)


def _team(name: object, level: object) -> str:
    name = "" if name is None or pd.isna(name) else str(name)
    if level is None or pd.isna(level):
        return name or "-"
    return f"{name}（{level}）"


def _event_x(date: dt.date, birth_date: dt.date | None, axis: str) -> float:
    frac = (date.timetuple().tm_yday - 1) / 365.0
    return season_unit(date.year, birth_date, axis) + frac


def trajectory_figure(
    lines: pd.DataFrame,
    events: pd.DataFrame,
    metric: Metric,
    *,
    volume_col: str,
    volume_label: str,
    small_sample: float,
    birth_date: dt.date | None,
    axis: str,
    theme: str,
    show_rehab: bool,
) -> go.Figure:
    """lines は grain='level' の行（年度×階層）。events は queries.transactions の結果。"""
    pal = PALETTE["dark" if theme == "dark" else "light"]
    df = lines.copy()
    if not show_rehab:
        df = df[df["rehab"] != "rehab"]
    df = df[df[metric.col].notna()]
    df["x"] = [
        season_unit(int(s), birth_date, axis) + LEVEL_OFFSET[lv] for s, lv in zip(df["season"], df["level"])
    ]
    df = df.sort_values("x")

    ev = events[events["event"].isin(EVENTS)].copy()
    has_events = not ev.empty
    fig = make_subplots(
        rows=2 if has_events else 1,
        cols=1,
        shared_xaxes=True,
        row_heights=[0.78, 0.22] if has_events else [1.0],
        vertical_spacing=0.04,
    )

    # 軌跡の線（リハビリ出場は通らない）
    path = df[df["rehab"] != "rehab"]
    if len(path) >= 2:
        fig.add_trace(
            go.Scatter(
                x=path["x"], y=path[metric.col], mode="lines",
                line=dict(color=pal["path"], width=1.5), hoverinfo="skip", showlegend=False,
            ),
            row=1, col=1,
        )

    # 階層ごとの点
    vmax = max(float(df[volume_col].max() or 1), 1.0) if not df.empty else 1.0
    for lv in LEVELS:
        sub = df[df["level"] == lv]
        if sub.empty:
            continue
        color = pal["levels"][lv]
        is_rehab = sub["rehab"] == "rehab"
        sizes = [8 + 16 * (float(v) / vmax) ** 0.5 for v in sub[volume_col]]
        opacity = [0.35 if float(v) < small_sample else 0.95 for v in sub[volume_col]]
        team_text = [
            t if n == 1 else f"{int(n)}球団" for t, n in zip(sub["team_label"], sub["num_teams"])
        ]
        rehab_text = ["（リハビリ出場）" if r == "rehab" else "（一部リハビリ）" if r == "mixed" else "" for r in sub["rehab"]]
        fig.add_trace(
            go.Scatter(
                x=sub["x"], y=sub[metric.col], mode="markers+text",
                name=lv, legendgroup=lv, showlegend=False,
                text=[lv] * len(sub), textposition="top center",
                textfont=dict(color=pal["ink2"], size=11),
                # 白抜きの記号（circle-open）は marker.color が線の色になるので、階層の色を渡す。
                # 塗りの点は背景色の縁取り（2px）で、重なっても区別できるようにする。
                marker=dict(
                    size=sizes, color=color,
                    opacity=opacity,
                    symbol=["circle-open" if r else "circle" for r in is_rehab],
                    line=dict(width=2, color=[color if r else pal["surface"] for r in is_rehab]),
                ),
                customdata=list(zip(sub["season"], team_text, sub[volume_col], rehab_text, sub["age"])),
                hovertemplate=(
                    "<b>%{customdata[0]} " + lv + "</b> %{customdata[1]}%{customdata[3]}<br>"
                    + metric.label + ": %{y:" + metric.fmt + "}<br>"
                    + volume_label + ": %{customdata[2]:,.0f}　年齢: %{customdata[4]}<extra></extra>"
                ),
            ),
            row=1, col=1,
        )
        # 凡例は、点の見た目（白抜き・薄い表示）に左右されないよう、塗りの円で別に出す
        fig.add_trace(
            go.Scatter(
                x=[None], y=[None], mode="markers", name=lv, legendgroup=lv,
                marker=dict(size=10, color=color, symbol="circle"),
            ),
            row=1, col=1,
        )

    if show_rehab and (df["rehab"] == "rehab").any():
        fig.add_trace(
            go.Scatter(
                x=[None], y=[None], mode="markers", name="リハビリ出場",
                marker=dict(size=10, symbol="circle-open", color=pal["ink2"], line=dict(width=2)),
            ),
            row=1, col=1,
        )

    if metric.ref is not None:
        fig.add_hline(
            y=metric.ref, line=dict(color=pal["ink2"], width=1, dash="dot"),
            annotation_text="リーグ平均", annotation_position="bottom right",
            annotation_font=dict(color=pal["ink2"], size=11), row=1, col=1,
        )

    # 移籍イベント
    if has_events:
        ev["x"] = [_event_x(d, birth_date, axis) for d in pd.to_datetime(ev["date"]).dt.date]
        for event, (row_name, symbol, label) in EVENTS.items():
            sub = ev[ev["event"] == event]
            if sub.empty:
                continue
            move = [
                f"{_team(f, fl)} → {_team(t, tl)}"
                for f, fl, t, tl in zip(sub["from_team"], sub["from_level"], sub["to_team"], sub["to_level"])
            ]
            fig.add_trace(
                go.Scatter(
                    x=sub["x"], y=[row_name] * len(sub), mode="markers", showlegend=False,
                    marker=dict(size=10, symbol=symbol, color=pal["ink2"], line=dict(width=1.5, color=pal["ink2"])),
                    customdata=list(zip(pd.to_datetime(sub["date"]).dt.strftime("%Y-%m-%d"), move)),
                    hovertemplate="<b>%{customdata[0]} " + label + "</b><br>%{customdata[1]}<extra></extra>",
                ),
                row=2, col=1,
            )
        for x in ev.loc[ev["event"].isin(ORG_CHANGE_EVENTS), "x"].unique():
            fig.add_vline(x=x, line=dict(color=pal["ink2"], width=1, dash="dash"), opacity=0.6, layer="below")
        fig.update_yaxes(
            categoryorder="array", categoryarray=list(reversed(EVENT_ROWS)), type="category",
            showgrid=False, tickfont=dict(color=pal["ink2"], size=11), automargin=True, row=2, col=1,
        )

    # 横軸: 1年ごとに区切り線、ラベルは年の中央
    if not df.empty or has_events:
        xs = list(df["x"]) + (list(ev["x"]) if has_events else [])
        lo, hi = int(min(xs)), int(max(xs))
        ticks = list(range(lo, hi + 1))
        tick_label = "{}" if axis == "season" else "{}歳"
        for r in range(1, (2 if has_events else 1) + 1):
            fig.update_xaxes(
                range=[lo, hi + 1], tickvals=[t + 0.5 for t in ticks],
                ticktext=[tick_label.format(t) for t in ticks], showgrid=False,
                tickfont=dict(color=pal["ink2"]), row=r, col=1,
            )
        for t in ticks[1:]:
            fig.add_vline(x=t, line=dict(color=pal["grid"], width=1))
        # マイナーが中止の年は、成績がないことが欠落に見えないよう注記する
        for year in MINORS_CANCELLED_SEASONS:
            u = season_unit(year, birth_date, axis)
            if lo <= u <= hi:
                fig.add_vrect(
                    x0=u, x1=u + 1, fillcolor=pal["grid"], opacity=0.35, line_width=0, layer="below",
                    annotation_text="マイナー中止" if axis == "season" else f"{year}年 マイナー中止",
                    annotation_position="bottom left",
                    annotation_font=dict(color=pal["ink2"], size=10), row=1, col=1,
                )

    fig.update_yaxes(
        title=dict(text=metric.label + ("（低いほど良い）" if metric.lower_is_better else ""), font=dict(color=pal["ink2"])),
        tickformat=metric.fmt, gridcolor=pal["grid"], zeroline=False,
        tickfont=dict(color=pal["ink2"]), automargin=True, row=1, col=1,
    )
    fig.update_layout(
        height=520 if has_events else 420,
        margin=dict(l=70, r=20, t=40, b=30),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, font=dict(color=pal["ink2"])),
        hovermode="closest",
        plot_bgcolor="rgba(0,0,0,0)",
        paper_bgcolor="rgba(0,0,0,0)",
        font=dict(color=pal["ink"]),
    )
    return fig
