"""사진 두 장 비교: 같은 장면인지(모양 지문), 같은 장면이면 어디가 달라졌는지(정렬 후 차이 영역).
메타데이터가 지워진 사본에도 쓸 수 있다. 사진은 저장하지 않고, 지문(16바이트)만 다룬다.
"""
import io
import numpy as np
import cv2
from PIL import Image, ImageOps

SAME_MAX = 30      # 이 거리 이하면 같은 장면 (시험: 같은 장면 0~16)
DIFF_MIN = 45      # 이 거리 이상이면 다른 장면 (시험: 다른 장면 49~76)
WORK_W = 900       # 비교용 크기(긴 변)


def _open(data: bytes) -> Image.Image:
    return ImageOps.exif_transpose(Image.open(io.BytesIO(data))).convert("RGB")


def fingerprint(data: bytes) -> str:
    """모양 지문: pHash 64비트 + dHash 64비트 = 32자리 16진수"""
    im = _open(data)
    g = np.asarray(im.convert("L").resize((32, 32), Image.LANCZOS), dtype=np.float32)
    d = cv2.dct(g)[:8, :8].flatten()
    p = d > np.median(d[1:])
    g2 = np.asarray(im.convert("L").resize((9, 8), Image.LANCZOS), dtype=np.int16)
    h = (g2[:, 1:] > g2[:, :-1]).flatten()
    bits = np.concatenate([p, h]).astype(np.uint8)
    return np.packbits(bits).tobytes().hex()


def distance(fa: str, fb: str) -> int:
    a = np.unpackbits(np.frombuffer(bytes.fromhex(fa), dtype=np.uint8))
    b = np.unpackbits(np.frombuffer(bytes.fromhex(fb), dtype=np.uint8))
    return int(np.count_nonzero(a != b))


def _bgr(im: Image.Image):
    s = WORK_W / max(im.size)
    im = im.resize((max(1, round(im.width * s)), max(1, round(im.height * s))), Image.LANCZOS)
    return cv2.cvtColor(np.asarray(im), cv2.COLOR_RGB2BGR)


def changed_regions(data_a: bytes, data_b: bytes):
    """B를 A에 맞춰 정렬한 뒤 크게 달라진 영역을 찾는다. 위치는 A 기준 비율(%)"""
    A, B = _bgr(_open(data_a)), _bgr(_open(data_b))
    ga, gb = cv2.cvtColor(A, cv2.COLOR_BGR2GRAY), cv2.cvtColor(B, cv2.COLOR_BGR2GRAY)
    orb = cv2.ORB_create(4000)
    ka, da = orb.detectAndCompute(ga, None)
    kb, db = orb.detectAndCompute(gb, None)
    if da is None or db is None:
        return None, "특징점을 찾지 못해 정렬하지 못했습니다."
    m = sorted(cv2.BFMatcher(cv2.NORM_HAMMING, crossCheck=True).match(db, da), key=lambda x: x.distance)[:500]
    if len(m) < 30:
        return None, "두 사진을 맞춰 볼 공통점이 부족합니다."
    src = np.float32([kb[x.queryIdx].pt for x in m])
    dst = np.float32([ka[x.trainIdx].pt for x in m])
    H, inl = cv2.findHomography(src, dst, cv2.RANSAC, 4.0)
    if H is None or int(inl.sum()) < 30:
        return None, "두 사진을 맞춰 볼 공통점이 부족합니다."
    h, w = A.shape[:2]
    Bw = cv2.warpPerspective(B, H, (w, h))
    mask = cv2.warpPerspective(np.full_like(gb, 255), H, (w, h))
    a = cv2.GaussianBlur(A, (0, 0), 3).astype(np.int16)
    b = cv2.GaussianBlur(Bw, (0, 0), 3).astype(np.int16)
    d = np.abs(a - b).max(axis=2).astype(np.uint8)
    d[mask < 255] = 0
    valid = d[mask == 255]
    thr = max(40, int(np.percentile(valid, 99))) if valid.size else 40
    bw = (d > thr).astype(np.uint8) * 255
    bw = cv2.morphologyEx(bw, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    bw = cv2.dilate(bw, np.ones((9, 9), np.uint8))
    n, _, st, _ = cv2.connectedComponentsWithStats(bw)
    area = h * w
    regs = []
    la = cv2.cvtColor(A, cv2.COLOR_BGR2GRAY).astype(np.float32)
    lb = cv2.cvtColor(Bw, cv2.COLOR_BGR2GRAY).astype(np.float32)
    for x, y, rw, rh, px in st[1:]:
        if px > area * 0.0015:
            cx, cy = (x + rw / 2) / w, (y + rh / 2) / h
            where = ("위쪽" if cy < 1 / 3 else "가운데" if cy < 2 / 3 else "아래쪽") + " " + \
                    ("왼쪽" if cx < 1 / 3 else "가운데" if cx < 2 / 3 else "오른쪽")
            diff = float(la[y:y + rh, x:x + rw].mean() - lb[y:y + rh, x:x + rw].mean())
            tone = ("처음 사진 쪽이 더 어두움" if diff < -12 else "처음 사진 쪽이 더 밝음" if diff > 12
                    else "밝기는 비슷하고 모양·색이 다름")
            regs.append({"위치": where.replace("가운데 가운데", "한가운데"), "가로위치%": round(x / w * 100),
                         "세로위치%": round(y / h * 100), "너비%": round(rw / w * 100), "높이%": round(rh / h * 100),
                         "면적%": round(px / area * 100, 2), "차이": tone})
    regs.sort(key=lambda r: -r["면적%"])
    return regs[:5], None


def compare(data_a: bytes, data_b: bytes) -> dict:
    """A(먼저 받은 사진)와 B(나중에 받은 사진)를 비교한다."""
    fa, fb = fingerprint(data_a), fingerprint(data_b)
    dist = distance(fa, fb)
    out = {"지문거리": dist, "지문_A": fa, "지문_B": fb}
    if dist >= DIFF_MIN:
        out.update(판단="다른 장면", 설명="두 사진은 서로 다른 장면입니다. 다시 보낸 사진이 처음 사진과 같은 상황을 찍은 것인지 확인이 필요합니다.")
        return out
    if dist > SAME_MAX:
        out.update(판단="판단 보류", 설명="같은 장면인지 확실하지 않습니다. 담당자가 두 사진을 직접 비교해 주세요.")
        return out
    regs, err = changed_regions(data_a, data_b)
    if regs is None:
        out.update(판단="같은 장면", 달라진곳=None, 설명=f"같은 장면으로 보입니다. {err}")
    elif not regs:
        out.update(판단="같은 사진", 달라진곳=[], 설명="같은 장면이고 눈에 띄게 달라진 곳이 없습니다.")
    else:
        out.update(판단="같은 장면, 일부 달라짐", 달라진곳=regs,
                   설명=f"같은 장면이지만 {len(regs)}곳이 다릅니다. 이물·변색처럼 한쪽 사진에만 있는 부분인지 확인하세요.")
    return out
