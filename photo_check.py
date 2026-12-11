"""증빙 사진 원본 확인 도구 (배달 환불, 개인 간 거래 파손·하자 등)

판정 기준: 윤예준(2012) 「디지털 사진의 증거 인정 기준 설정에 관한 연구」 표 13·표 29
- 메타데이터가 있는 경우: 촬영 일시 확인, 편집·생성 프로그램 흔적 확인
- 메타데이터가 없는 경우: 사라진 경로를 확인하고, 무의적으로 사라진 사진은 최하위 증거로 본다

원칙
- GPS 위치 정보는 읽지 않는다(Exif GPS IFD 0x8825를 열지 않음).
- 결과는 '사기' 판정이 아니라 접수 / 확인 보류 / 원본 재제출 요청 중 하나다.
- 같은 파일과 같은 주문 정보면 항상 같은 결과가 나온다(LLM을 쓰지 않음).
"""
from __future__ import annotations

import io
import re
from dataclasses import dataclass, field, asdict
from datetime import datetime, timedelta, timezone

from PIL import Image

KST = timezone(timedelta(hours=9))

# 출처 표시(C2PA·IPTC)에서 쓰는 AI 생성 표기
AI_SOURCE_TYPES = {
    b"compositeWithTrainedAlgorithmicMedia": "AI로 일부 편집·합성",
    b"trainedAlgorithmicMedia": "AI로 생성",
    b"algorithmicMedia": "알고리즘으로 생성",
}
# 출처 표시 안에서 찾는 생성 도구 이름(바이트 검색)
GENERATOR_NAMES = [
    (b"ChatGPT", "ChatGPT"), (b"OpenAI", "OpenAI"), (b"Gemini", "Google Gemini"),
    (b"Google", "Google"), (b"Firefly", "Adobe Firefly"), (b"Microsoft Designer", "Microsoft Designer"),
]
# 편집 프로그램 흔적(Exif Software)
EDITOR_PATTERN = re.compile(r"photoshop|lightroom|snapseed|picsart|meitu|canva|gimp|pixlr|facetune|snow|b612|ulike|vsco|epik",
                            re.I)

EXIF_IFD = 0x8769
TAG_MAKE, TAG_MODEL, TAG_SOFTWARE, TAG_DATETIME = 271, 272, 305, 306
TAG_DT_ORIGINAL, TAG_OFFSET_ORIGINAL, TAG_USER_COMMENT = 36867, 36881, 37510
# 카메라가 찍을 때 남기는 노출값: 노출 시간, 조리개, ISO
TAG_EXPOSURE_TIME, TAG_FNUMBER, TAG_ISO = 33434, 33437, 34855


@dataclass
class PhotoFacts:
    파일형식: str
    가로: int
    세로: int
    촬영기기: str | None = None
    카메라노출값: bool = False          # 노출 시간·조리개·ISO가 모두 있는지(기기 이름이 지워져도 남는 경우가 있음)
    촬영시각: str | None = None          # ISO 8601, 시간대 포함
    촬영시각_시간대추정: bool = False     # 시간대 정보가 없어 한국 시간으로 가정했는지
    소프트웨어: str | None = None
    캡처본: bool = False
    출처표시_C2PA: bool = False
    AI표기: list[str] = field(default_factory=list)
    생성도구: list[str] = field(default_factory=list)
    편집프로그램흔적: str | None = None
    시각조정흔적: list[str] = field(default_factory=list)   # 사진 앱 '날짜 및 시간 조정' 등으로 촬영 시각을 고친 흔적
    메타데이터_있음: bool = False


def _parse_exif_time(value: str | None, offset: str | None):
    if not value:
        return None, False
    try:
        dt = datetime.strptime(value.strip().rstrip("\x00"), "%Y:%m:%d %H:%M:%S")
    except ValueError:
        return None, False
    if dt.year < 1990:  # 0000:00:00 같은 미설정 값
        return None, False
    if offset:
        m = re.match(r"([+-])(\d{2}):(\d{2})", offset.strip())
        if m:
            sign = 1 if m.group(1) == "+" else -1
            tz = timezone(sign * timedelta(hours=int(m.group(2)), minutes=int(m.group(3))))
            return dt.replace(tzinfo=tz), False
    return dt.replace(tzinfo=KST), True


def read_photo_facts(data: bytes) -> PhotoFacts:
    """사진 파일에서 판정에 필요한 사실만 읽는다. 위치 정보는 읽지 않는다."""
    im = Image.open(io.BytesIO(data))
    f = PhotoFacts(파일형식=im.format or "알 수 없음", 가로=im.width, 세로=im.height)

    exif = im.getexif()
    make = exif.get(TAG_MAKE)
    model = exif.get(TAG_MODEL)
    software = exif.get(TAG_SOFTWARE)
    sub = exif.get_ifd(EXIF_IFD) if exif else {}
    dt_value = sub.get(TAG_DT_ORIGINAL) or exif.get(TAG_DATETIME)
    shot, assumed = _parse_exif_time(dt_value, sub.get(TAG_OFFSET_ORIGINAL))

    f.카메라노출값 = all(sub.get(t) for t in (TAG_EXPOSURE_TIME, TAG_FNUMBER, TAG_ISO))
    if make or model:
        f.촬영기기 = " ".join(str(x).strip().rstrip("\x00") for x in (make, model) if x)
    if shot:
        f.촬영시각 = shot.isoformat()
        f.촬영시각_시간대추정 = assumed
    if software:
        f.소프트웨어 = str(software).strip().rstrip("\x00")
        if EDITOR_PATTERN.search(f.소프트웨어):
            f.편집프로그램흔적 = f.소프트웨어

    # 아이폰 사진 앱에서 날짜·시간을 조정하면: 초가 00, 1/1000초 값이 000으로 바뀌고,
    # XMP에 날짜 기록이 다시 써진다(2026.12.1 아이폰 14 직접 시험).
    subsec = str(sub.get(37521) or "").strip().rstrip("\x00")   # SubSecTimeOriginal
    if shot and subsec and set(subsec) == {"0"} and shot.second == 0:
        f.시각조정흔적.append("촬영 시각의 초와 1/1000초가 모두 0입니다(사진 앱에서 분 단위로 시각을 바꾸면 생김)")
    i = data.find(b"<x:xmpmeta")
    xmp = data[i:data.find(b"</x:xmpmeta>", i)] if i >= 0 else b""
    # XMP 날짜 기록은 얼굴 인식·편집만 해도 생기므로(직접 확인) 단독 근거로 쓰지 않고, 위 흔적이 있을 때만 덧붙인다.
    if f.시각조정흔적 and b"photoshop:DateCreated" in xmp:
        f.시각조정흔적.append("사진 앱이 날짜 기록(XMP)을 다시 썼습니다")

    comment = sub.get(TAG_USER_COMMENT)
    comment_text = comment.decode("latin-1", "ignore") if isinstance(comment, bytes) else str(comment or "")
    if "screenshot" in comment_text.lower() or b"Screenshot" in data[:200000]:
        f.캡처본 = True

    # 출처 표시: JPEG APP11(JUMBF) 또는 PNG caBX 청크 안의 c2pa 표시, 그리고 IPTC/XMP의 AI 생성 표기
    head = data
    f.출처표시_C2PA = b"c2pa" in head and (b"jumb" in head or b"caBX" in head)
    for key, label in AI_SOURCE_TYPES.items():
        # 표기는 대소문자가 달라 서로 겹치지 않음(composite...Trained / trained... / algorithmic)
        if key in head and label not in f.AI표기:
            f.AI표기.append(label)
    if f.출처표시_C2PA or f.AI표기:
        for key, name in GENERATOR_NAMES:
            if key in head and name not in f.생성도구:
                f.생성도구.append(name)

    f.메타데이터_있음 = bool(f.촬영기기 or f.촬영시각 or f.출처표시_C2PA or f.AI표기 or f.캡처본)
    return f


@dataclass
class TimeCheck:
    결과: str                 # 사건후촬영 / 사건전촬영 / 신고후촬영 / 확인불가
    설명: str
    분_차이: float | None = None
    기준: str = "배달 완료"      # 비교한 사건 이름


def compare_with_order(photo_time_iso: str | None, delivered_at_iso: str, claimed_at_iso: str | None = None,
                       tolerance_min: int = 10, event_label: str = "배달 완료") -> TimeCheck:
    """사진 촬영 시각을 사건 시각(배달 완료, 물건 수령, 차량 반납 등)과 신고 시각에 비교한다.
    시간대가 없는 입력은 한국 시간으로 본다."""
    def parse(s):
        d = datetime.fromisoformat(s)
        return d if d.tzinfo else d.replace(tzinfo=KST)

    if not photo_time_iso:
        return TimeCheck("확인불가", "사진에 촬영 시각이 없습니다.", None, event_label)
    shot, delivered = parse(photo_time_iso), parse(delivered_at_iso)
    diff = (shot - delivered).total_seconds() / 60
    ahead = (shot - datetime.now(KST)).total_seconds() / 60
    if ahead > tolerance_min:
        return TimeCheck("미래촬영", f"촬영 시각이 지금보다 {ahead:.0f}분 뒤로 적혀 있습니다. 휴대폰 시계나 사진 앱의 날짜·시간 조정으로 바뀐 시각일 수 있습니다.", round(diff, 1), event_label)
    if diff < -tolerance_min:
        return TimeCheck("사건전촬영", f"{event_label} {abs(diff):.0f}분 전에 찍힌 사진입니다.", round(diff, 1), event_label)
    if claimed_at_iso:
        claimed = parse(claimed_at_iso)
        if shot > claimed + timedelta(minutes=tolerance_min):
            return TimeCheck("신고후촬영", "신고(환불·보상 요청) 시각보다 뒤에 찍힌 사진입니다.", round(diff, 1), event_label)
    return TimeCheck("사건후촬영", f"{event_label} {max(diff, 0):.0f}분 뒤에 찍힌 사진입니다.", round(diff, 1), event_label)


@dataclass
class Grade:
    판정: str          # 접수 / 확인보류 / 원본재제출요청
    등급: str          # 논문 기준 근거 등급
    근거: list[str]
    다음행동: str
    손님안내문: str
    사장님카드: str


RESUBMIT_MSG = ("확인을 위해 휴대폰 카메라로 찍은 원본 사진을 다시 보내 주세요. "
                "메신저로 보낼 때는 원본 화질로 보내 주세요. "
                "화면 캡처나 편집 앱을 거친 사진은 확인이 어렵습니다.")


def grade_evidence(f: PhotoFacts, t: TimeCheck | None = None) -> Grade:
    """논문 표 13·29 기준으로 증빙 사진의 등급과 다음 행동을 정한다."""
    reasons: list[str] = []

    # 1) 메타데이터가 있는 경우: 생성·편집 프로그램 흔적 (표 13의 '조작 흔적을 알고자 하는 경우')
    if f.AI표기 or f.출처표시_C2PA:
        tool = ", ".join(f.생성도구) or "생성형 AI 도구"
        kind = ", ".join(f.AI표기) or "AI 생성·편집 출처 표시"
        reasons.append(f"파일 안에 출처 표시가 있습니다: {kind} ({tool}).")
        return Grade("확인보류", "메타데이터 있음 · 생성형 AI 흔적", reasons,
                     "환불 처리 전 담당자 확인. 손님에게 카메라 원본 재제출을 요청할 수 있음.",
                     RESUBMIT_MSG,
                     f"이 사진에는 {tool}로 만들거나 고친 기록이 남아 있습니다. 환불 전 원본 확인을 요청하세요.")
    if f.편집프로그램흔적:
        reasons.append(f"편집 프로그램 기록이 있습니다: {f.편집프로그램흔적}.")
        return Grade("확인보류", "메타데이터 있음 · 편집 프로그램 흔적", reasons,
                     "담당자 확인 후 필요하면 카메라 원본 재제출 요청.", RESUBMIT_MSG,
                     f"이 사진은 {f.편집프로그램흔적}을(를) 거쳤습니다. 편집 전 원본 확인을 요청하세요.")

    if f.시각조정흔적:
        reasons += f.시각조정흔적
        reasons.append("파일의 촬영 시각이 바뀌었을 수 있어 그대로 믿기 어렵습니다.")
        return Grade("확인보류", "메타데이터 있음 · 촬영 시각 조정 흔적", reasons,
                     "담당자 확인. 지금 촬영으로 다시 받기를 권함.",
                     "확인을 위해 제출 링크의 '지금 촬영'으로 한 장 더 찍어 보내 주세요.",
                     "사진의 촬영 시각이 나중에 바뀐 흔적이 있습니다. 지금 촬영으로 다시 받아 보세요.")

    # 2) 메타데이터가 없는 경우: 사라진 경로 (표 29, 무의적 소실은 최하위 증거)
    if f.캡처본:
        reasons.append("카메라 촬영본이 아니라 화면 캡처본입니다. 캡처 과정에서 원래 촬영 정보가 사라졌습니다.")
        return Grade("원본재제출요청", "메타데이터 소실 · 캡처 경로(최하위 증거)", reasons,
                     "손님에게 카메라 원본 재제출 요청.", RESUBMIT_MSG,
                     "손님이 보낸 사진은 캡처본이라 언제, 무엇을 찍었는지 확인할 수 없습니다. 원본 재제출을 요청했습니다.")
    if not f.촬영기기 and not f.촬영시각:
        reasons.append("촬영 기기와 촬영 시각이 모두 없습니다. 어떤 경로로 사라졌는지 파일만으로는 알 수 없습니다.")
        return Grade("원본재제출요청", "메타데이터 소실 · 경로 불명(최하위 증거)", reasons,
                     "손님에게 카메라 원본 재제출 요청.", RESUBMIT_MSG,
                     "손님이 보낸 사진에는 촬영 정보가 없어 증빙으로 쓰기 어렵습니다. 원본 재제출을 요청했습니다.")

    if not f.촬영기기 and not f.카메라노출값:
        reasons.append("촬영 시각은 있지만 찍은 기기 정보와 카메라 노출값이 없습니다. 카메라로 찍은 원본인지 확인할 수 없습니다.")
        return Grade("원본재제출요청", "메타데이터 일부 · 촬영 기기 없음", reasons,
                     "손님에게 카메라 원본 재제출 요청.", RESUBMIT_MSG,
                     "사진에 찍은 기기 정보가 없어 카메라 원본인지 확인할 수 없습니다. 원본 재제출을 요청했습니다.")

    # 3) 카메라 원본: 촬영 시각 확인 (표 13의 '촬영 일시를 알고자 하는 경우')
    if f.촬영기기:
        reasons.append(f"카메라 촬영 정보가 있습니다: {f.촬영기기}.")
    else:
        reasons.append("기기 이름은 지워졌지만 카메라 노출값(노출 시간·조리개·ISO)이 남아 있습니다.")
    if not f.촬영시각:
        reasons.append("촬영 시각이 기록되어 있지 않습니다(기기 시간 설정이 꺼져 있을 수 있음).")
        return Grade("원본재제출요청", "메타데이터 일부 · 촬영 시각 없음", reasons,
                     "손님에게 시간 설정을 켠 상태로 다시 찍은 사진 요청.",
                     "확인을 위해 휴대폰 카메라로 지금 다시 찍은 사진을 올려 주세요.",
                     "카메라 사진이지만 촬영 시각이 없어 사건 뒤에 찍었는지 확인할 수 없습니다.")
    if t is None:
        reasons.append(f"촬영 시각: {f.촬영시각}. 사건 시각(배달 완료·수령·반납 등)이 없어 비교하지 않았습니다.")
        return Grade("확인보류", "메타데이터 있음 · 사건 시각 미입력", reasons,
                     "사건 시각(배달 완료·수령·반납 등)을 넣고 다시 확인.", "", "사건 시각을 입력하면 비교 결과를 드립니다.")
    reasons.append(t.설명)
    if t.결과 == "사건후촬영":
        note = " (사진에 시간대 정보가 없어 한국 시간으로 계산)" if f.촬영시각_시간대추정 else ""
        return Grade("접수", "메타데이터 있음 · 촬영 시각 정상", reasons,
                     "정상 증빙으로 접수. 내용(이물·조리 상태)은 사장님과 담당자가 판단.", "",
                     f"카메라로 {t.기준} 뒤에 직접 찍은 사진입니다{note}. 사진 내용을 보고 판단하시면 됩니다.")
    return Grade("확인보류", "메타데이터 있음 · 촬영 시각 불일치", reasons,
                 "담당자 확인. 시각 차이를 근거로 손님에게 설명 요청 가능.",
                 "사진 촬영 시각이 거래 내역과 맞지 않습니다. 이번 건을 찍은 원본 사진을 다시 보내 주세요.",
                 f"사진 촬영 시각이 거래 시각과 맞지 않습니다: {t.설명}")


def check(data: bytes, delivered_at: str | None = None, claimed_at: str | None = None,
          event_label: str = "배달 완료") -> dict:
    """한 번에: 사실 읽기 → 사건 시각 비교 → 등급 판정"""
    f = read_photo_facts(data)
    t = compare_with_order(f.촬영시각, delivered_at, claimed_at, event_label=event_label) if delivered_at else None
    g = grade_evidence(f, t)
    return {"사진사실": asdict(f), "시각비교": asdict(t) if t else None, "판정": asdict(g)}
