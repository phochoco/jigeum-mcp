"""지금찍음 시험: 정상 발급·조회, 번호 도용, 일회용 코드(일치·재사용·만료·잠김), 만료, 취소, 수정 차단.
실행: STATE_DIR=$(mktemp -d) venv/bin/python test_jigeum.py
"""
import io
import os
import sys
import tempfile
import time

os.environ.setdefault("STATE_DIR", tempfile.mkdtemp())
import numpy as np
from PIL import Image
from starlette.testclient import TestClient

import jigeum_store as store
import jigeum_server as srv

OK = 0
FAIL = []


def check(name, cond, extra=""):
    global OK
    if cond:
        OK += 1
        print("  통과 ", name)
    else:
        FAIL.append(name)
        print("  실패 ", name, extra)


def photo(seed, w=1600, h=1200):
    rng = np.random.default_rng(seed)
    base = rng.integers(0, 255, (12, 16, 3), dtype=np.uint8)
    im = Image.fromarray(base).resize((w, h), Image.BICUBIC)
    b = io.BytesIO()
    im.save(b, "JPEG", quality=90)
    return b.getvalue()


def screenshot_png():
    b = io.BytesIO()
    Image.new("RGB", (1170, 2532), (250, 250, 250)).save(b, "PNG")
    return b.getvalue()


clock = {"t": time.time()}
store._now = lambda: clock["t"]
app = srv.mcp.streamable_http_app()
web = TestClient(app, base_url="http://127.0.0.1:8001")


def shoot(admin, data, consent=True, age_ms=0, ua=None):
    h = {"X-File-Time": str(int(clock["t"] * 1000) - age_ms), "Content-Type": "application/octet-stream",
         "User-Agent": ua or "Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"}
    if consent:
        h["X-Consent"] = "1"
    return web.post(f"/j/a/{admin}/shot", content=data, headers=h)


def admin_of(res):
    return res["판매자_촬영링크"].rsplit("/", 1)[1]


print("1. 발급과 촬영")
res = srv.create_capture("아이폰 15 128GB 블랙", "번개장터", "부산아이폰", "https://m.bunjang.co.kr/products/1")
num, adm = res["기록번호"], admin_of(res)
check("촬영 링크 발급", res["결과"].startswith("촬영 링크") and len(num) == 9)
check("촬영 전 조회는 촬영 대기", srv.verify_record(num)["기록상태"] == "촬영 대기")
check("판매자 화면 열림(1/2)", "1 / 2" in web.get(f"/j/a/{adm}").text)
check("촬영 전에는 공개 사진 없음", web.get(f"/j/r/{num}/img/0").status_code == 404)
check("PC에서는 촬영 거절", shoot(adm, photo(1), ua="Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) Chrome/130 Safari/537.36").status_code == 400)
check("PC에서 열면 휴대폰 안내가 보임", "휴대폰에서 열어 주세요" in web.get(f"/j/a/{adm}").text)
check("동의 없으면 거절", shoot(adm, photo(1), consent=False).status_code == 400)
check("오래된 파일(앨범)은 거절", shoot(adm, photo(1), age_ms=3600_000).status_code == 400)
check("시계가 4분 어긋난 휴대폰의 방금 찍은 사진은 받음", shoot(srv.create_capture("시계시험","당근","x")["판매자_촬영링크"].rsplit("/",1)[1], photo(77), age_ms=240_000).json()["ok"])
check("화면 캡처는 거절", shoot(adm, screenshot_png()).status_code == 400)
check("첫 사진 접수", shoot(adm, photo(1)).json()["ok"])
r = store.load(num)
check("추가 촬영 조건이 서버에서 정해짐", r["extra_prompt"] in store.EXTRA_PROMPTS and "2 / 2" in web.get(f"/j/a/{adm}").text)
check("같은 사진 다시 보내면 거절", shoot(adm, photo(1)).status_code == 400)
clock["t"] += 20
check("추가 사진 접수", shoot(adm, photo(2)).json()["ok"])
check("세 번째 사진은 거절(일회용 촬영)", shoot(adm, photo(3)).status_code == 400)

print("2. 번호만으로 조회")
v = srv.verify_record(num)
check("유효", v["기록상태"] == "유효", str(v))
check("소문자·줄표 없는 번호도 조회", srv.verify_record(num.replace("-", "").lower())["기록상태"] == "유효")
check("서버 접수 시각과 추가 촬영 요청이 나옴", "첫_사진_서버접수" in v["촬영기록"] and v["촬영기록"]["서버가_요청한_추가촬영"])
check("코드 없이 조회하면 코드 안내가 나옴", v["일회용코드"]["결과"] == "확인 안 함")
check("범위 문구 포함", "보증하지 않습니다" in v["이_기록의_범위"])
check("공개 기록 페이지와 사진", web.get(f"/j/r/{num}").status_code == 200 and web.get(f"/j/r/{num}/img/1").status_code == 200)
check("응답 6000자 이내", len(str(v)) < 6000, str(len(str(v))))

print("3. 거래 정보 대조(번호 도용)")
v = srv.verify_record(num, platform="번장", seller_name="부산 아이폰", product="아이폰15")
check("같은 거래는 다른 점 없음", v["거래정보_대조"]["다른_점"] == "없음", str(v["거래정보_대조"]))
v = srv.verify_record(num, platform="당근", seller_name="서울폰마켓", product="아이폰 15")
check("플랫폼·닉네임이 다르면 알려 줌", len(v["거래정보_대조"]["다른_점"]) == 2, str(v["거래정보_대조"]))

print("4. 일회용 확인 코드")
j = web.post(f"/j/a/{adm}/code").json()
code = j["code"]
check("코드 발급(6자리, 180초)", j["ok"] and len(code) == 6 and j["seconds"] == 180)
check("틀린 코드는 불일치", srv.verify_record(num, code="000000" if code != "000000" else "111111")["일회용코드"]["결과"] == "불일치")
check("맞는 코드는 일치", srv.verify_record(num, code=code[:3] + " " + code[3:])["일회용코드"]["결과"] == "일치")
check("같은 코드를 바로 다시 조회하면 방금 확인으로 처리(도구 재호출 대비)", srv.verify_record(num, code=code)["일회용코드"]["결과"] == "일치")
clock["t"] += 91
check("90초 뒤 같은 코드는 거절", srv.verify_record(num, code=code)["일회용코드"]["결과"] == "이미 쓴 코드")
code2 = web.post(f"/j/a/{adm}/code").json()["code"]
clock["t"] += 181
check("3분 지난 코드는 거절", srv.verify_record(num, code=code2)["일회용코드"]["결과"] == "시간 지난 코드")
for _ in range(5):
    srv.verify_record(num, code="999999")
code3 = web.post(f"/j/a/{adm}/code").json()["code"]
check("틀린 코드 5번으로는 잠기지 않음(남이 번호로 방해하지 못하게)", srv.verify_record(num, code=code3)["일회용코드"]["결과"] == "일치")
for _ in range(30):
    srv.verify_record(num, code="999998")
code3 = web.post(f"/j/a/{adm}/code").json()["code"]
check("틀린 코드 30번이면 잠김", srv.verify_record(num, code=code3)["일회용코드"]["결과"] == "잠김")
clock["t"] += 601
check("10분 뒤에는 새 코드로 확인 가능", srv.verify_record(num, code=web.post(f"/j/a/{adm}/code").json()["code"])["일회용코드"]["결과"] == "일치")
check("판매자 화면에 조회 현황", "코드 확인" in web.get(f"/j/a/{adm}").text)

print("5. 비슷한 사진(같은 사진을 다른 기록에)")
res2 = srv.create_capture("아이폰 15", "당근", "다른사람")
adm2 = admin_of(res2)
shoot(adm2, photo(1)); clock["t"] += 5; shoot(adm2, photo(9))
v2 = srv.verify_record(res2["기록번호"])
check("먼저 등록된 기록과 비슷하다고 알려 줌", isinstance(v2["비슷한_사진"], dict) and num in v2["비슷한_사진"]["다른기록"], str(v2.get("비슷한_사진")))

print("6. 구매자 요청용(30분), 만료, 취소")
res3 = srv.create_capture("닌텐도 스위치", "중고나라", "게임팔이", buyer_phrase="구매자 예준")
adm3, num3 = admin_of(res3), res3["기록번호"]
shoot(adm3, photo(11)); clock["t"] += 5; shoot(adm3, photo(12))
v3 = srv.verify_record(num3)
check("지정 문구가 기록에 고정", v3["등록된_판매정보"]["구매자_지정문구"] == "구매자 예준" and v3["기록종류"] == "구매자 요청용")
clock["t"] += 31 * 60
check("30분 뒤 기간 만료", srv.verify_record(num3)["기록상태"] == "기간 만료")
check("만료된 기록은 코드 발급 불가", web.post(f"/j/a/{adm3}/code").status_code == 400)
check("취소", srv.revoke_record(res["판매자_촬영링크"])["결과"] == "취소했습니다")
check("취소 뒤 조회", srv.verify_record(num)["기록상태"] == "판매자가 취소함")
check("취소된 기록 페이지 열림", web.get(f"/j/r/{num}").status_code == 200)
check("틀린 관리키로는 취소 불가", srv.revoke_record("a" * 32)["결과"] == "취소하지 못함")

print("6-2. 입금 계좌 힌트(중계 수법 대응)")
res6 = srv.create_capture("맥북 프로", "번개장터", "쿨거래남", payout_account_hint="국민은행 123456-78-901234")
adm6, num6 = admin_of(res6), res6["기록번호"]
check("계좌는 은행 이름과 끝 4자리만 저장", res6["고정된_판매정보"]["입금계좌_힌트"] == "국민 끝 1234" and "901234" not in open(store._path(num6), encoding="utf-8").read().replace("1234", "", 1), res6["고정된_판매정보"]["입금계좌_힌트"])
shoot(adm6, photo(41)); clock["t"] += 5; shoot(adm6, photo(42))
v6 = srv.verify_record(num6, payout_account="3333-01-5559999")
check("다른 계좌를 안내받았으면 다른 점으로 알려 줌", any("입금 계좌" in d for d in v6["거래정보_대조"]["다른_점"]) and "송금_전_확인" in v6, str(v6["거래정보_대조"]))
check("같은 끝자리는 다른 점 없음", srv.verify_record(num6, payout_account="끝자리 1234")["거래정보_대조"]["다른_점"] == "없음")
clock["t"] += 121
res7 = srv.create_capture("추가촬영 시간시험", "당근", "x"); adm7 = admin_of(res7)
shoot(adm7, photo(51)); clock["t"] += 121
check("추가 촬영 2분 넘기면 거절", shoot(adm7, photo(52)).status_code == 400 and srv.verify_record(res7["기록번호"])["기록상태"] == "촬영 시간 지남")

print("7. 없는 번호, 잘못된 번호, 시간 초과")
check("없는 번호", srv.verify_record("ABCD-2345")["기록상태"] == "등록된 기록 없음")
check("형식 오류", srv.verify_record("12")["기록상태"] == "번호 형식 오류")
res4 = srv.create_capture("책", "당근", "책방")
clock["t"] += 31 * 60
check("30분 안에 촬영 안 하면 시간 지남", srv.verify_record(res4["기록번호"])["기록상태"] == "촬영 시간 지남")
check("시간 지난 링크로는 사진 못 보냄", shoot(admin_of(res4), photo(20)).status_code == 400)
check("필수 정보 없으면 발급 안 됨", srv.create_capture("", "당근", "x")["결과"] == "만들지 못함")
check("없는 관리키 화면 404", web.get("/j/a/" + "b" * 32).status_code == 404)
check("없는 기록 페이지 404", web.get("/j/r/ABCD-2345").status_code == 404)

print("8. 심사용 예시 기록(만료 없음)")
res5 = srv.create_capture("예시 상품", "당근", "예시판매자")
adm5, num5 = admin_of(res5), res5["기록번호"]
shoot(adm5, photo(31)); clock["t"] += 5; shoot(adm5, photo(32))
store.pin(num5)
clock["t"] += 10 * 86400
v5 = srv.verify_record(num5)
check("고정한 기록은 10일 뒤에도 유효", v5["기록상태"] == "유효" and "예시" in v5.get("참고", ""))
check("예시 기록은 취소 불가(도구)", srv.revoke_record(adm5)["결과"] == "취소하지 못함")
check("예시 기록은 취소 불가(페이지)", web.post(f"/j/a/{adm5}/revoke").status_code == 400 and srv.verify_record(num5)["기록상태"] == "유효")
c1 = web.post(f"/j/a/{adm5}/code").json()["code"]; c2 = web.post(f"/j/a/{adm5}/code").json()["code"]
check("코드 두 개를 따로 만들어도 둘 다 확인됨(심사위원 여러 명)", srv.verify_record(num5, code=c1)["일회용코드"]["결과"] == "일치" and srv.verify_record(num5, code=c2)["일회용코드"]["결과"] == "일치")
check("예시 기록에서도 코드 발급·확인", srv.verify_record(num5, code=web.post(f"/j/a/{adm5}/code").json()["code"])["일회용코드"]["결과"] == "일치")

print(f"\n통과 {OK}, 실패 {len(FAIL)}")
if FAIL:
    print("실패 항목:", FAIL)
    sys.exit(1)
