import sys; import os; sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import listing_check as L
ok=fail=0
def c(n,cond,x=""):
    global ok,fail
    print(("  통과 " if cond else "  실패 ")+n, "" if cond else x); ok+=cond; fail+=not cond
c("번개장터 주소", L.listing_key("https://m.bunjang.co.kr/products/83929985")==("번개장터","83929985"))
c("당근 주소", L.listing_key("https://www.daangn.com/kr/buy-sell/%ED%81%AC-bn54rq14emop/")==("당근","bn54rq14emop"))
c("다른 사이트 거부", L.listing_key("https://evil.com/kr/buy-sell/x-abc")is None and L.listing_key("http://169.254.169.254/")is None)
c("비슷한 도메인 거부", L.listing_key("https://daangn.com.evil.com/kr/buy-sell/x-a/") is None and L.listing_key("https://m.bunjang.co.kr.evil.com/products/123456") is None)
f=lambda p,k,u:("아이패드", "팝니다\n지금찍음 기록번호 S5AZ-8T2D 입니다")
r=L.check("https://m.bunjang.co.kr/products/83929985","S5AZ-8T2D",fetch=f); c("번호 있음",r["결과"]=="매물 글에 기록번호 있음",r)
f2=lambda p,k,u:("아이패드", "팝니다 S5AZ 8T2D")
c("띄어 쓴 번호도 찾음",L.check("https://m.bunjang.co.kr/products/83929985","S5AZ-8T2D",fetch=f2)["결과"]=="매물 글에 기록번호 있음")
f3=lambda p,k,u:("아이패드","팝니다")
c("번호 없음",L.check("https://m.bunjang.co.kr/products/83929985","S5AZ-8T2D",fetch=f3)["결과"]=="매물 글에 기록번호 없음")
def f4(p,k,u): raise OSError("x")
c("열지 못함",L.check("https://m.bunjang.co.kr/products/83929985","S5AZ-8T2D",fetch=f4)["결과"]=="확인 못 함")
c("지원 안 하는 주소",L.check("https://joongna.com/1","S5AZ-8T2D")["결과"]=="확인 못 함")
print(f"\n통과 {ok}, 실패 {fail}")

# 조회 결과에 붙는 '매물_확인' 판단
os.environ.setdefault("STATE_DIR", __import__("tempfile").mkdtemp())
import jigeum_server as S
L._fetch_orig = L._fetch
L.check.__defaults__ = (lambda p, k, u: ("아이패드", "지금찍음 S5AZ-8T2D"),)
base = {"기록번호": "S5AZ-8T2D", "등록된_판매정보": {"매물주소": "https://m.bunjang.co.kr/products/111111"}}
r = S._listing_result(base, "https://m.bunjang.co.kr/products/222222")
c("기록 매물과 보는 매물이 다르면 '다른 매물'", r["결과"] == "다른 매물", r)
r = S._listing_result(base, "https://m.bunjang.co.kr/products/111111")
c("같은 매물이면 매물 글 확인", r["결과"] == "매물 글에 기록번호 있음", r)
r = S._listing_result({"기록번호": "S5AZ-8T2D", "등록된_판매정보": {"매물주소": "등록 안 함"}}, "https://m.bunjang.co.kr/products/333333")
c("기록에 매물 주소가 없으면 베껴 적기 주의를 붙임", "주의" in r, r)
r = S._listing_result({"기록번호": "S5AZ-8T2D", "등록된_판매정보": {"매물주소": "등록 안 함"}}, None)
c("주소가 하나도 없으면 확인 안 함", r["결과"] == "확인 안 함", r)
print(f"\n최종 통과 {ok}, 실패 {fail}")
