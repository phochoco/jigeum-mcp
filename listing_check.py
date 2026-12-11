"""매물 확인: 판매자가 매물 글에 적은 지금찍음 기록번호를 서버가 직접 읽어 확인한다.

증명하는 것: 이 기록을 만든 사람이 그 매물 글을 고칠 수 있는 사람(그 플랫폼 계정의 주인)이라는 것.
사진 없이 계정과 기록을 묶는다. 남의 기록번호를 자기 매물에 베껴 적는 수법은
기록에 고정된 매물 주소와 구매자가 보고 있는 매물 주소를 비교해 잡는다.

읽는 곳은 아래 두 플랫폼의 공개 페이지뿐이다(다른 주소는 열지 않는다).
"""
import html
import json
import re
import time
import urllib.parse
import urllib.request

TIMEOUT = 6
UA = "Mozilla/5.0 (compatible; jigeum-listing-check/1.0)"
MAX_BYTES = 2_000_000

_BUNJANG = re.compile(r"^https?://(?:m\.|www\.)?bunjang\.co\.kr/products/(\d{4,12})(?:[/?#].*)?$", re.I)
_DAANGN = re.compile(r"^https?://(?:www\.)?daangn\.com/kr/buy-sell/([^/?#]+)/?(?:[?#].*)?$", re.I)


def listing_key(url: str | None) -> tuple[str, str] | None:
    """매물 주소를 (플랫폼, 매물 고유값)으로. 지원하지 않는 주소면 None"""
    u = (url or "").strip()
    m = _BUNJANG.match(u)
    if m:
        return ("번개장터", m.group(1))
    m = _DAANGN.match(u)
    if m:
        slug = urllib.parse.unquote(m.group(1))
        return ("당근", slug.rsplit("-", 1)[-1].lower())
    return None


def _get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return r.read(MAX_BYTES).decode("utf-8", "replace")


def _fetch(platform: str, key: str, url: str) -> tuple[str, str]:
    """(제목, 본문 텍스트)"""
    if platform == "번개장터":
        d = json.loads(_get(f"https://api.bunjang.co.kr/api/pms/v3/products-detail/{key}?viewerUid=-1"))
        p = (d.get("data") or {}).get("product") or {}
        return (p.get("name") or "", f"{p.get('name') or ''}\n{p.get('description') or ''}")
    t = _get(url if url.startswith("https://") else "https://" + url.split("://", 1)[-1])
    m = re.search(r'<meta[^>]+property="og:title"[^>]+content="([^"]*)"', t) or re.search(r"<title>([^<]*)", t)
    title = html.unescape(m.group(1)) if m else ""
    return (title, html.unescape(t))


def check(listing_url: str | None, number: str, fetch=_fetch) -> dict:
    """매물 글 안에 기록번호가 있는지. fetch는 시험용으로 바꿔 끼울 수 있다"""
    k = listing_key(listing_url)
    if not k:
        return {"결과": "확인 못 함", "이유": "당근(daangn.com/kr/buy-sell/...) 또는 번개장터(m.bunjang.co.kr/products/...) 매물 주소만 확인할 수 있습니다."}
    platform, key = k
    try:
        title, text = fetch(platform, key, listing_url.strip())
    except Exception:
        return {"결과": "확인 못 함", "플랫폼": platform,
                "이유": "매물 페이지를 열지 못했습니다(삭제됐거나 비공개이거나 플랫폼이 접속을 막았을 수 있음)."}
    num = number.upper()
    found = num in text.upper() or num.replace("-", "") in re.sub(r"[\s\-]", "", text.upper())
    out = {"결과": "매물 글에 기록번호 있음" if found else "매물 글에 기록번호 없음",
           "플랫폼": platform, "매물_제목": (title or "")[:80],
           "확인_시각": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())}
    out["뜻"] = ("이 매물 글을 고칠 수 있는 사람이 기록번호를 적었습니다. 매물을 올린 계정과 이 기록이 이어져 있습니다."
                if found else
                "매물 글에서 기록번호를 찾지 못했습니다. 판매자에게 매물 글 본문에 기록번호를 적어 달라고 하세요.")
    return out
