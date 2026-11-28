"""MLB Stats API (statsapi.mlb.com) の取得と整形。

調査で確認した仕様:
- yearByYear 成績は leagueListId=mlb_milb で MLB とマイナー全階層を1回で取得できる
  (sportIds=1,11,... を並べても MLB しか返らない)。
- 返ってくる行には次の3種類がある。保存するのは「チーム別の行」だけにし、合算は後で計算する。
    * チーム別の行: team あり
    * 同じ階層の複数球団の合算行: team なし, numTeams あり, sport あり
    * マイナー全体の合算行: team なし, sport なし
- 投球回は "77.1" 形式なので、計算にはアウト数 (outs) を使う。
"""

from __future__ import annotations

import json
import time
import urllib.parse
import urllib.request
from typing import Any

BASE_URL = "https://statsapi.mlb.com/api/v1"
USER_AGENT = "baseball-dashboard/0.1"

# sport_id → 階層ラベル。2021年のマイナー再編をまたいでも sport_id 基準で統一できる。
LEVELS: dict[int, str] = {
    1: "MLB",
    11: "AAA",
    12: "AA",
    13: "A+",
    14: "A",
    16: "Rk",
}
LEVEL_ORDER = {sid: i for i, sid in enumerate([16, 14, 13, 12, 11, 1])}


def get_json(path: str, params: dict[str, Any] | None = None, retries: int = 3) -> dict:
    url = f"{BASE_URL}{path}"
    if params:
        url += "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req, timeout=30) as res:
                return json.load(res)
        except Exception:
            if attempt == retries - 1:
                raise
            time.sleep(2**attempt)
    raise AssertionError("unreachable")


# ---------------------------------------------------------------- 取得


def search_players(name: str) -> list[dict]:
    return get_json("/people/search", {"names": name}).get("people", [])


def fetch_person(player_id: int) -> dict:
    return get_json(f"/people/{player_id}")["people"][0]


def fetch_year_by_year(player_id: int, group: str) -> list[dict]:
    """group は "hitting" か "pitching"。生の splits を返す。"""
    data = get_json(
        f"/people/{player_id}/stats",
        {"stats": "yearByYear", "group": group, "leagueListId": "mlb_milb"},
    )
    return data["stats"][0]["splits"] if data.get("stats") else []


def fetch_transactions(player_id: int) -> list[dict]:
    return get_json("/transactions", {"playerId": player_id}).get("transactions", [])


def fetch_teams(season: int) -> list[dict]:
    """その年度の MLB とマイナー各階層の球団一覧。球団名と階層は年度ごとに変わりうる。"""
    sport_ids = ",".join(str(s) for s in LEVELS)
    return get_json("/teams", {"sportIds": sport_ids, "season": season}).get("teams", [])


def normalize_teams(teams: list[dict]) -> dict[int, dict]:
    """team_id → {name, sport_id, level, parent_org_id}"""
    out = {}
    for t in teams:
        sport_id = t.get("sport", {}).get("id")
        if sport_id not in LEVELS:
            continue
        out[t["id"]] = {
            "name": t["name"],
            "sport_id": sport_id,
            "level": LEVELS[sport_id],
            "parent_org_id": t.get("parentOrgId", t["id"] if sport_id == 1 else None),
        }
    return out


# ---------------------------------------------------------------- 整形


def normalize_person(p: dict) -> dict:
    return {
        "player_id": p["id"],
        "name": p["fullName"],
        "birth_date": p.get("birthDate"),
        "bats": p.get("batSide", {}).get("code"),
        "throws": p.get("pitchHand", {}).get("code"),
        "primary_pos": p.get("primaryPosition", {}).get("abbreviation"),
        "draft_year": p.get("draftYear"),
        "mlb_debut": p.get("mlbDebutDate"),
        "active": p.get("active"),
    }


def _team_rows(splits: list[dict]) -> list[dict]:
    """チーム別の行だけを残し、対象の階層 (LEVELS) に絞る。"""
    rows = []
    for sp in splits:
        sport_id = sp.get("sport", {}).get("id")
        if "team" not in sp or sport_id not in LEVELS:
            continue
        rows.append(sp)
    return rows


def _base(sp: dict) -> dict:
    sport_id = sp["sport"]["id"]
    return {
        "season": int(sp["season"]),
        "sport_id": sport_id,
        "level": LEVELS[sport_id],
        "league_id": sp.get("league", {}).get("id"),
        "league": sp.get("league", {}).get("name"),
        "team_id": sp["team"]["id"],
        "team": sp["team"]["name"],
        "age": sp["stat"].get("age"),
    }


def normalize_batting(splits: list[dict]) -> list[dict]:
    out = []
    for sp in _team_rows(splits):
        s = sp["stat"]
        out.append(
            _base(sp)
            | {
                "g": s.get("gamesPlayed", 0),
                "pa": s.get("plateAppearances", 0),
                "ab": s.get("atBats", 0),
                "h": s.get("hits", 0),
                "doubles": s.get("doubles", 0),
                "triples": s.get("triples", 0),
                "hr": s.get("homeRuns", 0),
                "bb": s.get("baseOnBalls", 0),
                "ibb": s.get("intentionalWalks", 0),
                "hbp": s.get("hitByPitch", 0),
                "so": s.get("strikeOuts", 0),
                "sf": s.get("sacFlies", 0),
                "sh": s.get("sacBunts", 0),
                "sb": s.get("stolenBases", 0),
                "cs": s.get("caughtStealing", 0),
            }
        )
    return out


def normalize_pitching(splits: list[dict]) -> list[dict]:
    out = []
    for sp in _team_rows(splits):
        s = sp["stat"]
        out.append(
            _base(sp)
            | {
                "g": s.get("gamesPitched", 0),
                "gs": s.get("gamesStarted", 0),
                "outs": s.get("outs", 0),
                "tbf": s.get("battersFaced", 0),
                "h": s.get("hits", 0),
                "hr": s.get("homeRuns", 0),
                "bb": s.get("baseOnBalls", 0),
                "ibb": s.get("intentionalWalks", 0),
                "hbp": s.get("hitBatsmen", 0),
                "so": s.get("strikeOuts", 0),
                "er": s.get("earnedRuns", 0),
                "r": s.get("runs", 0),
            }
        )
    return out


def classify_transaction(t: dict) -> str:
    """グラフに出すイベントの種類を判定する。対象外は "other"。"""
    code = t.get("typeCode")
    desc = t.get("description", "").lower()
    if "rehab assignment" in desc:
        return "rehab"
    if "injured list" in desc:
        return "il_activated" if "activated" in desc else "il_placed"
    if code == "TR":
        return "trade"
    if code in ("SE", "CU"):  # 契約選出 / 再昇格 → MLB 昇格
        return "call_up"
    if code == "OPT":
        return "optioned"
    if code == "ASG" and t.get("toTeam") and "invited" not in desc:
        # 球団への割り当て（キャンプ招待は除く）。アマチュアのチームも含まれるので、
        # 昇格・降格の判定とアマチュアの除外は bbdash.career で球団の階層を見て行う。
        return "assigned"
    if code in ("SGN", "SFA", "DR"):  # 契約 / FA 契約 / ドラフト
        return "signed"
    return "other"


def normalize_transactions(transactions: list[dict]) -> list[dict]:
    """同じ日・同じイベント・同じ移動元と移動先の重複記録は1件にまとめる（説明文の表記揺れは無視）。"""
    out = []
    seen = set()
    for t in transactions:
        key = (
            t.get("date"),
            classify_transaction(t),
            t.get("fromTeam", {}).get("id"),
            t.get("toTeam", {}).get("id"),
        )
        if key[1] == "other":  # 分類対象外は説明文まで見て、別の記録を潰さないようにする
            key += (t.get("description"),)
        if key in seen:
            continue
        seen.add(key)
        out.append(
            {
                "date": t.get("date"),
                "type_code": t.get("typeCode"),
                "event": classify_transaction(t),
                "from_team_id": t.get("fromTeam", {}).get("id"),
                "from_team": t.get("fromTeam", {}).get("name"),
                "to_team_id": t.get("toTeam", {}).get("id"),
                "to_team": t.get("toTeam", {}).get("name"),
                "description": t.get("description"),
            }
        )
    return sorted(out, key=lambda r: r["date"] or "")
