"""Calendar-horizon ETown forecasts. Run with python -m forecast."""
import argparse
from datetime import datetime
import json
from pathlib import Path
import sqlite3
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor
from sklearn.linear_model import Ridge
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

STAT = {0:"pts", 1:"blk", 2:"stl", 3:"ast", 6:"reb", 11:"turnovers",
        14:"fga", 15:"ftm", 16:"fta", 17:"three_pm"}
SIGNALS = ["fp", "minutes", "efficiency", "involvement"]
FEATURES = ["recent", "long", "median", "played", "rest", "starts", "sample",
            "minutes", "efficiency", "involvement", *["delta_"+s for s in SIGNALS]]


def score(frame, rules):
    if rules["scoringType"] != "H2H_POINTS":
        raise ValueError("A points league is required")
    total = pd.Series(0., index=frame.index)
    for item in rules["scoringItems"]:
        if item.get("pointsOverrides") or item.get("isReverseItem"):
            raise ValueError("Unsupported scoring override")
        total += frame[STAT[item["statId"]]] * item["points"]
    return total.mask(frame.dnp.astype(bool), 0.)


def profile(rows, days, cutoff):
    """rows are dated player records on the last known team; days are team opportunities."""
    hist = rows[rows.day < cutoff]
    if hist.empty or cutoff - hist.day.iloc[-1] > 28:
        return None
    recent_days = days[days < cutoff][-15:]
    past = hist.set_index("day").reindex(recent_days)
    if past.fp.isna().any() and hist.fp.isna().any():
        raise ValueError("Incomplete scoring inputs")
    values = past[["fp","minutes","fga","fta","pts","ast","turnovers","starter"]].fillna(0)
    values["involvement"] = values.fga + .44 * values.fta + values.ast + values.turnovers
    def summary(v):
        attempts = 2 * (v.fga.sum() + .44 * v.fta.sum())
        return np.array([v.fp.mean(), v.minutes.mean(), v.pts.sum()/attempts if attempts else 0,
                         v.involvement.mean()])
    recent = values.tail(5)
    current = summary(recent)
    older = values.iloc[:-5]
    delta = current - summary(older) if len(older) else np.zeros(4)
    threshold = older.fp.median() if len(older) else np.inf
    repeated = (recent.fp > threshold).sum() >= 4
    supported = len(older)>=5 and repeated and delta[0]>0 and delta[1]>0 and delta[3]>0
    return dict(recent=current[0], long=values.fp.mean(), median=recent.fp.median(),
                played=(past.dnp.tail(5)==0).mean(), rest=cutoff-hist.day.iloc[-1],
                starts=recent.starter.mean(), sample=len(values), minutes=current[1],
                efficiency=current[2], involvement=current[3], **dict(zip(
                    ["delta_"+s for s in SIGNALS],delta)), trend="supported rise" if supported else
                ("unconfirmed rise" if delta[0]>0 else "no rise"))


def samples(games, players, today, horizons=(7,14)):
    records = []
    for season, sg in games.groupby("season"):
        calendar = {}
        for team in set(sg.home_id) | set(sg.away_id):
            teamgames = sg[(sg.home_id==team)|(sg.away_id==team)]
            calendar[team] = (np.sort(teamgames.loc[teamgames.final==1,"day"].values),
                              np.sort(teamgames.loc[teamgames.status=="STATUS_SCHEDULED","day"].values))
        seasonrows = players[players.season==season]
        last = min(today, int(sg.loc[sg.final==1,"day"].max())+1)
        origins = list(range(int(sg.day.min())+7,last,7))
        if season==games.season.max():
            origins.append(today)
        for pid, rows in seasonrows.groupby("player_id"):
            for day in origins:
                prior = rows[rows.day < day]
                if prior.empty or day-prior.day.iloc[-1]>28:
                    continue
                team = prior.team_id.iloc[-1]
                finished, scheduled = calendar[team]
                live = day==today
                f = profile(prior[prior.team_id==team], finished, day)
                for h in horizons:
                    if not live and day+h>last:
                        continue
                    dates = scheduled if live else finished
                    games_n = int(((dates>=day)&(dates<day+h)).sum())
                    future = rows[(rows.day>=day)&(rows.day<day+h)&(rows.team_id==team)]
                    pace = ((finished>=day-21)&(finished<day)).sum()*h/min(21,day-sg.day.min())
                    records.append(dict(**f, day=day, horizon=h, player_id=pid,
                        player=prior.player.iloc[-1], team_id=team, games=games_n, pace=pace,
                        target=np.nan if live else future.fp.sum(), live=live))
    return pd.DataFrame(records)


def models():
    return {"ridge":make_pipeline(StandardScaler(), Ridge(alpha=100)),
            "boosting":HistGradientBoostingRegressor(max_iter=70,max_leaf_nodes=15,
                min_samples_leaf=60,early_stopping=False,random_state=42)}


def predictions(train, other):
    result = {"last5":other.recent.to_numpy(),"last15":other.long.to_numpy()}
    train = train[train.games>0]
    for name,model in models().items():
        model.fit(train[FEATURES],train.target/train.games)
        result[name] = model.predict(other[FEATURES])
    return result


def evaluate(rows):
    past = rows[~rows.live]
    days = np.sort(past.day.unique())
    validation, calibration, test = days[[int(len(days)*p) for p in (.45,.64,.8)]]
    def earlier(cut):
        return past[past.day+past.horizon<=cut]
    valid = earlier(calibration).query("day >= @validation")
    preds = predictions(earlier(validation), valid)
    winner = min(preds,key=lambda k: np.abs(preds[k]*valid.pace-valid.target).mean())
    cal = earlier(test).query("day >= @calibration")
    hold = past[past.day>=test]
    train = earlier(calibration)
    pred = predictions(train, pd.concat([cal,hold,rows[rows.live]]))
    scores = []
    for name, rates in pred.items():
        rate = rates[len(cal):len(cal)+len(hold)]
        error = rate*hold.pace-hold.target
        scores.append(dict(model=name,mae=abs(error).mean(),rmse=np.sqrt((error**2).mean()),
                           conditional_mae=abs(rate*hold.games-hold.target).mean()))
    rates = pred[winner]
    deviations = abs(cal.target-rates[:len(cal)]*cal.games)
    radius = np.quantile(deviations,min(1,np.ceil(.8*(len(cal)+1))/len(cal)),method="higher")
    held = rates[len(cal):len(cal)+len(hold)]*hold.games
    live = rows[rows.live].copy()
    live["forecast"] = rates[len(cal)+len(hold):]*live.games
    live["lower80"] = np.where(live.games,live.forecast-radius,0)
    live["upper80"] = np.where(live.games,live.forecast+radius,0)
    trend_check = {}
    for label, group in hold[hold.games>0].groupby("trend"):
        gain = group.target/group.games - (group.recent-group.delta_fp)
        trend_check[label] = dict(rows=len(group), future_gain_rate=(gain>0).mean(),
                                  median_gain=float(gain.median()))
    return live, dict(trend_check=trend_check, selected=winner,test_rows=len(hold),test_origins=int(hold.day.nunique()),
        radius=radius,coverage=(abs(held-hold.target)<=radius).mean(),models=scores,
        boundaries=[str(pd.Timestamp("1970-01-01")+pd.Timedelta(days=int(d)))[:10] for d in (validation,calibration,test)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db",type=Path,default=Path("data/fantasy.sqlite"))
    parser.add_argument("--out",type=Path,default=Path("data/forecasts"))
    args=parser.parse_args()
    now=datetime.now(ZoneInfo("America/New_York"))
    today=now.date().toordinal()-datetime(1970,1,1).toordinal()
    with sqlite3.connect(args.db.resolve().as_uri()+"?mode=ro",uri=True) as db:
        snap=db.execute("SELECT id,scoring_json FROM league_snapshots WHERE league_id=1099215579 AND team_id=5 AND season=2027 ORDER BY observed_at DESC LIMIT 1").fetchone()
        if not snap:
            parser.error("Sync the private league first")
        games=pd.read_sql("SELECT * FROM games WHERE listed",db)
        if games.loc[games.final==1,"box_fetched_at"].isna().any():
            parser.error("Sync missing final box scores first")
        games["day"]=pd.to_datetime(games.tipoff,utc=True).dt.tz_convert("America/New_York").dt.date.map(lambda d:d.toordinal()-719163)
        if ((games.day==today) & (~games.status.isin(["STATUS_SCHEDULED","STATUS_POSTPONED","STATUS_CANCELED"]))).any():
            parser.error("Run the daily forecast before the first game")
        players=pd.read_sql("SELECT * FROM player_games",db).merge(games[["game_id","season","day"]]).sort_values("day")
        players["fp"]=score(players,json.loads(snap[1]))
        pool=pd.read_sql("SELECT player_id,status AS availability,injury_status FROM fantasy_players WHERE snapshot_id=?",db,params=(snap[0],))
        injuries=pd.read_sql("SELECT player_id,status AS report FROM injuries WHERE snapshot_id=(SELECT max(id) FROM injury_snapshots WHERE season=2027) ORDER BY reported_at DESC",db).drop_duplicates("player_id")
    dataset=samples(games,players,today)
    outputs=[]
    report={}
    for h,rows in dataset.groupby("horizon"):
        live,report[int(h)]=evaluate(rows)
        outputs.append(live)
    out=pd.concat(outputs).merge(pool,on="player_id",how="inner").merge(injuries,on="player_id",how="left")
    out["injury_review"]=out.report.notna() | (~out.injury_status.fillna("UNKNOWN").isin(["ACTIVE","NORMAL","HEALTHY"]))
    out["if_next_game_missed"] = out.forecast * (out.games-1).clip(lower=0)/out.games.clip(lower=1)
    out["as_of_date"] = now.date().isoformat()
    out["emerging_candidate"]=(out.trend=="supported rise") & ~out.injury_review & out.availability.isin(["FREEAGENT","WAIVERS"])
    args.out.mkdir(parents=True,exist_ok=True)
    out.drop(columns=["target","live"]).sort_values(["horizon","forecast"],ascending=[True,False]).to_csv(args.out/"players.csv",index=False)
    (args.out/"evaluation.json").write_text(json.dumps(report,indent=2))
    print(json.dumps(report,indent=2),flush=True)

if __name__=="__main__":
    main()
