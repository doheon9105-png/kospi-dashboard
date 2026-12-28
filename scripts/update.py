"""코스피 대시보드 갱신 스크립트.

한국투자증권(KIS) Open API에서 지수·업종·순위·종목 시세와 주간 이력을 받아
state/*.json 을 갱신하고 docs/index.html 을 다시 만든다.

- 환경변수 KIS_APP_KEY, KIS_APP_SECRET 이 없으면 데이터는 받지 않고
  state/ 에 저장된 마지막 값으로 페이지만 다시 만든다.
- 어느 한 부분이 실패해도 그 부분만 이전 값을 유지하고 나머지는 갱신한다.
"""
import json
import os
import sys
import time
import datetime as dt
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state"
BASE = os.environ.get("KIS_BASE_URL", "https://openapi.koreainvestment.com:9443")
KST = dt.timezone(dt.timedelta(hours=9))
NOW = dt.datetime.now(KST)
TODAY = NOW.strftime("%Y%m%d")
WARN = []
START = time.time()
DEADLINE = 12 * 60  # 초. 이 시간이 지나면 받기를 멈추고 받은 데이터로 페이지를 만든다
FAILS = {"streak": 0}


def warn(msg):
    WARN.append(msg)
    print("WARN:", msg, file=sys.stderr)


def load(name):
    return json.loads((STATE / name).read_text(encoding="utf8"))


def save(name, obj):
    (STATE / name).write_text(json.dumps(obj, ensure_ascii=False), encoding="utf8")


def num(x, default=0.0):
    try:
        return float(str(x).replace(",", ""))
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- KIS client
class KIS:
    def __init__(self, key, secret):
        self.key, self.secret = key, secret
        self.s = requests.Session()
        r = None
        for i in range(6):  # 토큰은 1분에 한 번만 발급된다. heon.py와 겹치거나 접속이 안 되면 기다렸다 다시 받는다
            try:
                r = self.s.post(f"{BASE}/oauth2/tokenP", json={
                    "grant_type": "client_credentials", "appkey": key, "appsecret": secret}, timeout=(20, 30))
            except requests.RequestException as e:
                print("토큰 접속 실패, 다시 시도", i + 1, e.__class__.__name__, flush=True)
                if i == 5:
                    raise
                time.sleep(30 + 30 * i)
                continue
            if "EGW00133" not in r.text:
                break
            time.sleep(65)
        if r.status_code != 200:
            raise RuntimeError(f"HTTP {r.status_code} {r.text[:200]}")
        self.token = r.json()["access_token"]
        self.last = 0.0
        self.lock = threading.Lock()

    def get(self, path, tr_id, params, tries=5):
        if time.time() - START > DEADLINE:
            raise TimeoutError("시간 초과로 건너뜀")
        if FAILS["streak"] >= 15:
            raise RuntimeError("연속 실패가 많아 건너뜀")
        try:
            j = self._get(path, tr_id, params, tries)
            FAILS["streak"] = 0
            return j
        except Exception:
            FAILS["streak"] += 1
            raise

    def _get(self, path, tr_id, params, tries):
        for i in range(tries):
            with self.lock:  # 초당 약 5건으로 제한 (신규 앱키는 한도가 더 낮다)
                wait = 0.2 - (time.time() - self.last)
                if wait > 0:
                    time.sleep(wait)
                self.last = time.time()
            try:
                r = self.s.get(BASE + path, params=params, timeout=(5, 10), headers={
                    "content-type": "application/json; charset=utf-8",
                    "authorization": f"Bearer {self.token}",
                    "appkey": self.key, "appsecret": self.secret,
                    "tr_id": tr_id, "custtype": "P"})
                j = r.json()
            except Exception as e:  # network / json
                if i == tries - 1:
                    raise
                time.sleep(1 + i)
                continue
            if j.get("rt_cd") == "0":
                return j
            if j.get("msg_cd") == "EGW00201" and i < tries - 1:  # 초당 호출 초과
                time.sleep(1 + i)
                continue
            raise RuntimeError(f"{tr_id} {j.get('msg_cd')} {j.get('msg1')}")

    # 업종(지수) 현재가
    def index_price(self, code):
        o = self.get("/uapi/domestic-stock/v1/quotations/inquire-index-price", "FHPUP02100000",
                     {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code})["output"]
        return {"price": num(o.get("bstp_nmix_prpr")), "change_rate": num(o.get("bstp_nmix_prdy_ctrt")),
                "advances": int(num(o.get("ascn_issu_cnt"))), "unchanged": int(num(o.get("stnr_issu_cnt"))),
                "declines": int(num(o.get("down_issu_cnt"))), "trading_value": num(o.get("acml_tr_pbmn")),
                "year_high": num(o.get("dryy_bstp_nmix_hgpr"))}

    # 업종(지수) 일/주 차트
    def index_chart(self, code, period, start):
        j = self.get("/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", "FHKUP03500100",
                     {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                      "FID_INPUT_DATE_2": TODAY, "FID_PERIOD_DIV_CODE": period})
        rows = [(r["stck_bsop_date"], num(r["bstp_nmix_prpr"])) for r in j.get("output2", [])
                if r.get("stck_bsop_date") and num(r.get("bstp_nmix_prpr"))]
        return sorted(rows)

    # 종목 현재가
    def quote(self, code):
        o = self.get("/uapi/domestic-stock/v1/quotations/inquire-price", "FHKST01010100",
                     {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code})["output"]
        return {"price": num(o.get("stck_prpr")), "chg": num(o.get("prdy_ctrt")), "cap": num(o.get("hts_avls")),
                "tv": num(o.get("acml_tr_pbmn"))}

    # 종목 주간 차트 (종가, 거래대금)
    def stock_weekly(self, code, start):
        j = self.get("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100",
                     {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                      "FID_INPUT_DATE_2": TODAY, "FID_PERIOD_DIV_CODE": "W", "FID_ORG_ADJ_PRC": "0"})
        rows = [(r["stck_bsop_date"], num(r["stck_clpr"]), num(r.get("acml_tr_pbmn")))
                for r in j.get("output2", []) if r.get("stck_bsop_date") and num(r.get("stck_clpr"))]
        return sorted(rows)

    def fluctuation(self, sort):  # sort "0" 상승률, "1" 하락률
        j = self.get("/uapi/domestic-stock/v1/ranking/fluctuation", "FHPST01700000", {
            "fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20170", "fid_input_iscd": "0001",
            "fid_rank_sort_cls_code": sort, "fid_input_cnt_1": "0", "fid_prc_cls_code": "0",
            "fid_input_price_1": "", "fid_input_price_2": "", "fid_vol_cnt": "", "fid_trgt_cls_code": "0",
            "fid_trgt_exls_cls_code": "0", "fid_div_cls_code": "0", "fid_rsfl_rate1": "", "fid_rsfl_rate2": ""})
        return [[r["hts_kor_isnm"], num(r["stck_prpr"]), num(r["prdy_ctrt"])] for r in j.get("output", [])]

    def trading_value_rank(self):
        j = self.get("/uapi/domestic-stock/v1/quotations/volume-rank", "FHPST01710000", {
            "FID_COND_MRKT_DIV_CODE": "J", "FID_COND_SCR_DIV_CODE": "20171", "FID_INPUT_ISCD": "0001",
            "FID_DIV_CLS_CODE": "0", "FID_BLNG_CLS_CODE": "3", "FID_TRGT_CLS_CODE": "111111111",
            "FID_TRGT_EXLS_CLS_CODE": "0000000000", "FID_INPUT_PRICE_1": "", "FID_INPUT_PRICE_2": "",
            "FID_VOL_CNT": "", "FID_INPUT_DATE_1": ""})
        return [[r["hts_kor_isnm"], num(r["acml_tr_pbmn"]), num(r["prdy_ctrt"])] for r in j.get("output", [])]

    def market_cap_rank(self):
        j = self.get("/uapi/domestic-stock/v1/ranking/market-cap", "FHPST01740000", {
            "fid_input_price_2": "", "fid_cond_mrkt_div_code": "J", "fid_cond_scr_div_code": "20174",
            "fid_div_cls_code": "0", "fid_input_iscd": "0001", "fid_trgt_cls_code": "0",
            "fid_trgt_exls_cls_code": "0", "fid_input_price_1": "", "fid_vol_cnt": ""})
        return [[r["hts_kor_isnm"], num(r["stck_prpr"]), num(r["prdy_ctrt"]), num(r["stck_avls"])]
                for r in j.get("output", [])]

    def news(self):
        j = self.get("/uapi/domestic-stock/v1/quotations/news-title", "FHKST01011800", {
            "FID_NEWS_OFER_ENTP_CODE": "", "FID_COND_MRKT_CLS_CODE": "", "FID_INPUT_ISCD": "",
            "FID_TITL_CNTT": "", "FID_INPUT_DATE_1": "", "FID_INPUT_HOUR_1": "", "FID_RANK_SORT_CLS_CODE": "",
            "FID_INPUT_SRNO": ""})
        out = []
        for r in j.get("output", []):
            title = (r.get("hts_pbnt_titl_cntt") or "").strip()
            if title and not any(w in title for w in ("부고", "주주명부", "명의개서")):
                out.append([r.get("data_tm", ""), title])
        return out[:14]


STEPS = {}


def step(name, fn):
    t0 = time.time()
    try:
        fn()
        STEPS[name] = "ok"
        print(f"ok: {name} ({time.time() - t0:.1f}s)", flush=True)
    except Exception as e:
        STEPS[name] = f"실패: {e}"[:300]
        warn(f"{name}: {e}")


# ---------------------------------------------------------------- update
def update(kis):
    U = json.loads((ROOT / "config" / "universe.json").read_text(encoding="utf8"))
    M = load("market.json")
    D, S = M["DATA"], M["S"]
    F = load("flow.json")
    MAP = load("map.json")
    quotes = {}

    def q(code):
        if code not in quotes:
            quotes[code] = kis.quote(code)
        return quotes[code]

    def prefetch(fn, keys):
        """여러 건을 동시에 요청한다(응답 지연을 겹치게). 실패한 건은 결과에서 빠진다."""
        out = {}

        def one(k):
            try:
                return k, fn(k)
            except Exception as e:
                return k, e
        with ThreadPoolExecutor(max_workers=4) as ex:
            for k, v in ex.map(one, keys):
                if not isinstance(v, Exception):
                    out[k] = v
        # 실패한 건은 천천히 한 번 더
        for k in keys:
            if k in out:
                continue
            time.sleep(0.5)
            k2, v = one(k)
            if isinstance(v, Exception):
                warn(f"{k}: {v}")
            else:
                out[k] = v
        return out

    def s_idx():
        for name, code in (("KOSPI", "0001"), ("KOSDAQ", "1001"), ("KOSPI200", "2001")):
            S["idx"][name] = kis.index_price(code)
    step("지수", s_idx)

    def s_daily():
        rows = kis.index_chart("0001", "D", (NOW - dt.timedelta(days=160)).strftime("%Y%m%d"))
        merged = {d: v for d, v in D["daily"]}
        merged.update({d: v for d, v in rows})
        D["daily"] = [[d, merged[d]] for d in sorted(merged)][-100:]
        # 작년 말 종가: 해가 바뀌면 이력에서 찾는다
        y = NOW.year
        if S.get("pyeYear") != y:
            prev = [v for d, v in sorted(merged.items()) if d < f"{y}0101"]
            if prev and S.get("pyeYear", y - 1) < y:
                S["prevYearEnd"] = prev[-1]
                S["pyeYear"] = y
    step("일봉", s_daily)

    def s_weekly():
        rows = kis.index_chart("0001", "W", (NOW - dt.timedelta(days=450)).strftime("%Y%m%d"))
        merged = {d: v for d, v in D["weekly"]}
        merged.update({d: v for d, v in rows})
        D["weekly"] = [[d, merged[d]] for d in sorted(merged)][-60:]
    step("주봉", s_weekly)

    def s_sectors():
        names = [n for n, _ in S["sectors"]]
        out = []
        for name, code in zip(names, U["sectorCodes"]):
            out.append([name, kis.index_price(code)["change_rate"]])
        S["sectors"] = out
    step("업종", s_sectors)

    def s_rank():
        g = sorted(kis.fluctuation("0"), key=lambda r: -r[2])[:10]
        lo = sorted(kis.fluctuation("1"), key=lambda r: r[2])[:10]
        if g:
            S["gain"] = g
        if lo:
            S["lose"] = lo
    step("등락률 순위", s_rank)

    def s_tv():
        r = kis.trading_value_rank()[:10]
        if r:
            S["tv"] = r
    step("거래대금 순위", s_tv)

    def s_cap():
        r = kis.market_cap_rank()[:30]
        if r:
            S["cap"] = r
    step("시총 순위", s_cap)

    def s_news():
        r = kis.news()
        if r:
            S["news"] = r
    step("뉴스", s_news)

    def s_prefetch():
        codes = set(U["codes"][n] for t in U["themes"] for n in t["s"])
        codes |= set(c for c, _, _ in U["mapStocks"])
        codes |= set(U["codes"][n] for t in U["flowThemes"] for n in t["s"])
        quotes.update(prefetch(kis.quote, sorted(c for c in codes if c not in quotes)))
    step("종목 시세 일괄", s_prefetch)

    def s_themes():
        out = []
        for t in U["themes"]:
            ss = []
            for n in t["s"]:
                try:
                    x = q(U["codes"][n])
                    ss.append([n, x["chg"], x["price"]])
                except Exception as e:
                    warn(f"테마 {n}: {e}")
            if ss:
                out.append({"g": t["g"], "n": t["n"], "a": round(sum(s[1] for s in ss) / len(ss), 2), "s": ss})
        if len(out) >= len(U["themes"]) * 0.8:
            D["themes"] = out
    step("테마", s_themes)

    def s_map():
        sec = {}
        got = 0
        for code, name, sname in U["mapStocks"]:
            try:
                x = q(code)
                if x["cap"] > 0:
                    sec.setdefault(sname, []).append([name, x["chg"], x["cap"]])
                    got += 1
            except Exception as e:
                warn(f"지도 {name}: {e}")
        if got < len(U["mapStocks"]) * 0.8:
            raise RuntimeError(f"지도 종목 {got}개만 받음")
        out = []
        for k, a in sec.items():
            a.sort(key=lambda r: -r[2])
            cap = sum(r[2] for r in a)
            out.append({"n": k, "cap": cap, "chg": round(sum(r[1] * r[2] for r in a) / cap, 2), "st": a})
        out.sort(key=lambda s: -s["cap"])
        kospi = S["idx"]["KOSPI"]["price"]
        MAP["rest"]["cap"] = round(MAP["rest"]["cap"] * kospi / MAP.get("kospiAtSeed", kospi))
        MAP["kospiAtSeed"] = kospi
        MAP["sectors"] = out
        MAP["live"] = got
        MAP["liveCap"] = sum(s["cap"] for s in out)
        MAP["asof"] = NOW.strftime("%Y-%m-%d %H:%M")
    step("시총 지도", s_map)

    def s_flow():
        start = (NOW - dt.timedelta(days=105)).strftime("%Y%m%d")
        names = sorted(set(n for t in U["flowThemes"] for n in t["s"]))
        got = prefetch(lambda n: kis.stock_weekly(U["codes"][n], start), names)
        hist = {}
        for n, rows in got.items():
            if len(rows) >= 14:
                hist[n] = rows[-14:]
            else:
                warn(f"주간 이력 부족 {n} {len(rows)}")
        if not hist:
            raise RuntimeError("주간 이력 없음")
        dates = max(hist.values(), key=len)
        weeks = [d for d, _, _ in dates]
        # 코스피 주봉: 같은 주 시작일로 맞추고, 없으면 그 주 안의 값을 쓴다
        wk = dict((d, v) for d, v in D["weekly"])
        kseries = []
        for d in weeks:
            v = wk.get(d)
            if v is None:
                cands = [x for x in sorted(wk) if x <= (dt.datetime.strptime(d, "%Y%m%d") + dt.timedelta(days=6)).strftime("%Y%m%d") and x >= d]
                v = wk[cands[-1]] if cands else None
            kseries.append(v)
        kseries[-1] = S["idx"]["KOSPI"]["price"] or kseries[-1]
        for i in range(len(kseries)):
            if kseries[i] is None:
                kseries[i] = kseries[i - 1] if i else next(v for v in kseries if v)
        stocks = {}
        for n, rows in hist.items():
            c = [r[1] for r in rows]
            tv = [r[2] for r in rows]
            try:
                capn = q(U["codes"][n])["cap"]
            except Exception as e:
                warn(f"시총 {n}: {e}")
                capn = 0
            if not capn:
                continue
            early, late = sum(tv[0:4]) / 4, sum(tv[9:13]) / 4
            stocks[n] = {"r3": c[-1] / c[0] - 1, "r4": c[-1] / c[9] - 1, "tv": (late / early - 1) if early else 0,
                         "cap": capn, "cap0": capn * c[0] / c[-1], "tvE": early, "tvL": late,
                         "idx": [round(x / c[0] * 100, 1) for x in c]}
        totE = sum(s["tvE"] for s in stocks.values()) or 1
        totL = sum(s["tvL"] for s in stocks.values()) or 1
        themes = []
        for t in U["flowThemes"]:
            L = [stocks[n] for n in t["s"] if n in stocks]
            if not L:
                continue
            c1 = sum(s["cap"] for s in L)
            c0 = sum(s["cap0"] for s in L)
            E = sum(s["tvE"] for s in L)
            La = sum(s["tvL"] for s in L)
            idx = [round(sum(s["cap0"] * s["idx"][i] / 100 for s in L) / c0 * 100, 1) for i in range(14)]
            themes.append({"g": t["g"], "n": t["n"], "s": [n for n in t["s"] if n in stocks],
                           "r3": round(c1 / c0 - 1, 4), "r4": round(idx[-1] / idx[9] - 1, 4),
                           "dcap": round((c1 - c0) / 1e4, 1), "cap": round(c1 / 1e4, 1),
                           "tv": round(La / E - 1, 4) if E else 0, "shE": round(E / totE, 4),
                           "shL": round(La / totL, 4), "idx": idx})
        k = kseries
        F.update({"weeks": [f"{d[4:6]}.{d[6:8]}" for d in weeks], "kospi": [round(x / k[0] * 100, 1) for x in k],
                  "k3": round(k[-1] / k[0] - 1, 4), "k4": round(k[-1] / k[9] - 1, 4),
                  "kospiNow": k[-1], "kospi0": k[0], "themes": themes,
                  "stocks": {n: {"r3": round(s["r3"], 4), "r4": round(s["r4"], 4), "tv": round(s["tv"], 4),
                                 "cap": round(s["cap"] / 1e4, 1), "idx": s["idx"]} for n, s in stocks.items()},
                  "asof": NOW.strftime("%Y-%m-%d %H:%M")})
    step("3개월 자금 흐름", s_flow)

    def s_wx():
        j = requests.get("https://api.open-meteo.com/v1/forecast", timeout=10, params={
            "latitude": 37.5665, "longitude": 126.978, "current": "temperature_2m,weather_code,is_day",
            "timezone": "Asia/Seoul"}).json()["current"]
        S["wx"] = {"code": j["weather_code"], "is_day": j["is_day"], "temp": j["temperature_2m"]}
    step("서울 날씨", s_wx)

    # 이번 주 주봉 마지막 값은 현재가로
    if D["weekly"] and S["idx"]["KOSPI"].get("price"):
        D["weekly"][-1][1] = S["idx"]["KOSPI"]["price"]
    D["asof"] = NOW.strftime("%Y-%m-%d %H:%M")
    save("market.json", {"DATA": D, "S": S})
    save("flow.json", F)
    save("map.json", MAP)


# ---------------------------------------------------------------- build
def build():
    U = json.loads((ROOT / "config" / "universe.json").read_text(encoding="utf8"))
    M = load("market.json")
    D, S = M["DATA"], dict(M["S"])
    S["map"] = load("map.json")
    S["sectorCodes"] = [[c] for c in U["sectorCodes"]]
    S["news"] = sorted(S["news"], key=lambda x: x[0], reverse=True)
    F = load("flow.json")
    dump = lambda o: json.dumps(o, ensure_ascii=False).replace("<", "\\u003c")
    html = (ROOT / "template" / "index.tpl.html").read_text(encoding="utf8")
    html = html.replace("__DATA__", dump(D)).replace("__STATIC__", dump(S)).replace("__FLOW__", dump(F))
    out = ROOT / "docs"
    out.mkdir(exist_ok=True)
    (out / "index.html").write_text(html, encoding="utf8")
    (out / ".nojekyll").write_text("", encoding="utf8")
    print("built docs/index.html", len(html))


def main():
    key, secret = os.environ.get("KIS_APP_KEY"), os.environ.get("KIS_APP_SECRET")
    if key and secret and "--build-only" not in sys.argv:
        try:
            kis = KIS(key, secret)
        except Exception as e:
            warn(f"토큰 발급 실패: {e}")
            STEPS["토큰"] = f"실패: {e}"[:300]
            kis = None
        if kis:
            STEPS["토큰"] = "ok"
            print("ok: 토큰", flush=True)
            update(kis)
    else:
        print("KIS 키가 없어 저장된 데이터로 페이지만 만듭니다.")
    build()
    (STATE / "last_run.json").write_text(json.dumps({
        "time": NOW.strftime("%Y-%m-%d %H:%M"), "seconds": round(time.time() - START),
        "has_key": bool(key and secret), "steps": STEPS, "warnings": WARN[:80]}, ensure_ascii=False, indent=1), encoding="utf8")
    if WARN:
        print(f"{len(WARN)}건 경고", file=sys.stderr)
    # 키가 있는데 지수부터 실패하면 실패로 표시해 알림을 받게 한다
    if key and any(w.startswith(("토큰", "지수:")) for w in WARN):
        sys.exit(1)


if __name__ == "__main__":
    main()
