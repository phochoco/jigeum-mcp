"""지금찍음: 중고거래 촬영 기록 확인 MCP 서버

도구
- create_capture: 판매 정보를 고정하고 촬영 링크를 만든다(판매자)
- verify_record: 기록번호로 촬영 기록을 조회하고, 지금 거래 정보와 대조하고, 일회용 확인 코드를 확인한다(구매자)
- revoke_record: 관리키로 기록을 취소한다(판매자)

페이지(키 없이 열림)
- /j/a/<관리키>: 판매자 화면. 촬영 → 기록번호 → 일회용 확인 코드 발급 → 취소
- /j/r/<기록번호>: 공개 기록 페이지. 접수 시각과 사진 두 장

사진만 보고 AI 생성 여부를 가리지 않는다. 채팅 첨부 사진은 이 서버로 오지 않으므로 촬영은 링크의 카메라로만 받는다.
실행: python jigeum_server.py (streamable-http, 포트 8000, 경로 /mcp)
환경 변수: JIGEUM_PORT(기본 8000), MCP_PATH(기본 /mcp), STATE_DIR(기록 저장 폴더), PUBLIC_URL(촬영 링크에 쓸 공개 주소)
"""
import hashlib
import html
import json
import os
import re

from mcp.server.fastmcp import Context, FastMCP, Image
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse, Response

import jigeum_store as store

mcp = FastMCP("jigeum-capture-record", host=os.environ.get("HOST", "0.0.0.0"),
              port=int(os.environ.get("JIGEUM_PORT", "8000")),
              streamable_http_path=os.environ.get("MCP_PATH", "/mcp"))
# 서버 구성
#  ledger: 기록 서버(카카오 빌더 안). 도구, 기록, 사진 검사, 축소본, 지문, 접수 시각을 모두 가진다
#  front : 촬영 화면(mcp.filmdrim.com). 휴대폰에서 여는 페이지만. 사진 원본을 기록 서버로 넘기고 아무것도 저장하지 않는다
#          (심사용 예시 3건의 사본만 두고 기록 서버가 비면 되살린다)
#  single: 한 서버에서 다 한다(시험용)
MODE = os.environ.get("JIGEUM_MODE", "single")
PUBLIC_URL = os.environ.get("PUBLIC_URL", "https://mcp.filmdrim.com" if MODE == "ledger" else "").rstrip("/")
LEDGER_URL = os.environ.get("LEDGER_URL", "")
LEDGER_KEY_FILE = os.environ.get("LEDGER_KEY_FILE", "/etc/bemyagent/platform_key")


def _base(ctx=None) -> str:
    """촬영 링크와 기록 페이지에 쓸 공개 주소. PUBLIC_URL이 없으면 요청이 들어온 주소를 쓴다."""
    if PUBLIC_URL:
        return PUBLIC_URL
    try:
        h = ctx.request_context.request.headers
        host = h.get("x-forwarded-host") or h.get("host")
        if host:
            return f"{h.get('x-forwarded-proto', 'https').split(',')[0].strip()}://{host.split(',')[0].strip()}"
    except Exception:
        pass
    return ""
MOBILE = re.compile(r"Android|iPhone|iPod|Mobile", re.I)   # PC에서는 파일 선택 창이 열리므로 촬영을 받지 않는다
NOSTORE = {"Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex"}


# ---------------- MCP 도구 ----------------

@mcp.tool()
def create_capture(product: str, platform: str, seller_name: str, listing_url: str | None = None,
                   buyer_phrase: str | None = None, payout_account_hint: str | None = None,
                   ctx: Context = None) -> dict:
    """[판매자용] 중고 물건의 촬영 기록을 만들기 위한 촬영 링크를 발급합니다.
    판매자가 링크를 휴대폰에서 열어 카메라로 지금 두 장(기본 1장, 서버가 무작위로 요청하는 추가 1장)을 찍으면
    기록번호가 유효해집니다. 판매 정보는 이 호출에서 고정되고 촬영 뒤에는 바꿀 수 없습니다.
    product: 상품명(예: '아이폰 15 128GB 블랙'). platform: 파는 곳(예: '당근', '번개장터', '중고나라').
    seller_name: 그 플랫폼에서 쓰는 판매자 닉네임. listing_url: 매물 글 주소(당근 또는 번개장터). 꼭 받아서 넣으세요.
    매물 주소가 고정되고 판매자가 매물 글 본문에 기록번호를 적으면, 구매자가 조회할 때 서버가 매물 글을 직접 읽어
    이 기록과 매물 계정이 이어져 있는지 확인합니다.
    buyer_phrase: 구매자가 넣어 달라고 한 문구(예: 구매자 닉네임). 넣으면 그 구매자만을 위한 30분짜리 기록이 되고,
    안 넣으면 누구에게나 보여 줄 수 있는 24시간짜리 기록이 됩니다.
    payout_account_hint: 돈을 받을 계좌의 은행 이름과 계좌 끝 4자리(예: '국민 1234'). 선택이지만 권합니다.
    구매자가 안내받은 계좌와 대조할 수 있어, 남이 이 기록을 내세워 자기 계좌로 돈을 받는 수법을 막습니다.
    계좌번호 전체가 들어와도 은행 이름과 끝 4자리만 저장합니다.
    이름·전화번호·계좌번호 전체 같은 개인정보는 넣지 마세요.
    채팅에 첨부한 사진은 이 도구로 넘어오지 않습니다. 사진은 반드시 촬영 링크에서 찍어야 합니다."""
    try:
        r, admin = store.create(product, platform, seller_name, listing_url, buyer_phrase, payout_account_hint)
    except ValueError as e:
        return {"결과": "만들지 못함", "이유": str(e)}
    return {"결과": "촬영 링크를 만들었습니다",
            "기록번호": r["number"],
            "기록상태": "촬영 대기(사진 두 장이 들어오면 유효로 바뀝니다)",
            "판매자_촬영링크": f"{_base(ctx)}/j/a/{admin}",
            "촬영링크_주의": f"판매자만 쓰는 주소입니다. 남에게 보내지 마세요. {store.SESSION_MIN}분 안에 촬영을 시작해야 합니다. 이 주소에서 일회용 확인 코드 발급과 취소도 합니다.",
            "기록종류": r["kind"],
            "유효기간": f"촬영을 마친 때부터 {store.BUYER_MIN}분" if r["buyer_phrase"] else f"촬영을 마친 때부터 {store.OPEN_HOURS}시간",
            "고정된_판매정보": {"상품": r["product"], "플랫폼": r["platform"], "판매자_닉네임": r["seller"],
                           "매물주소": r["listing_url"] or "없음", "구매자_지정문구": r["buyer_phrase"] or "없음",
                           "입금계좌_힌트": r.get("payout") or "등록 안 함(권장: 은행 이름과 계좌 끝 4자리)"},
            "구매자에게_알릴_것": f"매물 글 본문에 '지금찍음 기록번호 {r['number']}'를 적어 두세요. 구매자가 조회하면 서버가 매물 글을 직접 읽어 "
                                f"이 기록과 매물이 이어져 있는지 확인합니다.",
            "이_기록의_범위": store.NOTICE}


@mcp.tool()
def verify_record(record_number: str, code: str | None = None, platform: str | None = None,
                  seller_name: str | None = None, product: str | None = None,
                  payout_account: str | None = None, listing_url: str | None = None, ctx: Context = None) -> dict:
    """[구매자용] 기록번호(XXXX-XXXX)로 촬영 기록을 조회합니다. 한 번 호출로 기록 상태(유효 / 기간 만료 /
    판매자가 취소함 / 촬영 대기 / 등록된 기록 없음), 촬영 전에 고정된 판매 정보, 서버가 사진을 받은 시각,
    서버가 요청한 추가 촬영 내용, 이 서비스에 먼저 등록된 비슷한 사진 여부, 사진을 볼 주소를 돌려줍니다.
    platform, seller_name, product: 구매자가 지금 보고 있는 거래의 플랫폼, 판매자 닉네임, 상품명. 사용자가 말했다면
    반드시 넣으세요. 기록과 다르면 '다른_점'에 나옵니다(남의 번호를 베낀 경우를 찾는 방법).
    code: 판매자가 불러 준 6자리 일회용 확인 코드. 있으면 넣으세요. 코드는 판매자 화면에서만 만들 수 있고 3분 동안
    한 번만 쓸 수 있습니다. 일치하면 지금 대화 중인 상대가 그 기록의 관리 화면을 쓰고 있다는 뜻입니다.
    payout_account: 구매자가 판매자에게 안내받은 입금 계좌(끝 4자리만 넣어도 됨). 기록에 고정된 계좌 끝자리와 다르면
    '다른_점'에 나옵니다. 끝 4자리만 비교하고 저장하지 않습니다.
    listing_url: 구매자가 지금 보고 있는 매물 주소(당근 또는 번개장터). 있으면 넣으세요. 서버가 매물 글을 직접 열어
    기록번호가 적혀 있는지, 기록에 고정된 매물과 같은 매물인지 확인합니다('매물_확인').
    이 도구는 사기 여부, 물건의 진위, AI 생성 여부를 판정하지 않습니다."""
    out = store.verify(record_number, code, platform, seller_name, product, _base(ctx), payout_account)
    if out.get("기록상태") == "유효":
        try:
            out["매물_확인"] = _listing_result(out, listing_url)
        except Exception:
            out["매물_확인"] = {"결과": "확인 못 함", "이유": "매물 확인 중 오류가 났습니다."}
    return out


def _listing_result(out: dict, buyer_url: str | None) -> dict:
    import listing_check
    rec_url = (out.get("등록된_판매정보") or {}).get("매물주소")
    rec_url = None if not rec_url or rec_url == "등록 안 함" else rec_url
    rk, bk = listing_check.listing_key(rec_url), listing_check.listing_key(buyer_url)
    if rec_url and buyer_url and rk and bk and rk != bk:
        return {"결과": "다른 매물",
                "뜻": "이 기록은 다른 매물 주소로 만들어졌습니다. 남의 기록번호를 자기 매물에 베껴 적은 경우일 수 있습니다. 송금하지 말고 판매자에게 이 매물로 새 기록을 요청하세요.",
                "기록의_매물주소": rec_url, "지금_보는_매물주소": buyer_url}
    target = rec_url or buyer_url
    if not target:
        return {"결과": "확인 안 함", "뜻": "매물 주소가 없어 확인하지 않았습니다. 매물 주소를 알려 주시면 매물 글에 기록번호가 적혀 있는지 서버가 직접 확인합니다."}
    res = listing_check.check(target, out["기록번호"])
    if not rec_url and res.get("결과") == "매물 글에 기록번호 있음":
        res["주의"] = "기록을 만들 때 매물 주소를 고정하지 않아, 판매자가 남의 번호를 베껴 적었는지는 가릴 수 없습니다. 일회용 확인 코드를 함께 받으세요."
    return res


PHOTO_SIDE = int(os.environ.get("JIGEUM_PHOTO_SIDE", "256"))   # AI에게 보여 줄 때 한 장의 긴 변


def _photo_for_model(b: bytes) -> bytes:
    from PIL import Image as PILImage
    import io
    im = PILImage.open(io.BytesIO(b)).convert("RGB")
    im.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
    out = io.BytesIO()
    im.save(out, "JPEG", quality=70)
    return out.getvalue()


def _pair_for_model(a: bytes, b: bytes) -> bytes:
    """두 장을 왼쪽(사진1)·오른쪽(사진2)으로 붙여 작은 한 장으로 만든다. 플랫폼이 큰 이미지를 잘라 넘기는 문제를 피하려는 것"""
    from PIL import Image as PILImage
    import io
    ims = [PILImage.open(io.BytesIO(x)).convert("RGB") for x in (a, b)]
    for im in ims:
        im.thumbnail((PHOTO_SIDE, PHOTO_SIDE))
    w, h = sum(i.width for i in ims) + 8, max(i.height for i in ims)
    canvas = PILImage.new("RGB", (w, h), (255, 255, 255))
    canvas.paste(ims[0], (0, 0))
    canvas.paste(ims[1], (ims[0].width + 8, 0))
    out = io.BytesIO()
    canvas.save(out, "JPEG", quality=70)
    return out.getvalue()


@mcp.tool()
def view_photos(record_number: str) -> list:
    """[구매자용] 촬영 기록의 사진 두 장을 직접 봅니다. verify_record 결과가 '유효', '기간 만료', '판매자가 취소함'일 때
    이어서 부르세요. 첫 장은 판매자가 처음 찍은 사진, 둘째 장은 서버가 무작위로 요청한 추가 촬영입니다.
    사진을 보고 다음을 판단해 사용자에게 근거와 함께 짧게 알리세요.
    1) 둘째 사진이 '서버가_요청한_추가촬영' 내용대로 찍혔는가
    2) 두 사진이 같은 물건인가
    3) 사진 속 물건이 기록의 상품명과(사용자가 말했다면 지금 거래의 상품과도) 맞는가
    4) 모니터·휴대폰 화면을 다시 찍은 흔적(화면 테두리, 줄무늬, 픽셀 격자, 빛 반사)이 보이는가
    눈으로 본 판단이므로 '보입니다/보이지 않습니다'로 말하고 단정하지 마세요. 판단이 애매하면 애매하다고 하세요."""
    try:
        r = store.load(record_number)
        pair = _pair_for_model(store.load_shot(r["number"], 0), store.load_shot(r["number"], 1))
    except Exception:
        return ["이 기록에는 볼 수 있는 사진이 없습니다. 기록번호를 확인하거나, 촬영이 끝난 기록인지 확인해 주세요."]
    head = {"기록번호": r["number"], "기록상태": store.status(r), "상품": r["product"],
            "서버가_요청한_추가촬영": r.get("extra_prompt") or "없음",
            "사진": "한 장에 두 사진을 나란히 붙였습니다. 왼쪽이 판매자가 처음 찍은 사진, 오른쪽이 추가 촬영 요청에 맞춰 찍은 사진입니다."}
    return [json.dumps(head, ensure_ascii=False), Image(data=pair, format="jpeg")]


@mcp.tool()
def revoke_record(admin_key: str) -> dict:
    """[판매자용] 관리키로 촬영 기록을 취소합니다. 물건이 팔렸거나 번호가 도용됐을 때 씁니다.
    admin_key: 판매자 촬영링크 주소의 /j/a/ 뒤에 있는 값(주소 전체를 넣어도 됩니다). 취소는 되돌릴 수 없습니다."""
    key = (admin_key or "").strip().rstrip("/").split("/")[-1]
    try:
        r = store.revoke(key)
    except LookupError:
        return {"결과": "취소하지 못함", "이유": "관리키가 맞지 않습니다. 촬영 링크 주소를 그대로 넣어 주세요."}
    except ValueError as e:
        return {"결과": "취소하지 못함", "이유": str(e)}
    return {"결과": "취소했습니다", "기록번호": r["number"], "취소시각": store._iso(r["revoked"]),
            "안내": "이제 이 번호를 조회하면 '판매자가 취소함'으로 나옵니다."}


UPLOAD_PART = 2_000_000           # 촬영 화면이 사진 원본을 나눠 보내는 크기(바이트)
UPLOAD_MAX_PARTS = 16             # 2MB x 16 = 32MB까지(사진 상한 30MB)
_UP_ID = re.compile(r"^[0-9a-f]{32}$")


def _up_dir(upload: str) -> str:
    if not _UP_ID.match(upload or ""):
        raise ValueError("올리기 번호가 맞지 않습니다.")
    return store._dir("uploads", upload)


def _up_clean() -> None:
    """10분 넘게 끝나지 않은 올리기 조각을 지운다"""
    import shutil
    import time
    base = store._dir("uploads")
    for d in os.listdir(base):
        p = os.path.join(base, d)
        if time.time() - os.path.getmtime(p) > 600:
            shutil.rmtree(p, ignore_errors=True)


def _front_local(op: str, admin: str = "", number: str = "", upload: str = "", part: int = 0, parts: int = 0,
                 file_ms: int = 0, idx: int = 0, data_b64: str = "", record_json: str = "") -> dict:
    import base64
    import shutil
    try:
        if op == "state":
            return {"ok": True, "r": store.view(store.find_admin(admin))}
        if op == "part":   # 사진 원본 조각. 기록 서버의 임시 폴더에만 둔다
            if not (0 <= int(part) < int(parts) <= UPLOAD_MAX_PARTS):
                raise ValueError("사진 조각 번호가 맞지 않습니다.")
            store.find_admin(admin)
            raw = base64.b64decode(data_b64, validate=True)
            if len(raw) > UPLOAD_PART:
                raise ValueError("사진 조각이 너무 큽니다.")
            with open(os.path.join(_up_dir(upload), f"{int(part):02d}"), "wb") as f:
                f.write(raw)
            return {"ok": True}
        if op == "shot":   # 조각을 모아 원본을 만들고, 이 서버에서 살피고 접수한다. 원본은 바로 지운다
            d = _up_dir(upload)
            try:
                names = [f"{i:02d}" for i in range(int(parts))]
                if not names or any(not os.path.exists(os.path.join(d, n)) for n in names):
                    raise ValueError("사진이 끝까지 오지 않았습니다. 다시 찍어 주세요.")
                data = b"".join(open(os.path.join(d, n), "rb").read() for n in names)
            finally:
                shutil.rmtree(d, ignore_errors=True)
                _up_clean()
            return {"ok": True, "r": store.view(store.add_shot(admin, data, int(file_ms or 0)))}
        if op == "img":    # 공개 기록 페이지에 보여 줄 축소본
            return {"ok": True, "b64": base64.b64encode(store.load_shot(number, int(idx))).decode()}
        if op == "code":
            _, code = store.issue_code(admin)
            return {"ok": True, "code": code, "seconds": store.CODE_SEC}
        if op == "revoke":
            return {"ok": True, "r": store.view(store.revoke(admin))}
        if op == "public":
            return {"ok": True, "r": store.view(store.load(number))}
        if op == "restore":   # 심사용 예시 기록 3건만. 기록 서버가 새로 떠서 비었을 때 되살린다
            photos = [base64.b64decode(x) if x else b"" for x in (json.loads(data_b64) if data_b64 else [])]
            return {"ok": True, "restored": store.restore(json.loads(record_json), photos)}
        return {"ok": False, "kind": "value", "error": "모르는 요청입니다."}
    except LookupError as e:
        return {"ok": False, "kind": "lookup", "error": str(e)}
    except ValueError as e:
        return {"ok": False, "kind": "value", "error": str(e)}
    except Exception:
        return {"ok": False, "kind": "value", "error": "사진을 읽지 못했습니다. 다시 찍어 주세요."}


if MODE != "front":
    @mcp.tool()
    def front_op(op: str, admin: str = "", number: str = "", upload: str = "", part: int = 0, parts: int = 0,
                 file_ms: int = 0, idx: int = 0, data_b64: str = "", record_json: str = "") -> dict:
        """[내부용. 에이전트는 쓰지 않습니다] 판매자가 휴대폰으로 여는 촬영 화면(웹 페이지)이 이 기록 서버와 주고받는 통로입니다.
        촬영 화면은 아무것도 저장하지 않고, 사진 원본을 이 서버로 넘깁니다. 사진 검사, 축소본, 지문, 접수 시각은 모두 이 서버가 만듭니다.
        op: state(관리키로 기록 보기), part(사진 원본 조각, 2MB씩), shot(조각을 모아 사진 한 장 접수),
        img(공개 페이지용 축소본), code(일회용 확인 코드 발급), revoke(기록 취소), public(기록번호로 공개 정보 보기),
        restore(심사용 예시 기록 되살리기)."""
        return _front_local(op, admin, number, upload, part, parts, file_ms, idx, data_b64, record_json)


async def _front_remote(calls: list) -> list:
    """기록 서버에 한 연결로 여러 요청을 보낸다"""
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    with open(LEDGER_KEY_FILE, encoding="utf-8") as f:
        key = f.read().strip()
    out = []
    async with streamablehttp_client(LEDGER_URL, headers={"x-api-key": key}) as (rd, wr, _):
        async with ClientSession(rd, wr) as s:
            await s.initialize()
            for op, kw in calls:
                res = await s.call_tool("front_op", {"op": op, **{k: v for k, v in kw.items() if v not in (None, "")}})
                if res.isError:
                    raise RuntimeError("기록 서버가 요청을 처리하지 못했습니다.")
                o = json.loads(res.content[0].text)
                out.append(o)
                if not o.get("ok"):
                    break
    return out


def _raise(out: dict) -> dict:
    if not out.get("ok"):
        raise (LookupError if out.get("kind") == "lookup" else ValueError)(out.get("error") or "처리하지 못했습니다.")
    return out


async def backend(op: str, **kw) -> dict:
    """페이지가 기록을 읽고 쓰는 통로. front면 기록 서버에 묻고, 아니면 이 서버의 저장소를 쓴다.
    없는 기록은 LookupError, 거절은 ValueError로 올린다."""
    out = (await _front_remote([(op, kw)]))[0] if MODE == "front" else _front_local(op, **kw)
    return _raise(out)


async def send_photo(admin: str, data: bytes, file_ms: int) -> dict:
    """사진 원본을 2MB씩 나눠 기록 서버로 넘기고 접수를 요청한다. 이 서버에는 남기지 않는다"""
    import base64
    import secrets
    if not data:
        raise ValueError("사진이 비어 있습니다.")
    if len(data) > store.MAX_BYTES:
        raise ValueError("사진이 너무 큽니다(30MB까지).")
    upload = secrets.token_hex(16)
    chunks = [data[i:i + UPLOAD_PART] for i in range(0, len(data), UPLOAD_PART)]
    calls = [("part", {"admin": admin, "upload": upload, "part": i, "parts": len(chunks),
                       "data_b64": base64.b64encode(c).decode()}) for i, c in enumerate(chunks)]
    calls.append(("shot", {"admin": admin, "upload": upload, "parts": len(chunks), "file_ms": file_ms}))
    if MODE == "front":
        outs = await _front_remote(calls)
    else:
        outs = []
        for op, kw in calls:
            outs.append(_front_local(op, **kw))
            if not outs[-1].get("ok"):
                break
    for o in outs:
        _raise(o)
    return outs[-1]


def _st(r) -> str:
    return r.get("st") or store.status(r)


# ---------------- 페이지 ----------------
# 본뜬 실물: 모바일 승차권과 등기 접수증. 보증하는 문서가 아니라 '언제 무엇이 접수됐는지'를 적는 문서다.

CSS = """*{box-sizing:border-box}
:root{--bg:#e3e8f0;--ink:#0f172a;--sub:#475569;--cap:#64748b;--line:#d5dce6;--navy:#0d3b66;--navy2:#061a30;--blue:#1d4ed8;--warn:#9a3412;
--mono:ui-monospace,"SF Mono",SFMono-Regular,Menlo,Consolas,"Roboto Mono",monospace}
body{font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Pretendard","Noto Sans KR","Malgun Gothic",sans-serif;margin:0;padding:18px 14px 40px;background:var(--bg);color:var(--ink);-webkit-text-size-adjust:100%;line-height:1.55;word-break:keep-all}
.w{max-width:460px;margin:0 auto}
.top{display:flex;justify-content:space-between;align-items:baseline;padding:2px 4px 12px}
.brand{font-weight:800;font-size:17px;letter-spacing:-.3px;color:var(--navy2)}.role{font-size:12px;color:var(--cap)}
.pass{position:relative;background:#fff;border-radius:18px;overflow:hidden;box-shadow:0 1px 0 rgba(255,255,255,.9) inset,0 2px 4px rgba(6,26,48,.08),0 22px 48px -18px rgba(6,26,48,.38)}
.hd{position:relative;overflow:hidden;color:#fff;padding:18px 20px 16px;background:linear-gradient(135deg,#061a30 0%,#0d3b66 52%,#1a5c96 100%)}
.hd:before{content:"";position:absolute;inset:0;background:repeating-linear-gradient(115deg,rgba(255,255,255,.045) 0 1px,transparent 1px 7px);pointer-events:none}
.hd:after{content:"";position:absolute;top:-60%;bottom:-60%;width:38%;left:-60%;transform:rotate(18deg);background:linear-gradient(90deg,transparent,rgba(255,255,255,.26),transparent);animation:sweep 7s ease-in-out infinite;pointer-events:none}
@keyframes sweep{0%,20%{left:-60%}75%,100%{left:130%}}
.hr{display:flex;justify-content:space-between;align-items:center;position:relative;z-index:1}
.ht{font-size:14px;font-weight:700;letter-spacing:.5px;opacity:.92}
.stamp{display:inline-flex;align-items:center;gap:6px;font-size:12.5px;font-weight:800;letter-spacing:.5px;padding:4px 9px;border:1.5px solid rgba(255,255,255,.75);border-radius:4px;background:rgba(255,255,255,.08)}
.stamp i{width:7px;height:7px;border-radius:50%;background:#7dd3fc;box-shadow:0 0 0 0 rgba(125,211,252,.8);animation:pulse 1.6s ease-out infinite}
@keyframes pulse{to{box-shadow:0 0 0 9px rgba(125,211,252,0)}}
.lb{font-size:11px;color:var(--cap);letter-spacing:.3px;margin:0 0 3px}
.hd .lb{color:rgba(255,255,255,.62);margin-top:12px;position:relative;z-index:1}
.num{font-family:var(--mono);font-variant-numeric:tabular-nums;font-size:34px;font-weight:700;letter-spacing:3px;line-height:1.15;position:relative;z-index:1;text-shadow:0 1px 0 rgba(0,0,0,.35)}
.mi{display:block;font-family:var(--mono);font-size:9.5px;letter-spacing:2.2px;color:#c7d9e9;opacity:.8;margin-top:2px}.hp{font-size:15px;font-weight:700;margin-top:12px;position:relative;z-index:1}.hp small{display:block;font-size:12.5px;font-weight:400;color:rgba(255,255,255,.75)}
.hm{font-size:12.5px;color:rgba(255,255,255,.8);margin-top:8px;position:relative;z-index:1}
.foil{height:8px;background:linear-gradient(110deg,#94bcd8,#bfffea,#d6edff,#e6c8ff,#ffd6e5,#fff,#94bcd8,#bfffea,#d6edff,#e6c8ff,#ffd6e5,#fff,#94bcd8);background-size:200% 100%;animation:foil 6s linear infinite}
@keyframes foil{to{background-position:-200% 0}}
.live{display:flex;align-items:center;gap:8px;flex-wrap:wrap;padding:9px 20px;font-size:12px;color:var(--sub);background:#f4f7fb;border-bottom:1px solid var(--line)}
.live b{font-family:var(--mono);font-variant-numeric:tabular-nums;font-weight:600;color:var(--ink);font-size:12.5px}
.live .dot{width:7px;height:7px;border-radius:50%;background:var(--blue);animation:blink 1s steps(2,jump-none) infinite}
@keyframes blink{50%{opacity:.25}}
.live em{font-style:normal;color:var(--cap);flex-basis:100%;font-size:11.5px;padding-left:15px}
.dead .hd{background:linear-gradient(135deg,#2b313b,#4a5362)}.dead .hd:after{display:none}.dead .foil{animation:none;background:#aab2bf}.dead .stamp i{animation:none;background:#cbd5e1}
.wait .stamp i{background:#fde68a;box-shadow:none;animation:blink 1s steps(2,jump-none) infinite}
.notch{position:relative;height:0;border-top:1.5px dashed #c3ccd9;margin:0 14px}
.notch:before,.notch:after{content:"";position:absolute;top:-11px;width:22px;height:22px;border-radius:50%;background:var(--bg);box-shadow:inset 0 2px 3px rgba(6,26,48,.12)}
.notch:before{left:-25px}.notch:after{right:-25px}
.bd{padding:18px 20px 20px;background:repeating-radial-gradient(circle at 0 0,rgba(13,59,102,.022) 0 1px,transparent 1px 9px),repeating-radial-gradient(circle at 100% 0,rgba(13,59,102,.022) 0 1px,transparent 1px 9px),#fff}
h2{font-size:13px;margin:20px 0 8px;color:var(--navy);font-weight:800;letter-spacing:.2px}h2:first-child{margin-top:0}
p{margin:6px 0}.sub{color:var(--sub);font-size:14px}.small{font-size:12.5px;color:var(--cap)}
.kv{border:1px solid var(--line);border-radius:8px;overflow:hidden;font-size:14.5px;background:#fff}
.kv div{display:grid;grid-template-columns:86px 1fr;border-top:1px solid var(--line)}.kv div:first-child{border-top:0}
.kv b{background:#f4f7fb;color:var(--sub);font-weight:500;font-size:12.5px;padding:9px 10px;border-right:1px solid var(--line)}.kv span{padding:8px 11px;word-break:break-all}
.ask{border-left:4px solid var(--navy);background:#eef3f9;border-radius:0 10px 10px 0;padding:14px 16px;margin:14px 0;font-size:17px;font-weight:700;line-height:1.5}
.ask small{display:block;font-size:12px;font-weight:600;color:var(--navy);margin-bottom:4px;font-family:var(--mono)}
.terms{font-size:13px;color:var(--sub);margin:12px 0;padding:0 0 0 18px}.terms li{margin:5px 0}
.ag{display:flex;gap:9px;align-items:flex-start;border:1.5px solid var(--navy);border-radius:10px;padding:12px;margin:12px 0;font-size:14px;font-weight:600;background:#fff}
.ag input{width:20px;height:20px;margin:1px 0 0;accent-color:var(--navy);flex:none}
.b{display:block;width:100%;text-align:center;padding:16px;margin:12px 0 6px;font-size:17px;font-weight:800;border-radius:12px;color:#fff;border:0;cursor:pointer;font-family:inherit;-webkit-tap-highlight-color:transparent}
.l{background:linear-gradient(180deg,#1a5c96,#0d3b66 55%,#0a2f52);box-shadow:inset 0 1px 0 rgba(255,255,255,.3),inset 0 -1px 0 rgba(0,0,0,.25),0 8px 18px -6px rgba(13,59,102,.55)}.l:active{transform:translateY(1px)}
.r{background:none;color:var(--warn);font-size:13.5px;font-weight:600;padding:10px;text-decoration:underline;margin:4px 0 0}.off{opacity:.35;pointer-events:none}
.copy{display:flex;align-items:center;gap:10px;border:1px dashed #9fb0c6;border-radius:8px;padding:10px 12px;background:#fff;font-weight:700}
.copy span{flex:1}.copy button{border:1px solid var(--navy);background:#fff;color:var(--navy);border-radius:6px;padding:6px 11px;font-size:13px;font-weight:700;font-family:inherit}
.vault{background:linear-gradient(180deg,#081c33,#0d2b4d);border-radius:12px;padding:16px 14px 12px;margin:10px 0;color:#fff;text-align:center;box-shadow:inset 0 2px 6px rgba(0,0,0,.5)}
.code{font-family:var(--mono);font-variant-numeric:tabular-nums;font-size:42px;font-weight:700;letter-spacing:7px;text-shadow:0 0 18px rgba(125,211,252,.55)}
.vault p{font-size:12.5px;color:rgba(255,255,255,.75);margin:6px 0 8px}.drain{height:4px;border-radius:2px;background:rgba(255,255,255,.15);overflow:hidden}.drain i{display:block;height:100%;background:linear-gradient(90deg,#7dd3fc,#c4b5fd);transition:width 1s linear}
.frame{background:#0b1320;border-radius:10px;overflow:hidden;margin:8px 0}
.frame img{width:100%;display:block}.frame .bar{display:flex;flex-wrap:wrap;gap:2px 14px;justify-content:space-between;padding:8px 11px;font-family:var(--mono);font-size:11.5px;color:#cbd5e1;font-variant-numeric:tabular-nums}
.frame .bar b{color:#fff;font-weight:600}
.hop{position:relative;margin:0 0 0 14px;padding:10px 0 10px 16px;border-left:2px dotted #9fb0c6;font-size:13px;color:var(--sub)}
.hop b{display:block;font-family:var(--mono);color:var(--blue);font-size:12.5px;margin-bottom:2px}.hop q{display:block;color:var(--ink);font-weight:700;font-size:14.5px;quotes:none}
.note{font-size:13px;color:#57370c;background:#fff7e6;border-left:4px solid #d97706;border-radius:0 8px 8px 0;padding:11px 13px;margin:14px 0}
.bad{color:#7f1d1d;background:#fef2f2;border-left-color:#b91c1c}
.scope{display:grid;grid-template-columns:1fr 1fr;border:1px solid var(--line);border-radius:8px;overflow:hidden;font-size:12.5px;background:#fff}
.scope div{padding:10px 11px}.scope div+div{border-left:1px solid var(--line);background:#f8fafc}.scope b{display:block;font-size:12px;margin-bottom:5px;color:var(--navy)}.scope div+div b{color:var(--warn)}
.scope ul{margin:0;padding-left:15px;color:var(--sub)}.scope li{margin:3px 0}
.done{font-size:19px;font-weight:800;margin:0 4px 12px;letter-spacing:-.4px}.cd{display:flex;align-items:center;gap:10px;margin:12px 0}.cd b{font-family:var(--mono);font-variant-numeric:tabular-nums;font-size:22px}.cd.low b{color:#c2410c}.cd .drain{flex:1;background:#e2e8f0}.cd .drain i{background:var(--navy)}
.stick{position:sticky;bottom:10px;z-index:5}.pair{display:block}
@media(min-width:900px){.wide{max-width:760px}.pair{display:grid;grid-template-columns:1fr 1fr;gap:0 14px;align-items:start}.pair .hop{grid-column:1/-1;order:3;margin-top:4px}}
.foot{font-size:11.5px;color:var(--cap);text-align:center;margin:16px 6px 0}
a{color:var(--navy)}#m{font-weight:700;margin:8px 0;min-height:20px;font-size:14px;color:var(--warn)}input[type=file]{display:none}
@media(min-width:700px){body{padding-top:44px;background:radial-gradient(1200px 500px at 50% -10%,#f1f5fa,var(--bg))}}
@media(prefers-reduced-motion:reduce){.hd:after,.foil,.stamp i,.live .dot{animation:none}}"""

HEAD = ("<!doctype html><html lang='ko'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width,initial-scale=1'><meta name='robots' content='noindex'>"
        "<meta name='theme-color' content='#061a30'><title>{title}</title><style>" + CSS + "</style></head><body><div class='w'>")
TAIL = "</div></body></html>"
E = html.escape

# 서버 시각 기준으로 흐르는 시계. 캡처한 그림에서는 멈춘다.
CLOCK_JS = """<script>(function(){var c=document.getElementById('clk');if(!c)return;var base=__NOW__,s=performance.now(),x=__EXP__,d=document.getElementById('cd');
function t(){var n=base+performance.now()-s;c.textContent=new Date(n+324e5).toISOString().replace('T',' ').slice(0,21)+' KST';
 if(x&&n>x){x=0;location.reload();}
 if(d){var l=Math.max(0,Math.ceil((+d.dataset.u-n)/1000));d.querySelector('b').textContent=String(Math.floor(l/60)).padStart(2,'0')+':'+String(l%60).padStart(2,'0');
  d.querySelector('i').style.width=Math.min(100,l/(+d.dataset.a)*100)+'%';d.classList.toggle('low',l<=30);}}
t();setInterval(t,100)})();</script>"""


def _page(title, body, status=200, exp=None, wide=False):
    """exp: 이 시각(초)이 지나면 열린 화면이 스스로 새로 그려진다(만료된 기록이 유효해 보이지 않게)."""
    body = body + CLOCK_JS.replace("__NOW__", str(int(store.time.time() * 1000))).replace("__EXP__", str(int(exp * 1000)) if exp else "0")
    head = HEAD.replace("{title}", E(title))
    if wide:
        head = head.replace("<div class='w'>", "<div class='w wide'>")
    return HTMLResponse(head + body + TAIL, status_code=status, headers=NOSTORE)


def _top(role):
    return f"<div class='top'><span class='brand'>지금찍음</span><span class='role'>{E(role)}</span></div>"


def _st_cls(st):
    return {"유효": "", "촬영 대기": "wait"}.get(st, "dead")


def _hd(title, st, number=None, meta="", label="기록번호", r=None):
    """기록증 머리: 광택 남색 띠, 상태 각인, 번호, 홀로그램 띠, 흐르는 시각, 절취선."""
    h = (f"<section class='pass {_st_cls(st)}'><div class='hd'><div class='hr'><span class='ht'>{E(title)}<span class='mi'>CAPTURE RECORD</span></span>"
         f"<span class='stamp'><i></i>{E(st)}</span></div>")
    if number:
        h += f"<p class='lb'>{E(label)}</p><div class='num'>{E(number)}</div>"
    if r:
        h += f"<div class='hp'>{E(r['product'])}<small>{E(r['platform'])}, 판매자 {E(r['seller'])}</small></div>"
    if meta:
        h += f"<div class='hm'>{meta}</div>"
    h += ("</div><div class='foil'></div>"
          "<div class='live'><span class='dot'></span>지금 <b id='clk'></b><em>캡처한 그림에서는 시계가 멈춥니다</em></div>"
          "<div class='notch'></div><div class='bd'>")
    return h


END = "</div></section>"


def _info(r):
    rows = [("상품", r["product"]), ("파는 곳", r["platform"]), ("판매자", r["seller"])]
    if r["listing_url"]:
        rows.append(("매물 주소", r["listing_url"]))
    if r["buyer_phrase"]:
        rows.append(("지정 문구", r["buyer_phrase"]))
    if r.get("payout"):
        rows.append(("입금 계좌", r["payout"]))
    return ("<h2>판매 정보</h2><div class='kv'>" + "".join(f"<div><b>{E(k)}</b><span>{E(v)}</span></div>" for k, v in rows)
            + "</div><p class='small'>판매자가 입력한 정보입니다. 촬영 전에 고정됐고 바꿀 수 없습니다.</p>")


def _sha(r, idx):
    """기록 서버가 저장한 축소본의 SHA-256 앞 8자리와 뒤 4자리"""
    try:
        d = r["shots"][idx].get("sha") or ""
    except (IndexError, KeyError, TypeError):
        d = ""
    return d[:8] + "…" + d[-4:] if d else "-"


CAPTURE_JS = """<script>
const m=document.getElementById('m'),ag=document.getElementById('agree'),bl=document.getElementById('bl');
if(ag)ag.onchange=()=>bl.classList.toggle('off',!ag.checked);
document.getElementById('cam').onchange=async e=>{const f=e.target.files[0];if(!f)return;m.textContent='보내는 중...';
 try{const r=await fetch(location.pathname+'/shot',{method:'POST',headers:{'X-Consent':'1','X-File-Time':String(f.lastModified||0),'Content-Type':'application/octet-stream'},body:f});
 const j=await r.json();if(j.ok)location.reload();else{m.textContent=j.error;e.target.value='';}}
 catch(x){m.textContent='보내지 못했습니다. 다시 눌러 주세요.';e.target.value='';}};
</script>"""

ADMIN_JS = """<script>
const m=document.getElementById('m'),box=document.getElementById('codebox');let t=null;
document.getElementById('mk').onclick=async()=>{m.textContent='';const r=await fetch(location.pathname+'/code',{method:'POST'});const j=await r.json();
 if(!j.ok){m.textContent=j.error;return;}let left=j.seconds;const all=j.seconds;clearInterval(t);
 const show=()=>{if(left<=0){box.innerHTML="<p class='sub'>코드 시간이 끝났습니다. 필요하면 다시 만드세요.</p>";clearInterval(t);return;}
  box.innerHTML="<div class='vault'><div class='code'>"+j.code.slice(0,3)+" "+j.code.slice(3)+"</div><p>"+Math.floor(left/60)+"분 "+String(left%60).padStart(2,'0')+"초 남음. 한 번만 쓸 수 있습니다</p><div class='drain'><i style='width:"+(left/all*100)+"%'></i></div></div>";left--;};
 show();t=setInterval(show,1000);};
const cp=document.getElementById('cp');if(cp)cp.onclick=async()=>{try{await navigator.clipboard.writeText(cp.dataset.t);cp.textContent='복사됨';}catch(x){cp.textContent='길게 눌러 복사';}};
const rv=document.getElementById('rv');rv.onclick=async()=>{if(!rv.dataset.c){rv.dataset.c=1;rv.textContent='한 번 더 누르면 취소됩니다(되돌릴 수 없음)';return;}
 await fetch(location.pathname+'/revoke',{method:'POST'});location.reload();};
</script>"""

# 공개 기록 페이지는 20초마다 상태를 다시 묻고, 바뀌면 새로 그린다(취소·만료가 열린 화면에도 반영되게).
STATE_JS = """<script>setInterval(async()=>{try{const j=await(await fetch(location.pathname+'/state',{cache:'no-store'})).json();
 if(j.st!==__ST__)location.reload();}catch(x){}},20000);</script>"""


def _admin_html(r, admin, pc=False):
    st = _st(r)
    n = r["number"]
    top = _top("판매자 화면. 이 주소는 혼자만 보관하세요")
    if st == "촬영 대기":
        first = not r["shots"]
        body = top + _hd("촬영 접수", "촬영 대기", "1 / 2" if first else "2 / 2", label="진행",
                         meta="사진 두 장을 보내면 기록번호가 나옵니다" if first else f"첫 사진 접수 {E(store._iso(r['shots'][0]['received']))}")
        if pc:
            body += ("<div class='note bad'><b>휴대폰에서 열어 주세요</b><br>PC에서는 카메라 대신 파일 선택 창이 열리기 때문에 촬영을 받지 않습니다. "
                     "이 주소를 휴대폰으로 보내서 열어 주세요.</div>")
        if first:
            body += ("<div class='ask'><small>기본 촬영</small>팔 물건이 잘 보이게 한 장 찍어 주세요</div>" + _info(r) +
                     "<h2>안내와 동의</h2><ul class='terms'>"
                     "<li>휴대폰 카메라로 지금 찍은 사진만 받습니다. 앨범에서 고른 오래된 사진과 화면 캡처는 거릅니다</li>"
                     "<li>첫 장을 보내면 서버가 추가 촬영 한 장을 요청합니다. 무엇을 요청할지는 그때 정해집니다</li>"
                     "<li>사진 두 장(위치 정보 없는 축소본)과 서버가 받은 시각이 기록번호를 아는 사람에게 공개됩니다</li>"
                     "<li>얼굴, 주소, 송장, 계좌, 일련번호가 찍히지 않게 해 주세요</li>"
                     f"<li>기록과 사진은 만료나 취소 {store.KEEP_DAYS}일 뒤 지웁니다. 같은 사진의 재사용을 찾는 32자리 값은 {store.FP_KEEP_DAYS}일 보관합니다</li></ul>"
                     "<label class='ag'><input type='checkbox' id='agree'> <span>위 내용을 읽었고, 사진을 보내는 데 동의합니다.</span></label>")
            cls = "b l off"
        else:
            body += (f"<div class='ask'><small>서버가 방금 정한 추가 촬영</small>{E(r['extra_prompt'])}</div>"
                     f"<div class='cd' id='cd' data-u='{int(r['extra_until'] * 1000)}' data-a='{store.EXTRA_MIN * 60}'><b>--:--</b><div class='drain'><i></i></div></div>"
                     f"<p class='sub'>{store.EXTRA_MIN}분 안에 찍어 주세요. 시간이 지나면 새 촬영 링크로 처음부터 다시 해야 합니다.</p>")
            cls = "b l"
        body += (f"<label class='{cls} stick' id='bl' for='cam'>{'첫 번째 사진 촬영' if first else '추가 사진 촬영'}</label>"
                 "<input id='cam' type='file' accept='image/*' capture='environment'><div id='m'></div>" + END + CAPTURE_JS)
        return body
    if st == "촬영 시간 지남":
        return (top + _hd("촬영 접수", st) + "<p>촬영을 마치지 못했습니다. 에이전트에서 새 촬영 링크를 받아 주세요.</p>" + _info(r) + END)
    meta = ""
    if st == "유효":
        meta = ("유효기간 없음(심사용 예시 기록)" if r.get("pinned")
                else f"{E(store._iso(r['expires']))} 까지 유효 ({E(store._left(r['expires']))})")
    elif r.get("revoked"):
        meta = f"{E(store._iso(r['revoked']))} 에 취소"
    body = top + ("<p class='done'>촬영 기록이 발급되었습니다</p>" if st == "유효" else "") + _hd("촬영 기록", st, n, meta, r=r)
    if st == "유효":
        body += ("<h2>1. 구매자에게 번호 알리기</h2><p class='sub'>매물 글이나 채팅에 이렇게 적으세요.</p>"
                 f"<div class='copy'><span>지금찍음 기록번호 {n}</span><button id='cp' data-t='지금찍음 기록번호 {n}'>복사</button></div>"
                 "<p class='small'>구매자는 지금찍음 에이전트에 번호를 넣어 조회합니다.</p>"
                 "<h2>2. 일회용 확인 코드</h2>"
                 "<p class='sub'>구매자가 확인 코드를 달라고 하면 눌러서 불러 주세요. 번호를 베낀 사람은 이 코드를 만들 수 없습니다.</p>"
                 "<div id='codebox'></div><button class='b l' id='mk'>확인 코드 만들기 (3분)</button>"
                 "<p class='small'>모르는 사람이 코드만 달라고 하면 주지 마세요. 구매자인 척 받은 코드를 다른 곳에 쓰는 수법이 있습니다.</p>")
    body += ("<h2>조회 현황</h2><div class='kv'>"
             f"<div><b>조회</b><span>{r['verify_count']}번{', 최근 ' + E(store._ago(r['last_verified'])) if r['last_verified'] else ''}</span></div>"
             f"<div><b>코드 확인</b><span>{r['code_ok_count']}번 성공</span></div></div>")
    body += _info(r)
    body += f"<p style='margin-top:16px'><a href='/j/r/{n}'>구매자가 보는 기록 페이지 열기</a></p>"
    if st == "유효" and r.get("pinned"):
        body += "<p class='small'>심사용 예시 기록입니다. 확인 코드는 만들 수 있고 취소는 막아 두었습니다.</p><span id='rv' hidden></span>"
    elif st == "유효":
        body += "<button class='b r' id='rv'>이 기록 취소하기</button><p class='small' style='text-align:center'>물건이 팔렸거나 번호가 도용됐을 때 누르세요.</p>"
    body += "<div id='m'></div>" + END
    if st == "유효":
        body += ADMIN_JS
    return body


@mcp.custom_route("/j/a/{admin}", methods=["GET"])
async def admin_page(request: Request):
    try:
        r = (await backend("state", admin=request.path_params["admin"]))["r"]
    except LookupError:
        return _page("지금찍음", _top("판매자 화면") + _hd("촬영 접수", "없는 주소") + "<p>없거나 만료된 주소입니다.</p>" + END, 404)
    pc = _st(r) == "촬영 대기" and not MOBILE.search(request.headers.get("user-agent", ""))
    body = _admin_html(r, request.path_params["admin"], pc)
    st = _st(r)
    exp = (r.get("extra_until") or r.get("session_until")) if st == "촬영 대기" else (r.get("expires") if st == "유효" and not r.get("pinned") else None)
    return _page("지금찍음 판매자 화면", body, exp=exp)


@mcp.custom_route("/j/a/{admin}/shot", methods=["POST"])
async def admin_shot(request: Request):
    try:
        r0 = (await backend("state", admin=request.path_params["admin"]))["r"]
    except LookupError:
        return JSONResponse({"ok": False, "error": "없거나 만료된 주소입니다."}, status_code=404)
    if not MOBILE.search(request.headers.get("user-agent", "")):
        return JSONResponse({"ok": False, "error": "촬영은 휴대폰에서만 할 수 있습니다. 이 주소를 휴대폰에서 열어 주세요."}, status_code=400)
    if not r0["shots"] and request.headers.get("x-consent") != "1":
        return JSONResponse({"ok": False, "error": "안내에 동의해야 보낼 수 있습니다."}, status_code=400)
    try:
        data = await request.body()
        try:
            file_ms = int(request.headers.get("x-file-time") or 0)
        except ValueError:
            file_ms = 0
        await send_photo(request.path_params["admin"], data, file_ms)   # 살피기·축소·지문·접수 시각은 기록 서버에서
    except LookupError:
        return JSONResponse({"ok": False, "error": "없거나 만료된 주소입니다."}, status_code=404)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    except Exception:
        return JSONResponse({"ok": False, "error": "사진을 읽지 못했습니다. 다시 찍어 주세요."}, status_code=400)
    return JSONResponse({"ok": True})


@mcp.custom_route("/j/a/{admin}/code", methods=["POST"])
async def admin_code(request: Request):
    try:
        code = (await backend("code", admin=request.path_params["admin"]))["code"]
    except LookupError:
        return JSONResponse({"ok": False, "error": "없거나 만료된 주소입니다."}, status_code=404)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({"ok": True, "code": code, "seconds": store.CODE_SEC}, headers=NOSTORE)


@mcp.custom_route("/j/a/{admin}/revoke", methods=["POST"])
async def admin_revoke(request: Request):
    try:
        await backend("revoke", admin=request.path_params["admin"])
    except LookupError:
        return JSONResponse({"ok": False, "error": "없거나 만료된 주소입니다."}, status_code=404)
    except ValueError as e:
        return JSONResponse({"ok": False, "error": str(e)}, status_code=400)
    return JSONResponse({"ok": True})


@mcp.custom_route("/j/r/{number}", methods=["GET"])
async def record_page(request: Request):
    try:
        r = (await backend("public", number=request.path_params["number"]))["r"]
    except (ValueError, LookupError):
        return _page("지금찍음", _top("촬영 기록 조회") + _hd("촬영 기록", "등록된 기록 없음")
                     + "<p>이 번호로 등록된 촬영 기록이 없습니다. 번호를 다시 확인해 주세요.</p>" + END, 404)
    st = _st(r)
    n = r["number"]
    if r.get("pinned"):
        meta = "심사용 예시 기록(만료 없음)"
    elif r.get("revoked"):
        meta = f"판매자가 {E(store._iso(r['revoked']))} 에 취소했습니다"
    elif r.get("expires"):
        meta = f"{E(store._iso(r['expires']))} 까지 유효 ({E(store._left(r['expires']))})"
    else:
        meta = ""
    if r.get("keep"):
        meta += " (심사용 예시 기록)"
    body = _top("중고거래 촬영 기록") + _hd("촬영 기록", st, n, meta, r=r)
    body += ("<div class='note' style='margin-top:0'><b>이 페이지만 믿지 마세요.</b> 주소와 화면은 흉내 낼 수 있습니다. "
             f"지금찍음 에이전트에 기록번호 <b>{n}</b>를 직접 넣어 조회하고, 송금 전에는 판매자에게 일회용 확인 코드를 받아 함께 넣으세요.</div>")
    body += _info(r)
    if r.get("issued") and len(r["shots"]) >= 2:
        s0, s1 = r["shots"][0], r["shots"][1]
        body += ("<h2>촬영 사진</h2><div class='pair'>"
                 f"<div class='frame'><img src='/j/r/{n}/img/0' alt='기본 촬영 사진'><div class='bar'><span><b>1/2 기본 촬영</b></span>"
                 f"<span>접수 {E(store._iso(s0['received']))} KST</span><span>SHA-256 {_sha(r, 0)}</span></div></div>"
                 f"<div class='hop'><b>{int(s1['received'] - s0['received'])}초 뒤 두 번째 사진 접수</b>"
                 f"서버가 첫 사진을 받은 뒤 무작위로 고른 요청<q>{E(r['extra_prompt'])}</q></div>"
                 f"<div class='frame'><img src='/j/r/{n}/img/1' alt='추가 촬영 사진'><div class='bar'><span><b>2/2 추가 촬영</b></span>"
                 f"<span>접수 {E(store._iso(s1['received']))} KST</span><span>SHA-256 {_sha(r, 1)}</span></div></div></div>"
                 "<p class='small'>요청대로 찍혔는지는 서버가 판정하지 않습니다. 사진을 직접 보고 판단하세요. SHA-256은 기록 서버에 저장된 축소본 파일의 값입니다.</p>")
        if r["similar"]:
            body += (f"<div class='note bad'><b>비슷한 사진 있음</b><br>이 서비스에 먼저 등록된 다른 기록 "
                     f"{len(r['similar'])}건의 사진과 비슷합니다: {E(', '.join(h['기록번호'] for h in r['similar']))}</div>")
        else:
            body += "<p class='small'>이 서비스에 먼저 등록된 사진 중 비슷한 것은 없었습니다. 이 서비스 밖의 사진은 비교하지 못합니다.</p>"
    body += ("<h2>이 기록의 범위</h2><div class='scope'>"
             "<div><b>기록이 보여 주는 것</b><ul><li>휴대폰 촬영 링크로 사진 두 장이 접수된 사실</li><li>서버가 받은 시각</li>"
             "<li>판매 정보가 촬영 전에 고정된 사실</li></ul></div>"
             "<div><b>보증하지 않는 것</b><ul><li>판매자 신원, 물건의 소유권</li><li>배송과 거래의 안전</li>"
             "<li>화면에 띄운 사진을 다시 찍었는지</li></ul></div></div>"
             f"<p class='small'>{E(store.NOTICE)}</p>")
    body += END + f"<p class='foot'>지금찍음 기록 {n}</p>" + STATE_JS.replace("__ST__", json.dumps(st, ensure_ascii=False))
    exp = r.get("expires") if st == "유효" and not r.get("pinned") else None
    return _page(f"지금찍음 {n}", body, exp=exp, wide=True)


@mcp.custom_route("/j/r/{number}/state", methods=["GET"])
async def record_state(request: Request):
    try:
        r = (await backend("public", number=request.path_params["number"]))["r"]
    except (ValueError, LookupError):
        return JSONResponse({"st": "등록된 기록 없음"}, status_code=404, headers=NOSTORE)
    return JSONResponse({"st": _st(r)}, headers=NOSTORE)

@mcp.custom_route("/j/r/{number}/img/{idx}", methods=["GET"])
async def record_img(request: Request):
    import base64
    try:
        out = await backend("img", number=request.path_params["number"], idx=int(request.path_params["idx"]))
    except (ValueError, LookupError):
        return HTMLResponse("", status_code=404)
    return Response(base64.b64decode(out["b64"]), media_type="image/jpeg", headers=NOSTORE)


@mcp.custom_route("/j/health", methods=["GET"])
async def health(request: Request):
    return JSONResponse({"ok": True})


SEED_DIR = os.environ.get("SEED_DIR", "")


async def _keeper():
    """심사용 예시 3건만 사본을 두고, 기록 서버가 새로 떠서 비면 사진까지 되살린다. 거래 기록은 여기 두지 않는다"""
    import asyncio
    import base64
    while True:
        try:
            for fn in sorted(os.listdir(SEED_DIR)) if SEED_DIR and os.path.isdir(SEED_DIR) else []:
                if not fn.endswith(".json"):
                    continue
                with open(os.path.join(SEED_DIR, fn), encoding="utf-8") as f:
                    rec = json.load(f)
                if not (rec.get("pinned") or rec.get("keep")):
                    continue
                photos = []
                for i in range(2):
                    p = os.path.join(SEED_DIR, f"{fn[:-5]}_{i}.jpg")
                    photos.append(base64.b64encode(open(p, "rb").read()).decode() if os.path.exists(p) else "")
                await _front_remote([("restore", {"record_json": json.dumps(rec, ensure_ascii=False),
                                                  "data_b64": json.dumps(photos)})])
        except Exception as e:  # 다음 차례에 다시 한다
            print("keeper:", type(e).__name__, str(e)[:120], flush=True)
        await asyncio.sleep(120)


if MODE == "front":   # 촬영 화면은 도구를 내놓지 않는다(기록은 기록 서버에서만 만든다)
    mcp._tool_manager._tools.clear()


if MODE == "front":
    import contextlib

    _app = mcp.streamable_http_app()
    _inner = _app.router.lifespan_context

    @contextlib.asynccontextmanager
    async def _life(app):
        import asyncio
        async with _inner(app):
            task = asyncio.create_task(_keeper())
            try:
                yield
            finally:
                task.cancel()

    _app.router.lifespan_context = _life


if __name__ == "__main__":
    if MODE == "front":
        import uvicorn
        uvicorn.run(_app, host=mcp.settings.host, port=mcp.settings.port, log_level="info")
        raise SystemExit
    mcp.run(transport=os.environ.get("MCP_TRANSPORT", "streamable-http"))
