"""시세 파일 수집기(11-30) — 이 PC 가 켜져 있을 때 예약 작업 TarkovPricesRefresh 가 1시간마다 돌린다.

tarkov.dev json(regular·pve, 모드당 ~17MB)을 받아 플리 거래 가능 품목의 시세만 담은 prices.json(~150KB, 압축 ~70KB)을 만들고,
지난번과 수집 시각이 다르면 시세 전용 Cloudflare Pages 프로젝트(tarkov-prices)에 올린다. 사이트(guide_static PX_JS)는
가격 표가 있는 쪽에서 이 파일을 받아, 빌드 때 박아 둔 값보다 새로운 모드만 다시 계산한다.

  python scripts/prices/refresh_prices.py              # 받기 → 바뀌었으면 올리기
  python scripts/prices/refresh_prices.py --no-deploy  # 파일만 만들기
  python scripts/prices/refresh_prices.py --cache DIR  # 빌드 캐시(GUIDE_CACHE)의 json 으로 만들기(검증용, 올리지 않음)

p[id] = [PVP 24시간 평균, PVE 24시간 평균, PVP 매물 수, PVE 매물 수, PVP 최근 최저가, PVE 최근 최저가, 시즌 평균, 시즌 매물 수, 시즌 최저가] — 없으면 0.
sp·sv·ss = PVP·PVE·시즌 수집 시각(품목 중앙값).
n = "2026-12:37" — 이번 달(KST) 몇 번째 올림인지. PC 와 깃허브(pado8/tarkov-prices-sync, 밤)가 같이 센다.
"""
import argparse
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

import requests

HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
LOG = HERE / "refresh.log"
PROJECT = "tarkov-prices"
BASE = "https://json.tarkov.dev"
LIVE = f"https://{PROJECT}.pages.dev/prices.json"
# Cloudflare Pages Free "월 빌드 500" 이 직접 업로드에도 걸리는지 공식 문서로 확인 못 함(11-30) — 걸려도 사이트 배포 몫(200)이 남게
MIN_GAP_H = 1.9    # 올리기 최소 간격(시간) — 2 로 두면 1시간마다 도는 예약이 '2.0시간 전'에 걸려 3시간 주기가 됨(12-01)
SLOW_GAP_H = 2.9   # 이번 달 올린 수가 하루 평균 몫보다 앞서면 이 간격으로(24시간 2시간마다면 월 372 라 월말에 멈춤, 12-04)
MONTH_CAP = 300    # 한 달 올리기 상한(PC + 깃허브 합)
HEADERS = """/prices.json
  Access-Control-Allow-Origin: *
  Cache-Control: public, max-age=600
/*
  X-Robots-Tag: noindex
"""


def log(msg: str) -> None:
    line = f"{dt.datetime.now():%Y-%m-%d %H:%M:%S} {msg}"
    print(line)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    lines = LOG.read_text(encoding="utf-8").splitlines()
    if len(lines) > 2000:  # 로그는 최근 2,000줄만
        LOG.write_text("\n".join(lines[-1500:]) + "\n", encoding="utf-8")


def kst_month() -> str:
    return f"{dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9):%Y-%m}"


def month_share() -> float:
    """이번 달(KST)이 얼마나 지났나 0~1"""
    now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=9)
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    end = (start + dt.timedelta(days=32)).replace(day=1)
    return (now - start) / (end - start)


def live_state() -> tuple[float, int] | None:
    """올라가 있는 파일의 (나이 시간, 이번 달 올린 횟수). 못 읽으면 None — PC 와 깃허브가 같은 값을 보고 간격·월 상한을 함께 지킨다(12-04)."""
    try:
        r = requests.get(LIVE, params={"t": f"{dt.datetime.now():%Y%m%d%H%M%S}"}, timeout=60)
        r.raise_for_status()
        d = r.json()
        at = dt.datetime.strptime(d["at"], "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
        m, _, c = str(d.get("n") or "").partition(":")
        return (dt.datetime.now(dt.timezone.utc) - at).total_seconds() / 3600, int(c) if m == kst_month() and c.isdigit() else 0
    except Exception as ex:  # noqa: BLE001
        log(f"올라간 파일 확인 실패: {ex!r}")
        return None


def local_count() -> int:
    """이 기계 로그의 이번 달 올림 횟수(깃허브 러너는 로그가 없어 0)"""
    if not LOG.exists():
        return 0
    month = kst_month()
    return sum(1 for ln in LOG.read_text(encoding="utf-8").splitlines() if ln.startswith(month) and ln[20:].startswith("올림 "))


def deploy_budget(live: tuple[float, int] | None) -> str | None:
    """올려도 되면 None, 아니면 이유. 간격·월 상한은 PC + 깃허브를 합쳐서 센다."""
    if live is None:
        return "올라간 파일을 못 읽어 합계를 모름 — 다음 회차에"
    age, n = live
    n = max(n, local_count())
    if n >= MONTH_CAP:
        return f"이번 달 {n}번 올림(상한 {MONTH_CAP})"
    gap = SLOW_GAP_H if n > MONTH_CAP * month_share() else MIN_GAP_H
    if age < gap:
        return f"마지막 올림 {age:.1f}시간 전(최소 {gap}시간)"
    return None


def load(mode: str, cache: str | None) -> dict:
    if cache:
        return json.loads((Path(cache) / f"{mode}_items.json").read_text(encoding="utf-8"))["data"]["items"]
    r = requests.get(f"{BASE}/{mode}/items", timeout=180)
    r.raise_for_status()
    return r.json()["data"]["items"]


def build(reg: dict, pve: dict, sea: dict | None = None) -> dict:
    def scan(items):
        # 11-30 중앙값 — 최댓값은 몇 품목만 다시 수집돼도 '방금'이 된다(PVE 부분 재개: 6시간 안 22%, 중앙값 66시간 전). 앱·매일 점검과 같은 기준
        v = sorted(str(x.get("lastScan")) for x in items.values() if x.get("avg24hPrice") and x.get("lastScan"))
        return v[len(v) // 2] if v else ""

    def num(x):
        return round(x) if isinstance(x, (int, float)) else 0

    p = {}
    sea = sea or {}
    for iid in sorted(set(reg) | set(pve)):
        a, b, c = reg.get(iid) or {}, pve.get(iid) or {}, sea.get(iid) or {}
        if "noFlea" in ((a or b).get("types") or []):
            continue  # 플리 거래 불가 — 사이트도 플리 값을 안 쓴다
        row = [num(a.get("avg24hPrice")), num(b.get("avg24hPrice")), num(a.get("lastOfferCount")), num(b.get("lastOfferCount")),
               num(a.get("lastLowPrice")), num(b.get("lastLowPrice")),
               num(c.get("avg24hPrice")), num(c.get("lastOfferCount")), num(c.get("lastLowPrice"))]  # 12-01 시즌(pvp-season) 평균·매물·최저
        if row[0] or row[1] or row[4] or row[5]:
            p[iid] = row
    return {"v": 1, "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), "sp": scan(reg), "sv": scan(pve), "ss": scan(sea), "p": p}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-deploy", action="store_true")
    ap.add_argument("--cache")
    ap.add_argument("--force", action="store_true", help="수집 시각이 같아도 올리기")
    a = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    live = None
    if not (a.cache or a.no_deploy):  # 자료(모드당 17MB)를 받기 전에 확인
        live = live_state()
        why = None if a.force else deploy_budget(live)
        if why:
            log(f"건너뜀: {why}")
            return 0
    try:
        try:  # 시즌 시세는 없어도 된다(시즌 사이 기간·받기 실패) — ss 가 비면 사이트가 시즌 보기를 숨긴다
            sea = load("pvp-season", a.cache)
        except Exception as ex:  # noqa: BLE001
            sea = {}
            log(f"시즌 시세 받기 실패(건너뜀): {ex!r}")
        doc = build(load("regular", a.cache), load("pve", a.cache), sea)
    except Exception as ex:  # noqa: BLE001 — 받기 실패는 다음 회차에 다시
        log(f"받기 실패: {ex!r}")
        return 1
    if len(doc["p"]) < 1000:
        log(f"품목이 너무 적음({len(doc['p'])}) — 올리지 않음")
        return 1
    prev = {}
    pf = OUT / "prices.json"
    if pf.exists():
        try:
            prev = json.loads(pf.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
    same = prev.get("sp") == doc["sp"] and prev.get("sv") == doc["sv"] and prev.get("ss") == doc["ss"] and prev.get("p") == doc["p"]
    body = json.dumps(doc, separators=(",", ":"))
    if a.cache:
        (OUT / "prices.cache.json").write_text(body, encoding="utf-8")
        log(f"캐시로 만듦 {len(doc['p'])}품목 sp={doc['sp']} sv={doc['sv']}")
        return 0
    if same and not a.force:
        log(f"바뀐 것 없음 sp={doc['sp']} sv={doc['sv']} — 올리지 않음")
        return 0
    if live is not None:
        doc["n"] = f"{kst_month()}:{max(live[1], local_count()) + 1}"
        body = json.dumps(doc, separators=(",", ":"))
    pf.write_text(body, encoding="utf-8")
    (OUT / "_headers").write_text(HEADERS, encoding="utf-8")
    (OUT / "robots.txt").write_text("User-agent: *\nDisallow: /\n", encoding="utf-8")
    (OUT / "index.html").write_text('<!doctype html><meta charset="utf-8"><title>prices</title><p>tarkov.aquapado.com 시세 파일</p>', encoding="utf-8")
    if a.no_deploy:
        log(f"만듦(올리지 않음) {len(doc['p'])}품목 {len(body) // 1024}KB sp={doc['sp']} sv={doc['sv']}")
        return 0
    cmd = f'npx --yes wrangler@4 pages deploy "{OUT}" --project-name {PROJECT} --branch main --commit-dirty=true'
    r = subprocess.run(cmd, shell=True, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=600)
    ok = r.returncode == 0 and "Deployment complete" in (r.stdout + r.stderr)
    log(("올림" if ok else "올리기 실패") + f" {len(doc['p'])}품목 {len(body) // 1024}KB sp={doc['sp']} sv={doc['sv']}"
        + ("" if ok else " | " + (r.stdout + r.stderr).strip().replace("\n", " ")[-400:]))
    if not ok:
        pf.write_text(json.dumps(prev, separators=(",", ":")) if prev else "{}", encoding="utf-8")  # 다음 회차에 다시 올리게
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
