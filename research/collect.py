"""코스피 보통주 전 종목의 일봉(시고저종·거래량·거래대금)과 코스피 지수 일봉을 KIS API로 받는다.

사용: python research/collect.py <출력 폴더>
결과: daily.csv, index.csv, master.csv, log.json
"""
import csv, datetime as dt, io, json, os, sys, threading, time, zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

BASE = "https://openapi.koreainvestment.com:9443"
MASTER = "https://new.real.download.dws.co.kr/common/master/kospi_code.mst.zip"
START, TODAY = "20210101", (dt.datetime.now(dt.timezone(dt.timedelta(hours=9)))).strftime("%Y%m%d")
DEADLINE, GAP = 85 * 60, 0.13
T0 = time.time()
KEY, SECRET = os.environ["KIS_APP_KEY"], os.environ["KIS_APP_SECRET"]
lock, last = threading.Lock(), [0.0]
stats = {"calls": 0, "throttled": 0, "failed": {}}


def token():
    r = requests.post(BASE + "/oauth2/tokenP", timeout=20, json={
        "grant_type": "client_credentials", "appkey": KEY, "appsecret": SECRET})
    if r.status_code != 200:
        raise RuntimeError(f"토큰 발급 실패 HTTP {r.status_code}")
    return r.json()["access_token"]


def get(path, tr_id, params):
    err = None
    for i in range(8):
        if time.time() - T0 > DEADLINE:
            raise TimeoutError("시간 초과")
        with lock:
            wait = GAP - (time.time() - last[0])
            if wait > 0:
                time.sleep(wait)
            last[0] = time.time()
            stats["calls"] += 1
        try:
            j = requests.get(BASE + path, params=params, timeout=(5, 15), headers={
                "authorization": "Bearer " + TOKEN, "appkey": KEY, "appsecret": SECRET,
                "tr_id": tr_id, "custtype": "P"}).json()
        except Exception as e:
            err = type(e).__name__
            time.sleep(1 + i)
            continue
        if j.get("rt_cd") == "0":
            return j
        err = f"{j.get('msg_cd')} {j.get('msg1')}"
        if j.get("msg_cd") == "EGW00201":
            stats["throttled"] += 1
        time.sleep(0.5 + i)
    raise RuntimeError(err)


def history(path, tr_id, base, parse):
    """끝 날짜를 뒤로 옮겨 가며 START까지 받는다."""
    rows, end = {}, TODAY
    while end >= START:
        j = get(path, tr_id, {**base, "FID_INPUT_DATE_1": START, "FID_INPUT_DATE_2": end, "FID_PERIOD_DIV_CODE": "D"})
        page = [r for r in j.get("output2") or [] if r.get("stck_bsop_date")]
        new = {r["stck_bsop_date"]: parse(r) for r in page if r["stck_bsop_date"] not in rows}
        if not new:
            break
        rows.update(new)
        end = (dt.datetime.strptime(min(new), "%Y%m%d") - dt.timedelta(days=1)).strftime("%Y%m%d")
    return sorted(rows.items())


def master():
    raw = requests.get(MASTER, timeout=60).content
    text = zipfile.ZipFile(io.BytesIO(raw)).read("kospi_code.mst").decode("cp949")
    out = []
    for line in text.splitlines():
        head, tail = line[:-227], line[-227:]
        code, name, group = head[:9].strip(), head[21:].strip(), tail[:2]
        if group == "ST" and len(code) == 6:
            out.append((code, name, tail))
    return out


def stock(code):
    f = ("stck_oprc", "stck_hgpr", "stck_lwpr", "stck_clpr", "acml_vol", "acml_tr_pbmn", "flng_cls_code")
    try:
        return code, history("/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice", "FHKST03010100",
                             {"FID_COND_MRKT_DIV_CODE": "J", "FID_INPUT_ISCD": code, "FID_ORG_ADJ_PRC": "0"},
                             lambda r: [r.get(k, "") for k in f])
    except Exception as e:
        stats["failed"][code] = str(e)[:120]
        return code, []


if __name__ == "__main__":
    out = Path(sys.argv[1])
    out.mkdir(parents=True, exist_ok=True)
    TOKEN = token()
    ms = master()
    with open(out / "master.csv", "w", newline="", encoding="utf8") as fh:
        csv.writer(fh).writerows(ms)
    codes = [c for c, _, _ in ms if c.endswith("0")]  # 우선주(끝자리 0 아님) 제외
    print("master", len(ms), "common", len(codes), flush=True)
    idx = history("/uapi/domestic-stock/v1/quotations/inquire-daily-indexchartprice", "FHKUP03500100",
                  {"FID_COND_MRKT_DIV_CODE": "U", "FID_INPUT_ISCD": "0001"},
                  lambda r: [r.get(k, "") for k in ("bstp_nmix_oprc", "bstp_nmix_hgpr", "bstp_nmix_lwpr",
                                                    "bstp_nmix_prpr", "acml_vol", "acml_tr_pbmn")])
    with open(out / "index.csv", "w", newline="") as fh:
        csv.writer(fh).writerows([d, *v] for d, v in idx)
    print("index", len(idx), flush=True)
    n = 0
    with open(out / "daily.csv", "w", newline="") as fh, ThreadPoolExecutor(6) as ex:
        w = csv.writer(fh)
        for k, (code, rows) in enumerate(ex.map(stock, codes), 1):
            w.writerows([code, d, *v] for d, v in rows)
            n += len(rows)
            if k % 50 == 0:
                print(k, n, int(time.time() - T0), stats["calls"], stats["throttled"], len(stats["failed"]), flush=True)
    stats.update(common=len(codes), rows=n, index_rows=len(idx), seconds=int(time.time() - T0))
    (out / "log.json").write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding="utf8")
