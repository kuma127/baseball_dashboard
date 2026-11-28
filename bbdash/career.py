"""選手の軌跡を組み立てるための加工処理。

- 移籍記録に移動元・移動先の階層を付け、昇格 / 降格を判定する（todo.md の 2）
- 成績の行にリハビリ出場の印を付ける（todo.md の 1）
- チームは常に ID でつなぎ、表示名はその年度の球団名を使う（todo.md の 3）

teams_by_season は {season: statsapi.normalize_teams(...) の結果} を想定する。
"""

from __future__ import annotations

from bbdash.statsapi import LEVEL_ORDER

TeamsBySeason = dict[int, dict[int, dict]]

# 「前年から同じチームに所属し続けている」かを判定する基準日。3月1日だと、春季キャンプ後に
# 割り当てが出る前の前年のチームが残ってしまう（例: Soto 2017 の GCL）ため、マイナー開幕直後にする。
SEASON_START = "04-15"

# 選手の「所属先（本来いるべきチーム）」を変えるイベント。リハビリと IL は所属先を変えない。
ROSTER_EVENTS = {
    "signed", "assigned", "promoted", "demoted", "lateral", "call_up", "optioned", "trade",
    "outrighted", "claimed", "rule5", "returned",
}


def _season(date: str | None) -> int | None:
    return int(date[:4]) if date else None


def _team(teams_by_season: TeamsBySeason, season: int | None, team_id: int | None) -> dict | None:
    if season is None or team_id is None:
        return None
    return teams_by_season.get(season, {}).get(team_id)


def enrich_transactions(transactions: list[dict], teams_by_season: TeamsBySeason) -> list[dict]:
    """statsapi.normalize_transactions の結果に階層と当時の球団名を付け、イベントを細分化する。

    追加・上書きする列:
        from_level / to_level : 移動元・移動先の階層（MLB / AAA / ... / Rk。不明なら None）
        from_team / to_team   : その年度の球団名（球団一覧にない場合は元の表記のまま）
        event                 : "assigned" を promoted / demoted / lateral / assigned（初回）に細分化する。
                                階層がわからない移動先（アマチュアなど）は other にする。
    """
    out = []
    for t in transactions:
        season = _season(t["date"])
        src = _team(teams_by_season, season, t["from_team_id"])
        dst = _team(teams_by_season, season, t["to_team_id"])
        row = dict(t)
        row["from_level"] = src["level"] if src else None
        row["to_level"] = dst["level"] if dst else None
        if src:
            row["from_team"] = src["name"]
        if dst:
            row["to_team"] = dst["name"]

        if t["event"] == "assigned":
            if dst is None:
                row["event"] = "other"  # アマチュアや独立リーグなど、対象外のチーム
            elif src is None and dst["sport_id"] == 1:
                # 「assigned to Washington Nationals.」のような球団組織への割り当て（キャンプ時期など）。
                # MLB への昇格は SE / CU で記録されるので、所属先の変更としては扱わない。
                row["event"] = "other"
            elif src is None:
                row["event"] = "assigned"  # 契約直後の最初の割り当てなど
            else:
                diff = LEVEL_ORDER[dst["sport_id"]] - LEVEL_ORDER[src["sport_id"]]
                row["event"] = "promoted" if diff > 0 else "demoted" if diff < 0 else "lateral"
        out.append(row)
    return out


def _roster_team_at(roster_moves: list[tuple[str, int]], date: str) -> int | None:
    """date 時点の所属先チーム ID（roster_moves は日付順の (date, to_team_id)）。"""
    current = None
    for d, team_id in roster_moves:
        if d > date:
            break
        current = team_id
    return current


def flag_rehab(rows: list[dict], transactions: list[dict]) -> list[dict]:
    """成績の行（チーム単位）に rehab 列を付ける。

    rehab:
        None    : 通常の出場
        "rehab" : その年度にそのチームでの出場はリハビリだけ
        "mixed" : 同じ年度・同じチームで、通常の出場とリハビリ出場の両方がありうる
                  （成績を分けるには試合ごとのデータが必要。todo.md の未決事項）

    判定方法:
        - リハビリ: その年度に、そのチームへのリハビリ出場の記録がある
        - 通常: その年度の4月15日（マイナー開幕直後）時点の所属先がそのチームか、
                その年度にそのチームへの所属変更（割り当て・昇格・オプションなど）がある
    transactions には enrich_transactions の結果を渡す。
    """
    roster_moves = sorted(
        (t["date"], t["to_team_id"])
        for t in transactions
        if t["event"] in ROSTER_EVENTS and t["date"] and t["to_team_id"]
    )
    rehab_keys = {
        (_season(t["date"]), t["to_team_id"]) for t in transactions if t["event"] == "rehab"
    }
    normal_keys = {(_season(d), team_id) for d, team_id in roster_moves}

    out = []
    for r in rows:
        key = (r["season"], r["team_id"])
        is_rehab = key in rehab_keys
        is_normal = key in normal_keys or _roster_team_at(roster_moves, f"{r['season']}-{SEASON_START}") == r["team_id"]
        row = dict(r)
        row["rehab"] = ("mixed" if is_normal else "rehab") if is_rehab else None
        out.append(row)
    return out
