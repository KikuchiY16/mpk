"""
1開催日ぶんの監視を1ジョブで回す(GitHub Actions用)。cronは遅延するので、朝に起動して
最終レース(または --until)まで自分でループし、各レースの発走N分前(既定 15,5)に1回ずつ判定する。

  python -m monitor.run_day --dry_run                       # 今日(JST)、シートに書かない
  python -m monitor.run_day --until 13:00 --min_racenum 1   # 午前だけ
  python -m monitor.run_day --youtube_video_id XXXXXXXXXXX  # YouTubeチャットも併用

シート出力は環境変数 GOOGLE_SERVICE_ACCOUNT_JSON / SHEET_ID があるときだけ(無ければドライラン)。
ログにはコメント本文を出さない(公開リポジトリ)。印(馬番+記号)だけ出す。
"""
import argparse
import os
import time
from argparse import Namespace
from datetime import datetime, timedelta

import pandas as pd
import requests

from monitor import bbs_watch, notify, sheet_out, yahoo_lite, youtube_watch


def jst_now():
    return datetime.now()  # ワークフローで TZ=Asia/Tokyo を設定する前提


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--date", default=None, help="YYYY-MM-DD(省略時は今日)")
    ap.add_argument("--until", default=None, help="HH:MM。これを過ぎたら終了(6時間制限の分割用)")
    ap.add_argument("--min_racenum", type=int, default=1)
    ap.add_argument("--checkpoints", default="15,5")
    ap.add_argument("--tol_min", type=int, default=3)
    ap.add_argument("--interval", type=float, default=1.0)
    ap.add_argument("--max_requests", type=int, default=150)
    ap.add_argument("--max_age_min", type=int, default=360)
    ap.add_argument("--youtube_video_id", default=os.environ.get("YOUTUBE_VIDEO_ID", ""))
    ap.add_argument("--no_netkeiba", action="store_true")
    ap.add_argument("--dry_run", action="store_true")
    ap.add_argument("--make_schedule_only", action="store_true")
    ap.add_argument("--debug_html", action="store_true")
    args = ap.parse_args()

    today = datetime.strptime(args.date, "%Y-%m-%d").date() if args.date else jst_now().date()
    os.makedirs(bbs_watch.WORK_DIR, exist_ok=True)
    schedule = [e for e in yahoo_lite.build_schedule(today) if e["racenum"] >= args.min_racenum]
    bbs_watch._save_json(bbs_watch.SCHEDULE_PATH, schedule)
    print(f"{today}: {len(schedule)}レース (R{args.min_racenum}以上)")
    if args.make_schedule_only or not schedule:
        return
    cps = [int(x) for x in args.checkpoints.split(",")]
    until = datetime.combine(today, datetime.strptime(args.until, "%H:%M").time()) if args.until else None
    last_end = max(datetime.fromisoformat(e["post_dt"]) for e in schedule)
    dry = args.dry_run or not sheet_out.configured()
    print(f"チェックポイント={cps}分前 / シート書込={'しない(dry)' if dry else 'する'} / "
          f"YouTube={'あり' if args.youtube_video_id else 'なし'} / 終了={until or last_end}")

    if not args.youtube_video_id and not dry and jst_now() < last_end - timedelta(minutes=30):
        notify.send_once(f"no_youtube_{today}", f"【mpk】{today} の YouTube 動画IDが未設定です。"
                         "monitor.yml の日付別IDに追加するか、手動実行の youtube_video_id に入れてください(Netkeiba 監視は動いています)。")
    yt = None
    if args.youtube_video_id:
        yt = youtube_watch.ChatBuffer(args.youtube_video_id)
        yt.start()
    driver, session, state, done, blocked = None, requests.Session(), {}, set(), 0
    nb_args = Namespace(host="race", debug_html=args.debug_html, interval=args.interval,
                        max_age_min=args.max_age_min)
    try:
        while True:
            now = jst_now()
            if now > last_end + timedelta(minutes=2) or (until and now >= until):
                break
            for e in bbs_watch.select_due(schedule, cps, done, args.tol_min, now):
                done.add(e["done_key"])  # 失敗しても再試行しない(アクセス過多を避ける)
                post = datetime.fromisoformat(e["post_dt"])
                tag = f"[{e['race_id']} 発走{e['phase']}分前]"
                if not args.no_netkeiba and blocked < 3:
                    try:
                        driver = driver or bbs_watch.make_driver()
                        per_horse = bbs_watch.watch_race(e, session, driver, state, nb_args,
                                                         bbs_watch.Budget(args.max_requests))
                        rows = bbs_watch.to_rows(e, per_horse, now.isoformat(timespec="seconds"))
                        st = bbs_watch.LAST_STATS
                        print(f"{tag} netkeiba 掲示板{st.get('boards', 0)}枚 取得{st.get('parsed', 0)}件 "
                              f"新しい{st.get('fresh', 0)}件")
                        print(f"{tag} netkeiba 印: { {r['horsenum']: r['flag'] for r in rows} or 'なし' }")
                        if not dry:
                            bbs_watch.write_sheet(pd.DataFrame(rows, columns=bbs_watch.FIELDS), [e["race_id"]], "netkeiba")
                            try:  # 重みづけ検証用のログ。失敗しても本体には影響させない
                                sheet_out.append_rows(bbs_watch.LOG_TAB, bbs_watch.LOG_FIELDS,
                                                      bbs_watch.to_log_rows(e, per_horse, now.isoformat(timespec="seconds")))
                            except Exception as ex:  # noqa: BLE001
                                print(f"{tag} ログ追記失敗: {type(ex).__name__}")
                        blocked = 0
                    except bbs_watch.BlockedError as ex:
                        blocked += 1
                        print(f"{tag} netkeiba 取得失敗/ブロック兆候({blocked}回目): {str(ex)[:120]}")
                    except Exception as ex:  # noqa: BLE001
                        print(f"{tag} netkeiba 例外: {type(ex).__name__}: {str(ex)[:120]}")
                if yt:
                    try:
                        card = yahoo_lite.fetch_racecard(e["race_id"], e)
                        win = yt.window(post - timedelta(minutes=15 + e["phase"]),
                                        post - timedelta(minutes=e["phase"]) + timedelta(minutes=args.tol_min))
                        judged = youtube_watch.judge(win, card)
                        rows = [{"race_id": e["race_id"], "source": "youtube", "phase": e["phase"],
                                 "updated_at": now.isoformat(timespec="seconds"), **j} for j in judged]
                        print(f"{tag} youtube 窓{len(win)}件 印: { {r['horsenum']: r['flag'] for r in rows} or 'なし' }")
                        summ = youtube_watch.summarize(win, card, len(yt.rows))
                        print(f"{tag} youtube 要約 {summ}")
                        if not dry:
                            bbs_watch.write_sheet(pd.DataFrame(rows, columns=bbs_watch.FIELDS), [e["race_id"]], "youtube")
                            try:  # 動作確認用の要約ログ。失敗しても本体には影響させない
                                sheet_out.append_rows(bbs_watch.LOG_TAB, bbs_watch.LOG_FIELDS, [{
                                    "date": e["date"], "race_id": e["race_id"], "source": "youtube_summary",
                                    "phase": e["phase"], "horsenum": "", "n_hits": len(win), "n_red": "", "n_yellow": "",
                                    "n_weak": "", "words": summ, "logged_at": now.isoformat(timespec="seconds")}])
                            except Exception as ex:  # noqa: BLE001
                                print(f"{tag} youtube 要約ログ追記失敗: {type(ex).__name__}")
                    except Exception as ex:  # noqa: BLE001
                        print(f"{tag} youtube 例外: {type(ex).__name__}: {str(ex)[:120]}")
            time.sleep(15)
    finally:
        if yt:
            yt.stop.set()
        if driver:
            driver.quit()
    print("終了")


if __name__ == "__main__":
    main()
