"""heon's up / heon's down 신호 계산.

코스피 보통주 전 종목의 일봉을 KIS Open API로 받아 두 지표(0~100점)를 계산하고 docs/heon.json 을 만든다.
75점 이상이면 신호로 본다. KIS가 밤사이 마감 전 값을 줄 때가 있어, 이미 그날 값이 있어도 거래대금 상위
종목의 종가·거래대금을 다시 받아 대조하고 하나라도 다르면 새로 계산한다.

    python scripts/heon.py            # 새 종가가 있거나 저장된 값이 KIS와 다를 때만 계산
    python scripts/heon.py --force    # 무조건 다시 계산
"""
import datetime as dt
import io
import json
import math
import os
import sys
import threading
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

OUT = Path(__file__).resolve().parent.parent / "docs" / "heon.json"
BASE = "https://openapi.koreainvestment.com:9443"
MASTER = "https://new.real.download.dws.co.kr/common/master/kospi_code.mst.zip"
KST = dt.timezone(dt.timedelta(hours=9))
LINE = 75            # 신호 기준 점수
SHOW = 120           # 화면에 보여 줄 거래일 수
MIN_PRICE = 1000     # 원
MIN_TV = 3e8         # 20일 평균 거래대금(원)
MIN_DAYS = 125       # 상장 뒤 거래일 수
PROBE = 20           # 저장된 값이 맞는지 대조할 종목 수
CLOSE_HOUR = 18      # 시간외 거래까지 끝나 거래대금이 확정되는 시각


# ---------------------------------------------------------------- 지표 계산
def tail(a, i, n, least):
    s = [x for x in a[max(0, i - n + 1):i + 1] if x is not None]
    return s if len(s) >= least else None


def mean(s):
    return sum(s) / len(s)


def sd(s):
    m = mean(s)
    return math.sqrt(sum((x - m) ** 2 for x in s) / (len(s) - 1))


def corr(x, y):
    p = [(a, b) for a, b in zip(x, y) if a is not None and b is not None]
    if len(p) < 16:
        return None
    mx, my = mean([a for a, _ in p]), mean([b for _, b in p])
    sxx, syy = sum((a - mx) ** 2 for a, _ in p), sum((b - my) ** 2 for _, b in p)
    return sum((a - mx) * (b - my) for a, b in p) / math.sqrt(sxx * syy) if sxx * syy > 0 else None


def low(x, a, b):
    """a 이하 2점, b 이하 1점, 그 위 0점. 값이 없으면 1점."""
    return 1 if x is None else 2 if x <= a else 1 if x <= b else 0


def splice(rows):
    """가격제한폭(30%)을 넘는 변동은 감자·병합처럼 수정주가에 안 잡힌 일이므로 앞 가격을 맞춰 이어 붙인다."""
    f = 1.0
    out = []
    for i in range(len(rows) - 1, -1, -1):
        d, o, h, l, c, v, t = rows[i]
        out.append((d, o * f, h * f, l * f, c * f, v, t))
        if i and rows[i - 1][4] > 0 and abs(c / rows[i - 1][4] - 1) > .305:
            f *= c / rows[i - 1][4]
    return out[::-1]


def score(rows, start):
    """rows: (날짜, 시, 고, 저, 종, 거래량, 거래대금) 오래된 순. start 번째 날부터의 [(up 항목들, down 항목들)]."""
    ok = [r[5] > 0 and r[1] > 0 for r in rows]
    O, H, L = ([r[k] if g else None for r, g in zip(rows, ok)] for k in (1, 2, 3))
    C = [r[4] for r in rows]
    T = [r[6] if g and r[6] > 0 else None for r, g in zip(rows, ok)]
    R = [None] + [C[i] / C[i - 1] - 1 for i in range(1, len(C))]
    LT = [math.log(t) if t else None for t in T]
    boom, out = [False] * len(rows), []
    for i in range(max(0, start - 4), len(rows)):
        t_prev, r1 = tail(T, i - 1, 20, 16) if i else None, R[i]
        vr = T[i] / mean(t_prev) if t_prev and T[i] else None
        rng = H[i] - L[i] if H[i] is not None else 0
        wick = (H[i] - max(O[i], C[i])) / rng if rng > 0 else 0
        boom[i] = vr is not None and ((r1 is not None and abs(r1) > .07 and vr > 3) or (wick > .6 and vr > 2))
        if i < start:
            continue
        r60, t20, c20 = tail(R, i, 60, 48), tail(T, i, 20, 16), tail(C, i, 20, 16)
        h60, l60 = tail(H, i, 60, 48), tail(L, i, 60, 48)
        vol = sd(r60) if r60 else None
        cor = corr(R[i - 19:i + 1], LT[i - 19:i + 1]) if i >= 19 else None
        cv = sd(t20) / mean(t20) if t20 else None
        hi = C[i] / max(h60) - 1 if h60 else None
        lo = C[i] / min(l60) - 1 if l60 else None
        r5 = C[i] / C[i - 5] - 1 if i >= 5 else None
        s20 = sd(c20) if c20 else 0
        quiet = hi is not None and vr is not None and r1 is not None and hi > -.03 and vr < 1 and abs(r1) < .02
        broke = s20 > 0 and (C[i] - mean(c20)) / (2 * s20) < -1
        pv, pc, pt, p5 = low(vol, .020, .029), low(cor, -.03, .33), low(cv, .50, .89), low(r5, -.023, .015)
        ph = 1 if hi is None else 2 if hi > -.11 else 1 if hi > -.20 else 0
        up = [15 * pv, 10 * pc, 10 * pt, 5 * ph, 20 if quiet or broke else 0]
        dn = [17.5 * (2 - pv), 7.5 * (2 - pc), 20 if lo is not None and lo > .4 else 0, 5 * (2 - p5),
              20 if any(boom[max(0, i - 4):i + 1]) else 0]
        out.append((up, dn))
    return out


# ---------------------------------------------------------------- KIS
class KIS:
    def __init__(self):
        self.key, self.secret = os.environ["KIS_APP_KEY"], os.environ["KIS_APP_SECRET"]
        self.lock, self.last = threading.Lock(), 0.0
        for i in range(4):  # 토큰은 1분에 한 번만 발급된다
            r = requests.post(f"{BASE}/oauth2/tokenP", timeout=20, json={
                "grant_type": "client_credentials", "appkey": self.key, "appsecret": self.secret})
            if r.status_code == 200:
                self.token = r.json()["access_token"]
                return
            print("토큰 재시도", r.status_code, flush=True)
            time.sleep(65)
        raise RuntimeError("토큰 발급 실패")

    def daily(self, code, end):
        """end 이전 최대 100거래일. 오래된 순."""
        start = (dt.datetime.strptime(end, "%Y%m%d") - dt.timedelta(days=220)).strftime("%Y%m%d")
        err = None
        for i in range(7):
            with self.lock:
                wait = .15 - (time.time() - self.last)
                if wait > 0:
                    time.sleep(wait)
                self.last = time.time()
            try:
                j = requests.get(f"{BASE}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", timeout=(5, 15),
                                 params={"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_INPUT_DATE_1": start,
                                         "FID_INPUT_DATE_2": end, "FID_PERIOD_DIV_CODE": "D", "FID_ORG_ADJ_PRC": "0"},
                                 headers={"authorization": f"Bearer {self.token}", "appkey": self.key,
                                          "appsecret": self.secret, "tr_id": "FHKST03010100", "custtype": "P"}).json()
            except (requests.RequestException, ValueError) as e:
                err = type(e).__name__
                time.sleep(1 + i)
                continue
            if j.get("rt_cd") == "0":
                keys = ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol", "acml_tr_pbmn")
                rows = [(r["stck_bsop_date"], *(float(r.get(k) or 0) for k in keys))
                        for r in j.get("output2") or [] if r.get("stck_bsop_date")]
                return sorted(r for r in rows if r[4] > 0)
            err = f"{j.get('msg_cd')} {j.get('msg1')}"
            time.sleep(.5 + i)
        raise RuntimeError(f"{code}: {err}")


def names():
    raw = requests.get(MASTER, timeout=60)
    raw.raise_for_status()
    text = zipfile.ZipFile(io.BytesIO(raw.content)).read("kospi_code.mst").decode("cp949")
    out = {}
    for line in text.splitlines():
        head, rest = line[:-227], line[-227:]
        code = head[:9].strip()
        if rest[:2] == "ST" and len(code) == 6 and code.endswith("0"):  # 보통주만
            out[code] = head[21:].strip()
    return out


def eligible(rows):
    t = [r[6] for r in rows[-20:] if r[5] > 0]
    return len(t) >= 16 and rows[-1][5] > 0 and rows[-1][4] >= MIN_PRICE and mean(t) >= MIN_TV


def build(stocks, now):
    """stocks: {코드: (이름, 일봉)} → heon.json 내용"""
    latest = max(rows[-1][0] for _, rows in stocks.values())
    full = max((rows for _, rows in stocks.values() if rows[-1][0] == latest), key=len)
    dates = [r[0] for r in full][-SHOW:]
    out = []
    for code, (name, rows) in stocks.items():
        if rows[-1][0] != latest or len(rows) < MIN_DAYS or not eligible(rows):
            continue
        tv = mean([r[6] for r in rows[-20:] if r[5] > 0])
        last = [round(rows[-1][4]), round(rows[-1][6])]
        rows = splice(rows)
        first = max(60, len(rows) - SHOW)
        s = score(rows, first)
        at = {r[0]: (round(r[4]), *map(sum, x)) for r, x in zip(rows[first:], s)}
        line = [at.get(d) for d in dates]
        out.append({"code": code, "name": name, "tv": round(tv / 1e8, 1),
                    "c": [x and x[0] for x in line], "up": [x and int(x[1]) for x in line],
                    "dn": [x and x[2] for x in line], "pu": s[-1][0], "pd": s[-1][1], "last": last})
    out.sort(key=lambda x: -x["tv"])
    return {"date": latest, "made": now.strftime("%Y-%m-%d %H:%M"), "line": LINE, "dates": dates, "stocks": out}


def write(data):
    head = json.dumps({k: v for k, v in data.items() if k != "stocks"}, ensure_ascii=False)
    body = ",\n".join(json.dumps(s, ensure_ascii=False, separators=(",", ":")) for s in data["stocks"])
    OUT.write_text(f'{head[:-1]}, "stocks": [\n{body}\n]}}\n', encoding="utf8")


def stale(kis, data, latest, end):
    """저장된 결과를 새로 계산해야 하는 이유. 그대로 써도 되면 None."""
    if data["date"] < latest:
        return f"새 종가 {latest}"
    for s in data["stocks"][:PROBE]:
        row = kis.daily(s["code"], end)[-1]
        now = [round(row[4]), round(row[6])]
        if row[0] != data["date"] or s.get("last") != now:
            return f"{s['name']} 값이 다름: 저장 {s.get('last')}, KIS {now}"
    return None


def main():
    now = dt.datetime.now(KST)
    # 오늘 거래가 아직 확정되지 않았으면 어제까지만 받는다
    end = (now if now.hour >= CLOSE_HOUR else now - dt.timedelta(days=1)).strftime("%Y%m%d")
    kis = KIS()
    latest = kis.daily("005930", end)[-1][0]
    if "--force" not in sys.argv and OUT.exists():
        why = stale(kis, json.loads(OUT.read_text(encoding="utf8")), latest, end)
        if not why:
            print("이미 최신:", latest)
            return
        print("다시 계산:", why, flush=True)
    todo, stocks, failed = names(), {}, []

    def one(item):
        code, name = item
        try:
            rows = kis.daily(code, end)
            if rows and rows[-1][0] == latest and eligible(rows):
                before = (dt.datetime.strptime(rows[0][0], "%Y%m%d") - dt.timedelta(days=1)).strftime("%Y%m%d")
                return code, name, kis.daily(code, before) + rows
        except RuntimeError as e:
            failed.append(str(e))
        return code, name, None

    with ThreadPoolExecutor(4) as ex:
        for code, name, rows in ex.map(one, todo.items()):
            if rows:
                stocks[code] = (name, rows)
    print("종목", len(todo), "계산 대상", len(stocks), "실패", len(failed), failed[:5], flush=True)
    if len(failed) > len(todo) * .05 or len(stocks) < 200:
        raise SystemExit("받지 못한 종목이 많아 이전 결과를 그대로 둡니다")
    data = build(stocks, now)
    write(data)
    print(data["date"], "상승 신호", sum(s["up"][-1] >= LINE for s in data["stocks"]),
          "하락 신호", sum(s["dn"][-1] >= LINE for s in data["stocks"]))


if __name__ == "__main__":
    main()
