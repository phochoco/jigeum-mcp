"""지금찍음: 중고거래 촬영 기록 보관.

기록 하나 = 판매 정보(발급 때 고정) + 링크 카메라로 받은 사진 두 장(기본 1, 서버가 무작위로 고른 추가 1)
+ 서버 기준 시각. 사진만 보고 AI 생성 여부를 가리지 않는다. 사진이 들어온 과정을 남길 뿐이다.

- 공개 기록번호(XXXX-XXXX): 누구나 조회
- 관리키: 판매자만. 촬영, 일회용 확인 코드 발급, 취소
- 일회용 확인 코드: 6자리, 3분, 한 번 쓰면 끝. 번호를 베낀 사람은 코드를 낼 수 없다
"""
import hashlib
import hmac
import io
import json
import os
import re
import secrets
import threading
import time
from datetime import datetime, timezone, timedelta

from PIL import Image, ImageOps

try:  # 같은 폴더의 기존 모듈(사진 사실 읽기, 모양 지문). 없으면 그 검사만 건너뛴다
    import photo_check as pc
except Exception:  # pragma: no cover
    pc = None
try:
    import photo_compare as cmp
except Exception:  # pragma: no cover
    cmp = None

STATE = os.path.join(os.environ.get("STATE_DIR", "/var/lib/bemyagent"), "jigeum")
KST = timezone(timedelta(hours=9))

SESSION_MIN = 30          # 촬영 링크 유효 시간(분)
EXTRA_MIN = 2             # 추가 촬영 요청 뒤 두 번째 사진을 받는 시간(분). 짧을수록 그사이 사진을 만들어 내기 어렵다
OPEN_HOURS = 24           # 매물 공개용 기록 유효 시간
BUYER_MIN = 30            # 구매자 요청용 기록 유효 시간(분)
CODE_SEC = 180            # 일회용 확인 코드 유효 시간(초)
CODE_TRIES = 30           # 10분 안에 틀린 코드가 이만큼 들어오면 코드 확인을 잠시 막는다(무작위 대입 방지)
CODE_GRACE = 90           # 같은 코드를 이 시간(초) 안에 다시 확인하면 방금 확인한 것으로 본다(도구 재호출 대비)
KEEP_DAYS = 7             # 만료·취소 뒤 사진과 기록을 지우기까지
FP_KEEP_DAYS = 90
MAX_BYTES = 30 * 1024 * 1024
ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"   # 0/O, 1/I 제외
LOCK = threading.RLock()   # 도구는 스레드에서 돌 수 있다. 기록을 읽고 고쳐 쓰는 동안 하나씩만

EXTRA_PROMPTS = [
    "물건을 뒤집어서 뒷면이나 바닥면이 보이게 찍어 주세요",
    "물건을 비스듬히 기울여 윗면과 옆면이 함께 보이게 찍어 주세요",
    "엄지와 검지로 물건 모서리를 집어 바닥에서 띄운 채 찍어 주세요",
    "물건을 한 손에 들고 손바닥이 보이게 찍어 주세요",
    "물건 옆에 손가락 두 개를 펴서 함께 찍어 주세요",
    "모서리 한 곳에 카메라를 가까이 대고 찍어 주세요",
]

NOTICE = ("이 기록은 판매자가 지금 이 물건을 갖고 있는지를 보는 용도입니다. "
          "판매자 신원과 물건의 소유권은 보증하지 않습니다. "
          "돈을 보낸 뒤 물건이 오지 않는 문제도 막지 못합니다. 그 부분은 직거래나 플랫폼 앱 안의 결제로 대비하세요.")


def _dir(*p):
    d = os.path.join(STATE, *p)
    os.makedirs(d, exist_ok=True)
    return d


def _now() -> float:
    return time.time()


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, KST).strftime("%Y-%m-%d %H:%M:%S") if ts else None


def _ago(ts: float | None) -> str | None:
    if not ts:
        return None
    s = max(0, int(_now() - ts))
    if s < 90:
        return "방금"
    if s < 3600:
        return f"{s // 60}분 전"
    if s < 86400:
        return f"{s // 3600}시간 전"
    return f"{s // 86400}일 전"


def _left(ts: float | None) -> str | None:
    if not ts:
        return None
    s = int(ts - _now())
    if s <= 0:
        return "지남"
    if s < 3600:
        return f"{max(1, s // 60)}분 남음"
    return f"{s // 3600}시간 {s % 3600 // 60}분 남음"


def norm_number(number: str) -> str:
    """사람이 친 번호를 표준 꼴(XXXX-XXXX)로. 소문자, 공백, 줄표 빠짐을 받아 준다"""
    s = re.sub(r"[^0-9A-Za-z]", "", number or "").upper()
    if len(s) != 8 or any(ch not in ALPHABET for ch in s):
        raise ValueError("기록번호는 XXXX-XXXX 꼴의 8자리입니다. 다시 확인해 주세요.")
    return s[:4] + "-" + s[4:]


def _path(number: str) -> str:
    return os.path.join(_dir("records"), norm_number(number).replace("-", "") + ".json")


def _save(r: dict) -> None:
    p = _path(r["number"])
    tmp = p + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=1)
    os.replace(tmp, p)


def load(number: str) -> dict:
    p = _path(number)
    if not os.path.exists(p):
        raise LookupError("등록된 기록이 없는 번호입니다.")
    with open(p, encoding="utf-8") as f:
        return json.load(f)


def find_admin(admin: str) -> dict:
    """관리키로 기록 찾기. 관리키 → 번호 색인 파일을 쓴다"""
    if not admin or not admin.isalnum() or len(admin) < 16:
        raise LookupError("없거나 만료된 주소입니다.")
    p = os.path.join(_dir("admin"), hashlib.sha256(admin.encode()).hexdigest()[:32])
    if not os.path.exists(p):
        raise LookupError("없거나 만료된 주소입니다.")
    with open(p, encoding="utf-8") as f:
        r = load(f.read().strip())
    if not hmac.compare_digest(r["admin_hash"], hashlib.sha256(admin.encode()).hexdigest()):
        raise LookupError("없거나 만료된 주소입니다.")
    return r


def _clean(s, n) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip()[:n]


def _new_number() -> str:
    for _ in range(20):
        s = "".join(secrets.choice(ALPHABET) for _ in range(8))
        n = s[:4] + "-" + s[4:]
        if not os.path.exists(_path(n)):
            return n
    raise RuntimeError("번호를 만들지 못했습니다.")


def payout_hint(text: str | None) -> str:
    """입금 계좌 힌트: 은행 이름과 계좌 끝 4자리만 남긴다. 계좌번호 전체는 저장하지 않는다"""
    t = _clean(text, 60)
    if not t:
        return ""
    digits = re.sub(r"\D", "", t)
    bank = re.sub(r"[\d\-\s]|계좌|은행|끝자리|끝|번호|뒷자리|뒤", "", t)[:10]
    if len(digits) < 4:
        return ""
    return (bank + " " if bank else "") + "끝 " + digits[-4:]


def _create_unlocked(product: str, platform: str, seller: str, listing_url: str | None = None,
           buyer_phrase: str | None = None, payout: str | None = None) -> tuple[dict, str]:
    """판매 정보를 고정하고 촬영 링크(관리키)를 만든다. 사진이 들어오기 전에는 '촬영 대기' 상태"""
    product, platform, seller = _clean(product, 60), _clean(platform, 30), _clean(seller, 40)
    if not product:
        raise ValueError("무엇을 파는지(상품명)를 알려 주세요.")
    if not platform:
        raise ValueError("어디서 파는지(당근, 번개장터, 중고나라 등)를 알려 주세요.")
    if not seller:
        raise ValueError("그 플랫폼에서 쓰는 판매자 닉네임을 알려 주세요.")
    url = _clean(listing_url, 300)
    if url and not re.match(r"^https?://", url):
        url = ""
    phrase = _clean(buyer_phrase, 40)
    cleanup()
    admin = secrets.token_hex(16)
    now = _now()
    r = {"number": _new_number(), "admin_hash": hashlib.sha256(admin.encode()).hexdigest(),
         "product": product, "platform": platform, "seller": seller, "listing_url": url,
         "buyer_phrase": phrase, "payout": payout_hint(payout), "kind": "구매자 요청용" if phrase else "매물 공개용",
         "created": now, "session_until": now + SESSION_MIN * 60,
         "shots": [], "extra_prompt": None, "extra_at": None, "extra_until": None,
         "issued": None, "expires": None, "revoked": None, "similar": [],
         "codes": [], "bad_codes": [], "verify_count": 0, "code_ok_count": 0, "last_verified": None,
         "pinned": False}
    _save(r)
    with open(os.path.join(_dir("admin"), r["admin_hash"][:32]), "w", encoding="utf-8") as f:
        f.write(r["number"])
    return r, admin


def status(r: dict) -> str:
    if r.get("revoked"):
        return "판매자가 취소함"
    if not r.get("issued"):
        if _now() > r["session_until"] or (r.get("extra_until") and _now() > r["extra_until"]):
            return "촬영 시간 지남"
        return "촬영 대기"
    if not r.get("pinned") and _now() > r["expires"]:
        return "기간 만료"
    return "유효"


def _reduced(data: bytes) -> bytes:
    """촬영·위치 정보 없이 다시 저장한 축소본(긴 변 1200px)"""
    im = ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")
    im.thumbnail((1200, 1200))
    b = io.BytesIO()
    im.save(b, "JPEG", quality=88)
    return b.getvalue()


def _facts_problem(data: bytes) -> str | None:
    """캡처 화면이나 AI 출처 표시가 붙은 파일은 받지 않는다(표시가 없다고 실물이라는 뜻은 아니다)"""
    try:
        fmt = (Image.open(io.BytesIO(data)).format or "").upper()
    except Exception:
        fmt = ""
    if fmt in ("PNG", "GIF", "BMP", "WEBP"):   # 휴대폰 카메라는 JPEG(HEIC)를 만든다. PNG는 대개 캡처나 내려받은 그림
        return "카메라로 찍은 사진 파일이 아닙니다. '지금 촬영'으로 카메라를 열어 찍어 주세요."
    if pc is None:
        return None
    try:
        f = pc.read_photo_facts(data)
    except Exception:
        return None
    if getattr(f, "캡처본", False):
        return "화면 캡처로 보입니다. 카메라로 지금 찍어 주세요."
    if getattr(f, "AI표기", False):
        return "AI 생성 표시가 들어 있는 파일입니다. 카메라로 지금 찍어 주세요."
    if getattr(f, "편집프로그램흔적", None):
        return "편집 프로그램을 거친 파일입니다. 카메라로 지금 찍어 주세요."
    return None


def _similar(fp: str, number: str) -> list:
    """이 서비스에 먼저 등록된 다른 기록의 사진과 비슷한지. 사진은 보지 않고 지문만 비교한다"""
    if cmp is None or not fp:
        return []
    path = os.path.join(_dir(), "fingerprints.jsonl")
    best = {}
    if os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            for line in f:
                try:
                    x = json.loads(line)
                except ValueError:
                    continue
                if x.get("n") == number:
                    continue
                d = cmp.distance(fp, x["fp"])
                if d <= 12 and (x["n"] not in best or d < best[x["n"]]["거리"]):
                    best[x["n"]] = {"기록번호": x["n"], "접수": _iso(x.get("t")), "거리": d}
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps({"fp": fp, "n": number, "t": _now()}) + "\n")
    return sorted(best.values(), key=lambda h: h["거리"])[:3]


def inspect_photo(data: bytes, file_ms: int = 0) -> dict:
    """사진 파일 자체를 살핀다(상태는 건드리지 않음). 문제가 있으면 ValueError.
    축소본, 모양 지문, 원본 크기, 파일 시각 차이를 돌려준다. 촬영 화면 쪽에서 돈다."""
    if not data:
        raise ValueError("사진이 비어 있습니다.")
    if len(data) > MAX_BYTES:
        raise ValueError("사진이 30MB를 넘습니다.")
    try:
        small = _reduced(data)
    except Exception:
        raise ValueError("사진을 읽지 못했습니다. 다시 찍어 주세요.")
    prob = _facts_problem(data)
    if prob:
        raise ValueError(prob)
    age = round((_now() * 1000 - file_ms) / 60000, 1) if file_ms > 0 else None
    # 브라우저가 알려 주는 파일 시각은 휴대폰 값이라 보조 신호로만 쓴다. 기준은 서버가 받은 시각이다
    if age is not None and not (-5 <= age <= 10):
        raise ValueError("방금 찍은 사진이 아닙니다. '지금 촬영'으로 카메라를 열어 찍어 주세요.")
    fp = None
    if cmp is not None:
        try:
            fp = cmp.fingerprint(data)
        except Exception:
            fp = None
    return {"small": small, "fp": fp, "nbytes": len(data), "age": age}


def _register_shot_unlocked(admin: str, fp: str | None = None, nbytes: int = 0, age: float | None = None) -> dict:
    """사진 한 장이 접수됐다고 기록한다. 접수 시각은 이 서버의 시계다.
    첫 장이면 추가 촬영 조건을 무작위로 정하고, 둘째 장이면 기록번호를 유효로 바꾼다."""
    r = find_admin(admin)
    st = status(r)
    if st != "촬영 대기":
        raise ValueError({"촬영 시간 지남": "촬영 시간이 지났습니다. 새 촬영 링크를 받아 주세요."}.get(
            st, "이미 촬영을 마친 기록입니다. 사진을 바꾸려면 새 기록을 만들어 주세요."))
    now = _now()
    idx = len(r["shots"])
    if idx == 1 and fp and r["shots"][0].get("fp") and cmp is not None and cmp.distance(fp, r["shots"][0]["fp"]) <= 4:
        raise ValueError("첫 사진과 같은 사진입니다. 요청한 대로 다시 찍어 주세요.")
    r["shots"].append({"received": now, "file_age_min": age, "fp": fp, "bytes": int(nbytes or 0)})
    if fp:
        for h in _similar(fp, r["number"]):
            if h["기록번호"] not in [x["기록번호"] for x in r["similar"]]:
                r["similar"].append(h)
    if idx == 0:
        r["extra_prompt"] = secrets.choice(EXTRA_PROMPTS)
        r["extra_at"] = now
        r["extra_until"] = now + EXTRA_MIN * 60
    else:
        r["issued"] = now
        r["expires"] = now + (BUYER_MIN * 60 if r["buyer_phrase"] else OPEN_HOURS * 3600)
    _save(r)
    return r


def save_shot_file(number: str, idx: int, small: bytes) -> None:
    with open(shot_path(number, idx), "wb") as f:
        f.write(small)


def _add_shot_unlocked(admin: str, data: bytes, file_ms: int = 0) -> dict:
    """기록 서버가 사진 원본을 받아 살피고, 접수를 기록하고, 축소본과 그 SHA-256을 저장한다"""
    r0 = find_admin(admin)
    st = status(r0)
    if st != "촬영 대기":
        raise ValueError({"촬영 시간 지남": "촬영 시간이 지났습니다. 새 촬영 링크를 받아 주세요."}.get(
            st, "이미 촬영을 마친 기록입니다. 사진을 바꾸려면 새 기록을 만들어 주세요."))
    x = inspect_photo(data, file_ms)
    r = _register_shot_unlocked(admin, x["fp"], x["nbytes"], x["age"])
    save_shot_file(r["number"], len(r["shots"]) - 1, x["small"])
    r["shots"][-1]["sha"] = hashlib.sha256(x["small"]).hexdigest()
    _save(r)
    return r


def view(r: dict) -> dict:
    """촬영 화면에 넘기는 기록. 관리키 해시와 코드 해시, 사진 지문은 뺀다"""
    v = {k: r[k] for k in r if k not in ("admin_hash", "codes", "bad_codes")}
    v["shots"] = [{"received": s["received"], "file_age_min": s.get("file_age_min"), "bytes": s.get("bytes"),
                   "sha": s.get("sha")} for s in r["shots"]]
    v["st"] = status(r)
    return v


def _restore_unlocked(rec: dict, photos: list | None = None) -> bool:
    """심사용 예시 기록(pinned 또는 keep)만 되살린다. 이미 있으면 건드리지 않는다. photos: 축소본 JPEG 바이트 두 개"""
    if not isinstance(rec, dict) or not (rec.get("pinned") or rec.get("keep")):
        raise ValueError("예시 기록만 되살릴 수 있습니다.")
    need = ("number", "admin_hash", "product", "platform", "seller", "shots", "created")
    if any(k not in rec for k in need):
        raise ValueError("기록 형식이 맞지 않습니다.")
    if os.path.exists(_path(rec["number"])):
        return False
    for i, b in enumerate((photos or [])[:2]):
        if b:
            save_shot_file(rec["number"], i, b)
            rec["shots"][i]["sha"] = hashlib.sha256(b).hexdigest()
    _save(rec)
    with open(os.path.join(_dir("admin"), rec["admin_hash"][:32]), "w", encoding="utf-8") as f:
        f.write(rec["number"])
    return True


def _issue_code_unlocked(admin: str) -> tuple[dict, str]:
    """판매자가 누르면 6자리 일회용 확인 코드를 만든다. 서버에는 해시만 남는다"""
    r = find_admin(admin)
    if status(r) != "유효":
        raise ValueError("유효한 기록에서만 확인 코드를 만들 수 있습니다.")
    now = _now()
    r["codes"] = [c for c in r["codes"] if c["until"] > now - 3600][-20:]
    if len([c for c in r["codes"] if c["at"] > now - 600]) >= 10:
        raise ValueError("확인 코드를 너무 자주 만들었습니다. 잠시 뒤에 다시 눌러 주세요.")
    code = f"{secrets.randbelow(1000000):06d}"
    r["codes"].append({"h": hashlib.sha256((r["number"] + code).encode()).hexdigest(), "at": now,
                       "until": now + CODE_SEC, "used": None})
    _save(r)
    return r, code


def _check_code(r: dict, code: str) -> tuple[str, str]:
    now = _now()
    code = re.sub(r"\D", "", code or "")
    r["bad_codes"] = [t for t in r["bad_codes"] if t > now - 600]
    if len(r["bad_codes"]) >= CODE_TRIES:
        return "잠김", "틀린 코드가 짧은 시간에 너무 많이 들어와 코드 확인을 잠시 막았습니다. 10분쯤 뒤 판매자에게 새 코드를 받아 다시 확인하세요."
    h = hashlib.sha256((r["number"] + code).encode()).hexdigest()
    for c in r["codes"]:
        if hmac.compare_digest(c["h"], h):
            if c["used"]:
                if now - c["used"] <= CODE_GRACE:
                    return "일치", "방금 확인한 코드입니다. 지금 대화 중인 상대가 이 기록의 관리 화면을 쓰고 있습니다."
                return "이미 쓴 코드", "이미 한 번 확인에 쓴 코드입니다. 판매자에게 새 코드를 받아 주세요."
            if now > c["until"]:
                return "시간 지난 코드", "3분이 지난 코드입니다. 판매자에게 새 코드를 받아 주세요."
            c["used"] = now
            r["code_ok_count"] += 1
            return "일치", "방금 판매자 화면에서 만든 코드가 맞습니다. 지금 대화 중인 상대가 이 기록의 관리 화면을 쓰고 있습니다."
    r["bad_codes"].append(now)
    return "불일치", "이 기록에서 만든 코드가 아닙니다. 번호만 베낀 경우에 이렇게 나옵니다. 송금하지 말고 판매자에게 새 코드를 요청하세요."


def _same(a: str, b: str) -> bool:
    n = lambda s: re.sub(r"[\s\-_.·]", "", (s or "").lower())
    aliases = {"당근마켓": "당근", "daangn": "당근", "번장": "번개장터", "bunjang": "번개장터", "중나": "중고나라"}
    a, b = n(a), n(b)
    return aliases.get(a, a) == aliases.get(b, b)


def _product_same(a: str, b: str) -> bool:
    n = lambda s: re.sub(r"[\s\-_.·]", "", (s or "").lower())
    a, b = n(a), n(b)
    return bool(a) and bool(b) and (a in b or b in a)


def _verify_unlocked(number: str, code: str | None = None, platform: str | None = None, seller: str | None = None,
           product: str | None = None, public_url: str = "", account: str | None = None) -> dict:
    """기록번호 조회. 구매자가 말한 거래 정보와 기록을 대조하고, 코드가 있으면 일회용 코드도 확인한다"""
    try:
        r = load(number)
    except ValueError as e:
        return {"기록상태": "번호 형식 오류", "안내": str(e)}
    except LookupError:
        return {"기록상태": "등록된 기록 없음", "기록번호": norm_number(number),
                "안내": "이 번호로 등록된 촬영 기록이 없습니다. 번호를 다시 확인하세요. 번호가 맞다면 지어낸 번호일 수 있습니다."}
    st = status(r)
    r["verify_count"] += 1
    r["last_verified"] = _now()
    out = {"기록상태": st, "기록번호": r["number"], "기록종류": r["kind"]}
    if r.get("pinned"):
        out["참고"] = "심사용 예시 기록(만료 없음)"
    out["등록된_판매정보"] = {"상품": r["product"], "플랫폼": r["platform"], "판매자_닉네임": r["seller"],
                          "매물주소": r["listing_url"] or "등록 안 함",
                          "구매자_지정문구": r["buyer_phrase"] or "없음",
                          "입금계좌_힌트": r.get("payout") or "등록 안 함",
                          "주의": "판매자가 직접 입력한 정보이며 촬영 전에 고정됐습니다. 플랫폼 계정 소유는 확인하지 않았습니다."}
    if r["shots"]:
        s0 = r["shots"][0]
        out["촬영기록"] = {"첫_사진_서버접수": f"{_iso(s0['received'])} ({_ago(s0['received'])})",
                         "방식": "휴대폰에서 촬영 링크의 카메라로 접수(오래된 파일과 화면 캡처는 거름)"}
        if len(r["shots"]) > 1:
            s1 = r["shots"][1]
            out["촬영기록"]["서버가_요청한_추가촬영"] = r["extra_prompt"]
            out["촬영기록"]["추가_사진_서버접수"] = f"{_iso(s1['received'])} (첫 사진 {int(s1['received'] - s0['received'])}초 뒤)"
            out["촬영기록"]["확인할_것"] = "추가 사진이 요청대로 찍혔는지는 서버가 판정하지 않습니다. 기록 페이지에서 두 사진을 직접 보세요."
    if st in ("유효", "기간 만료"):
        out["유효기간"] = "없음(예시 기록)" if r.get("pinned") else f"{_iso(r['expires'])} ({_left(r['expires'])})"
    if r["similar"]:
        out["비슷한_사진"] = {"결과": f"이 서비스에 먼저 등록된 다른 기록 {len(r['similar'])}건의 사진과 비슷합니다.",
                           "다른기록": [h["기록번호"] for h in r["similar"]],
                           "뜻": "같은 사진을 여러 기록에 쓴 경우일 수 있습니다. 같은 판매자가 다시 만든 기록일 수도 있습니다."}
    elif r["shots"]:
        out["비슷한_사진"] = "이 서비스에 먼저 등록된 사진 중 비슷한 것은 없었습니다(이 서비스 밖의 사진은 비교하지 못합니다)."
    # 거래 정보 대조
    diffs, checked = [], []
    for label, mine, theirs, same in (("플랫폼", platform, r["platform"], _same),
                                      ("판매자 닉네임", seller, r["seller"], _same),
                                      ("상품", product, r["product"], _product_same)):
        if mine and str(mine).strip():
            checked.append(label)
            if not same(str(mine), theirs):
                diffs.append(f"{label}: 지금 거래는 '{_clean(mine, 40)}', 기록은 '{theirs}'")
    acct = re.sub(r"\D", "", str(account or ""))
    if len(acct) >= 4:
        checked.append("입금 계좌 끝 4자리")
        if not r.get("payout"):
            diffs.append("입금 계좌: 이 기록에는 판매자가 계좌 힌트를 등록하지 않아 대조할 수 없음")
        elif r["payout"][-4:] != acct[-4:]:
            diffs.append(f"입금 계좌: 안내받은 계좌 끝자리는 '{acct[-4:]}', 기록에 고정된 계좌는 '{r['payout']}'. 다른 사람 계좌로 돈을 받으려는 수법일 수 있음")
    if r.get("payout") and st == "유효":
        out["송금_전_확인"] = f"판매자가 촬영 전에 고정한 입금 계좌는 '{r['payout']}'입니다. 안내받은 계좌가 이와 다르면 송금하지 마세요."
    if checked:
        out["거래정보_대조"] = {"대조한_항목": checked, "다른_점": diffs or "없음"}
        if diffs:
            out["거래정보_대조"]["뜻"] = "다른 사람의 기록번호를 가져다 쓴 경우에 이렇게 나옵니다. 판매자에게 일회용 확인 코드를 요청하세요."
    else:
        out["거래정보_대조"] = "대조할 거래 정보(플랫폼, 판매자 닉네임, 상품)를 받지 못했습니다. 알려 주면 기록과 비교합니다."
    # 일회용 확인 코드
    if code and str(code).strip():
        if st != "유효":
            out["일회용코드"] = {"결과": "확인 안 함", "뜻": f"기록 상태가 '{st}'라서 코드를 확인하지 않았습니다."}
        else:
            res, why = _check_code(r, str(code))
            out["일회용코드"] = {"결과": res, "뜻": why}
    elif st == "유효":
        out["일회용코드"] = {"결과": "확인 안 함",
                          "뜻": "번호는 누구나 베낄 수 있습니다. 송금 전에는 판매자에게 '지금찍음 확인 코드'를 받아 번호와 함께 다시 조회하세요. 코드는 판매자 화면에서만 만들 수 있고 3분 동안 한 번만 쓸 수 있습니다."}
    _save(r)
    if st != "촬영 대기" and r["shots"]:
        out["사진_보기"] = f"{public_url}/j/r/{r['number']}"
    if st == "촬영 대기":
        out["안내"] = "판매자가 아직 촬영을 마치지 않았습니다. 사진이 들어오면 유효로 바뀝니다."
    elif st == "기간 만료":
        out["안내"] = "유효기간이 지난 기록입니다. 지금도 물건을 갖고 있는지는 알 수 없습니다. 판매자에게 새 기록을 요청하세요."
    elif st == "판매자가 취소함":
        out["안내"] = f"판매자가 {_iso(r['revoked'])}에 취소한 기록입니다. 이 번호를 내미는 사람이 있다면 조심하세요."
    elif st == "촬영 시간 지남":
        out["안내"] = "촬영을 마치지 못하고 시간이 지난 번호입니다. 촬영 기록이 아닙니다."
    out["이_기록의_범위"] = NOTICE
    return out


def revoke(admin: str) -> dict:
    with LOCK:
        r = find_admin(admin)
        if r.get("pinned"):
            raise ValueError("심사용 예시 기록은 취소할 수 없습니다.")
        if not r.get("revoked"):
            r["revoked"] = _now()
            _save(r)
        return r


def pin(number: str, on: bool = True) -> dict:
    """심사용 예시 기록: 만료 없이 둔다(서버에서만 실행)"""
    r = load(number)
    r["pinned"] = on
    _save(r)
    return r


def load_shot(number: str, idx: int) -> bytes:
    """기록 서버에 저장된 축소본. 유효·만료·취소된 기록의 두 장만 내준다"""
    r = load(number)
    if not r.get("issued") or int(idx) not in (0, 1):
        raise LookupError("사진이 없습니다.")
    with open(shot_path(r["number"], idx), "rb") as f:
        return f.read()


def shot_path(number: str, idx: int) -> str:
    return os.path.join(_dir("shots"), f"{norm_number(number).replace('-', '')}_{int(idx)}.jpg")


def cleanup() -> None:
    """끝난 기록(만료·취소·미완료)은 KEEP_DAYS 뒤 사진과 함께 지운다. 지문은 90일"""
    now = _now()
    stamp = os.path.join(_dir(), ".cleaned")
    if os.path.exists(stamp) and now - os.path.getmtime(stamp) < 3600:
        return
    with open(stamp, "w") as f:
        f.write(str(now))
    for fn in os.listdir(_dir("records")):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(_dir("records"), fn)
        try:
            with open(p, encoding="utf-8") as f:
                r = json.load(f)
        except ValueError:
            continue
        if r.get("pinned") or r.get("keep"):   # 심사용 예시 기록은 지우지 않는다
            continue
        end = r.get("revoked") or r.get("expires") or r.get("session_until")
        if end and now - end > KEEP_DAYS * 86400:
            for i in range(2):
                sp = shot_path(r["number"], i)
                if os.path.exists(sp):
                    os.remove(sp)
            ap = os.path.join(_dir("admin"), r["admin_hash"][:32])
            if os.path.exists(ap):
                os.remove(ap)
            os.remove(p)
    fp = os.path.join(_dir(), "fingerprints.jsonl")
    if os.path.exists(fp):
        with open(fp, encoding="utf-8") as f:
            keep = [ln for ln in f if now - json.loads(ln).get("t", now) <= FP_KEEP_DAYS * 86400]
        with open(fp, "w", encoding="utf-8") as f:
            f.writelines(keep)


def _locked(fn):
    def wrapper(*a, **k):
        with LOCK:
            return fn(*a, **k)
    wrapper.__doc__ = fn.__doc__
    return wrapper


create = _locked(_create_unlocked)
add_shot = _locked(_add_shot_unlocked)
register_shot = _locked(_register_shot_unlocked)
restore = _locked(_restore_unlocked)
issue_code = _locked(_issue_code_unlocked)
verify = _locked(_verify_unlocked)


if __name__ == "__main__":  # 서버에서: python jigeum_store.py pin XXXX-XXXX
    import sys
    if len(sys.argv) == 3 and sys.argv[1] in ("pin", "unpin"):
        x = pin(sys.argv[2], sys.argv[1] == "pin")
        print(x["number"], "pinned" if x["pinned"] else "unpinned", status(x))
    elif len(sys.argv) == 3 and sys.argv[1] in ("keep-expired", "keep-revoked"):
        # 심사용 만료·취소 예시: 상태를 그렇게 만들고, 7일 뒤 자동 삭제에서 뺀다
        with LOCK:
            x = load(sys.argv[2])
            x["keep"] = True
            if sys.argv[1] == "keep-expired":
                x["expires"] = _now() - 60
            elif not x.get("revoked"):
                x["revoked"] = _now()
            _save(x)
        print(x["number"], "keep", status(x).encode("unicode_escape").decode())
    else:
        print("사용: python jigeum_store.py pin|unpin|keep-expired|keep-revoked XXXX-XXXX")
