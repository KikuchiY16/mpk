"""接続確認(最初に1回だけ流す): GitHub Actionsのランナーから各サイトに繋がるかを見る。
ログに出すのはステータスと件数だけ。

  python -m monitor.probe [netkeiba_race_id(12桁)] [horse_id] [youtube_video_id]
"""
import re
import sys
from datetime import datetime

import requests

from monitor import bbs_watch, yahoo_lite, yt_chat

H = {"User-Agent": "Mozilla/5.0", "Accept-Language": "ja"}


def check(name, fn):
    try:
        print(f"[OK ] {name}: {fn()}")
        return True
    except Exception as e:  # noqa: BLE001
        print(f"[NG ] {name}: {type(e).__name__}: {str(e)[:150]}")
        return False


def main():
    nk_race = sys.argv[1] if len(sys.argv) > 1 else "202608040711"
    nk_horse = sys.argv[2] if len(sys.argv) > 2 else "2023105825"
    video = sys.argv[3] if len(sys.argv) > 3 else "gFRtAAmiFbE"
    ok = []
    ok.append(check("Yahoo 日程", lambda: f"{len(yahoo_lite.build_schedule(datetime.now().date()))}レース(今日)"))

    def shutuba():
        r = requests.get(bbs_watch.SHUTUBA_URL.format(host="race", race_id=nk_race), headers=H, timeout=20)
        return f"HTTP {r.status_code}, {len(r.text)}文字, 馬リンク{len(re.findall('/horse/', r.text))}"
    ok.append(check("Netkeiba 出馬表(requests)", shutuba))

    def board():
        d = bbs_watch.make_driver()
        try:
            h1 = bbs_watch.fetch_board_html(d, bbs_watch.HORSE_BOARD_URL.format(horse_id=nk_horse), wait_sec=15)
            h2 = bbs_watch.fetch_board_html(d, bbs_watch.RACE_BOARD_URL.format(host="race", race_id=nk_race), wait_sec=15)
        finally:
            d.quit()
        return f"馬掲示板 {len(bbs_watch.parse_comments(h1))}件 / レース掲示板 {len(bbs_watch.parse_comments(h2))}件"
    ok.append(check("Netkeiba 掲示板(Selenium)", board))

    def diag():  # ブロック診断: 短い応答の中身(公開の案内ページ)を先頭だけ出す
        out = []
        for name, url in (("馬掲示板", bbs_watch.HORSE_BOARD_URL.format(horse_id=nk_horse)),
                          ("出馬表", bbs_watch.SHUTUBA_URL.format(host="race", race_id=nk_race))):
            r = requests.get(url, headers=H, timeout=20)
            body = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", r.text))[:300]
            out.append(f"{name}: HTTP {r.status_code} len={len(r.text)} server={r.headers.get('server')} "
                       f"via={r.headers.get('via')} body='{body}'")
        d = bbs_watch.make_driver()  # Seleniumで開いた時の中身(短い応答のときだけ全文)
        try:
            d.get(bbs_watch.HORSE_BOARD_URL.format(horse_id=nk_horse))
            html = d.page_source
            out.append(f"Selenium: len={len(html)} url={d.current_url} title={d.title!r} "
                       f"body={re.sub(chr(10), ' ', html[:900]) if len(html) < 3000 else '(長いので省略)'}")
        finally:
            d.quit()
        return " || ".join(out)
    check("Netkeiba ブロック診断", diag)

    def diag2():  # requestsで取れるHTMLにコメントが入っているか / コメントAPIの手がかり
        t = requests.get(bbs_watch.HORSE_BOARD_URL.format(horse_id=nk_horse), headers=H, timeout=20).text
        soup = bbs_watch.bs4.BeautifulSoup(t, "html.parser")
        box = soup.find(id="Comment_List")
        txt = " ".join(box.stripped_strings)[:200] if box else None
        scripts = [x.get("src") for x in soup.find_all("script") if x.get("src") and "bbs" in x.get("src")]
        api = sorted(set(re.findall(r"[\w./:-]*bbs[\w./:?=&-]*", " ".join(x.get_text() for x in soup.find_all("script")))))[:15]
        return (f"Comment_List={'あり' if box else 'なし'} 中身={txt!r} 件数表記={len(re.findall(r'\[\d+\]', t))} "
                f"bbs系script={scripts[:6]} bbs系URL断片={api}")
    check("Netkeiba requests版の構造", diag2)

    def diag3():  # 生HTMLからbbs関連のURL断片とscriptのURLを拾う
        t = requests.get(bbs_watch.HORSE_BOARD_URL.format(horse_id=nk_horse), headers=H, timeout=20).text
        frag = sorted(set(re.findall(r"[\w./:?=&%-]{0,40}bbs[\w./:?=&%-]{0,60}", t)))[:25]
        srcs = re.findall(r"<script[^>]+src=[\"']([^\"']+)", t)[:20]
        return f"bbs断片={frag} || script={srcs}"
    check("Netkeiba 生HTMLのbbs手がかり", diag3)

    def yt():
        n = 0
        for _ in yt_chat.LiveChat(video).messages():
            n += 1
            if n >= 5:
                break
        return f"{n}件取得"
    ok.append(check("YouTube ライブチャット", yt))
    sys.exit(0 if all(ok) else 1)


if __name__ == "__main__":
    main()
