"""기록 서버(ledger)와 촬영 화면(front)을 따로 띄워 처음부터 끝까지 시험한다.
실행: ../jigeum/venv/bin/python test_split.py
"""
import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time

import httpx
import numpy as np
from PIL import Image

PY = sys.executable
HERE = os.path.dirname(os.path.abspath(__file__))
OK, FAIL = 0, []


def check(name, cond, extra=""):
    global OK
    if cond:
        OK += 1
        print("  통과 ", name)
    else:
        FAIL.append(name)
        print("  실패 ", name, extra)


def photo(seed, w=1600, h=1200, fmt="JPEG", big=False):
    rng = np.random.default_rng(seed)
    if big:   # 2MB 조각을 여러 개로 나누게 큰 사진(잡음이 많아 압축이 덜 됨)
        arr = rng.integers(0, 255, (h, w, 3), dtype=np.uint8)
        im = Image.fromarray(arr)
    else:
        base = rng.integers(0, 255, (12, 16, 3), dtype=np.uint8)
        im = Image.fromarray(base).resize((w, h), Image.BICUBIC)
    b = io.BytesIO()
    im.save(b, fmt, quality=95) if fmt == "JPEG" else im.save(b, fmt)
    return b.getvalue()


async def tool(name, args):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client("http://127.0.0.1:8100/mcp", headers={"x-api-key": "k"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            res = await s.call_tool(name, args)
            return json.loads(res.content[0].text)


async def tool_raw(name, args):
    from mcp import ClientSession
    from mcp.client.streamable_http import streamablehttp_client
    async with streamablehttp_client("http://127.0.0.1:8100/mcp", headers={"x-api-key": "k"}) as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            return await s.call_tool(name, args)


def wait(url):
    for _ in range(60):
        try:
            if httpx.get(url, timeout=1).status_code == 200:
                return True
        except Exception:
            time.sleep(0.25)
    return False


def main():
    led_dir, front_dir, seed_dir = tempfile.mkdtemp(), tempfile.mkdtemp(), tempfile.mkdtemp()
    key = os.path.join(tempfile.mkdtemp(), "key")
    open(key, "w").write("k")
    env = dict(os.environ)
    led = subprocess.Popen([PY, "jigeum_server.py"], cwd=HERE, env={**env, "JIGEUM_MODE": "ledger", "STATE_DIR": led_dir,
                           "JIGEUM_PORT": "8100", "PUBLIC_URL": "http://127.0.0.1:8101"},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    # 심사용 예시 사본: 기록 서버가 비면 front가 사진까지 되살린다
    ex = photo(901), photo(902)
    sm = []
    for b in ex:
        im = Image.open(io.BytesIO(b)); im.thumbnail((1200, 1200)); o = io.BytesIO(); im.save(o, "JPEG", quality=88); sm.append(o.getvalue())
    now = time.time()
    rec = {"number": "EXAM-PL22", "admin_hash": hashlib.sha256(b"seedadmin").hexdigest(), "product": "예시 마우스",
           "platform": "당근", "seller": "예시판매자", "listing_url": None, "buyer_phrase": None, "payout": "국민 끝 1234",
           "kind": "매물 공개용", "created": now - 3600, "session_until": now - 1800, "shots":
           [{"received": now - 3500, "file_age_min": 0.1, "fp": None, "bytes": 1000},
            {"received": now - 3490, "file_age_min": 0.1, "fp": None, "bytes": 1000}],
           "extra_prompt": "물건을 한 손에 들고 손바닥이 보이게 찍어 주세요", "extra_at": now - 3500, "extra_until": now - 3380,
           "issued": now - 3490, "expires": now + 86400, "revoked": None, "similar": [], "codes": [], "bad_codes": [],
           "verify_count": 0, "last_verified": None, "code_ok_count": 0, "pinned": True}
    json.dump(rec, open(os.path.join(seed_dir, "EXAMPL22.json"), "w"), ensure_ascii=False)
    for i, b in enumerate(sm):
        open(os.path.join(seed_dir, f"EXAMPL22_{i}.jpg"), "wb").write(b)

    front = subprocess.Popen([PY, "jigeum_server.py"], cwd=HERE, env={**env, "JIGEUM_MODE": "front", "STATE_DIR": front_dir,
                             "JIGEUM_PORT": "8101", "MCP_PATH": "/jmcp", "LEDGER_URL": "http://127.0.0.1:8100/mcp",
                             "LEDGER_KEY_FILE": key, "SEED_DIR": seed_dir},
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        check("기록 서버 뜸", wait("http://127.0.0.1:8100/j/health"))
        check("촬영 화면 뜸", wait("http://127.0.0.1:8101/j/health"))
        F = "http://127.0.0.1:8101"
        MOB = {"user-agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) Mobile/15E148"}

        async def front_tools():
            from mcp import ClientSession
            from mcp.client.streamable_http import streamablehttp_client
            async with streamablehttp_client(F + "/jmcp") as (r, w, _):
                async with ClientSession(r, w) as s:
                    await s.initialize()
                    return [t.name for t in (await s.list_tools()).tools]
        ft = asyncio.run(front_tools())
        check("촬영 화면은 도구를 내놓지 않음", ft == [], ft)

        print("1. 발급과 촬영 (사진 원본은 기록 서버로)")
        c = asyncio.run(tool("create_capture", {"product": "로지텍 G402", "platform": "당근", "seller_name": "시험판매자",
                                                "payout_account_hint": "국민 1234"}))
        link = c["판매자_촬영링크"]
        check("촬영 링크가 촬영 화면 주소", link.startswith(F + "/j/a/"), link)
        admin = link.rsplit("/", 1)[-1]
        num = c["기록번호"]
        t_ms = str(int(time.time() * 1000))
        big = photo(1, 2400, 1800, big=True)
        check("큰 사진은 2MB 넘음(조각 시험)", len(big) > 4_000_000, len(big))
        h = {**MOB, "x-consent": "1", "x-file-time": t_ms, "content-type": "application/octet-stream"}
        r1 = httpx.post(f"{F}/j/a/{admin}/shot", content=big, headers=h, timeout=30)
        check("첫 사진(큰 파일, 조각 전송) 접수", r1.status_code == 200 and r1.json().get("ok"), r1.text[:200])
        r_same = httpx.post(f"{F}/j/a/{admin}/shot", content=big, headers=h, timeout=30)
        check("같은 사진은 기록 서버가 거절", r_same.status_code == 400 and "같은 사진" in r_same.text, r_same.text[:200])
        png = photo(3, fmt="PNG")
        r_png = httpx.post(f"{F}/j/a/{admin}/shot", content=png, headers=h, timeout=30)
        check("PNG는 기록 서버가 거절", r_png.status_code == 400 and "카메라" in r_png.text, r_png.text[:200])
        old = {**h, "x-file-time": str(int((time.time() - 3600) * 1000))}
        r_old = httpx.post(f"{F}/j/a/{admin}/shot", content=photo(4), headers=old, timeout=30)
        check("오래된 파일 시각은 기록 서버가 거절", r_old.status_code == 400, r_old.text[:200])
        r2 = httpx.post(f"{F}/j/a/{admin}/shot", content=photo(2), headers=h, timeout=30)
        check("두 번째 사진 접수", r2.status_code == 200 and r2.json().get("ok"), r2.text[:200])

        print("2. 촬영 화면에는 아무것도 남지 않음")
        left = [os.path.join(dp, f) for dp, _, fs in os.walk(front_dir) for f in fs]
        check("촬영 화면 저장 폴더 비어 있음", not left, left[:5])
        shots = [os.path.join(dp, f) for dp, _, fs in os.walk(os.path.join(led_dir, "jigeum", "shots")) for f in fs
                 if f.startswith(num.replace("-", ""))]
        check("축소본 두 장은 기록 서버에", len(shots) == 2, shots)
        ups = [f for dp, _, fs in os.walk(os.path.join(led_dir, "jigeum", "uploads")) for f in fs]
        check("기록 서버의 원본 조각은 지워짐", not ups, ups)

        print("3. 조회와 공개 페이지")
        v = asyncio.run(tool("verify_record", {"record_number": num, "platform": "당근", "seller_name": "시험판매자"}))
        check("조회: 유효", v.get("기록상태") == "유효", v.get("기록상태"))
        pg = httpx.get(f"{F}/j/r/{num}", timeout=10)
        check("공개 페이지 200", pg.status_code == 200)
        ledger_file = sorted(shots)[0]
        sha0 = hashlib.sha256(open(ledger_file, "rb").read()).hexdigest()
        check("공개 페이지의 SHA-256 = 기록 서버 축소본 값", (sha0[:8] + "…" + sha0[-4:]) in pg.text)
        im0 = httpx.get(f"{F}/j/r/{num}/img/0", timeout=10)
        check("사진은 기록 서버에서 꺼내 보여 줌", im0.status_code == 200 and hashlib.sha256(im0.content).hexdigest() == sha0)
        check("축소본 긴 변 1200px", max(Image.open(io.BytesIO(im0.content)).size) == 1200)
        check("없는 사진 404", httpx.get(f"{F}/j/r/{num}/img/5", timeout=10).status_code == 404)
        vp = asyncio.run(tool_raw("view_photos", {"record_number": num}))
        kinds = [c.type for c in vp.content]
        check("view_photos: 글 1개 + 사진 1장(두 장을 나란히)", kinds == ["text", "image"], kinds)
        if kinds == ["text", "image"]:
            head = json.loads(vp.content[0].text)
            check("view_photos: 추가 촬영 요청 내용 포함", head.get("서버가_요청한_추가촬영") not in (None, "없음"), head)
            pim = Image.open(io.BytesIO(base64.b64decode(vp.content[1].data)))
            check("view_photos: JPEG, 가로 520px 이하, 40KB 이하", pim.format == "JPEG" and pim.size[0] <= 520 and len(base64.b64decode(vp.content[1].data)) < 40000, (pim.size, len(base64.b64decode(vp.content[1].data))))
        vx = asyncio.run(tool_raw("view_photos", {"record_number": "ZZZZ-ZZZZ"}))
        check("view_photos: 없는 기록은 안내 글만", [c.type for c in vx.content] == ["text"])

        print("4. 코드와 취소")
        code = httpx.post(f"{F}/j/a/{admin}/code", timeout=10).json()["code"]
        v2 = asyncio.run(tool("verify_record", {"record_number": num, "code": code}))
        check("코드 일치", "일치" in json.dumps(v2, ensure_ascii=False))
        rv = asyncio.run(tool("revoke_record", {"admin_key": num}))
        check("기록번호로는 취소 안 됨", rv.get("결과") == "취소하지 못함", rv)
        rv2 = asyncio.run(tool("revoke_record", {"admin_key": link}))
        check("촬영 링크로 취소", rv2.get("결과") == "취소했습니다", rv2)

        print("5. 예시 기록은 사진까지 되살아남")
        ok = False
        for _ in range(40):
            pe = httpx.get(f"{F}/j/r/EXAM-PL22", timeout=10)
            if pe.status_code == 200:
                ok = True
                break
            time.sleep(0.5)
        check("예시 기록 되살아남", ok)
        ie = httpx.get(f"{F}/j/r/EXAM-PL22/img/1", timeout=10)
        check("예시 사진도 되살아남", ie.status_code == 200 and ie.content == sm[1])
        left = [os.path.join(dp, f) for dp, _, fs in os.walk(front_dir) for f in fs]
        check("그 뒤에도 촬영 화면 저장 폴더 비어 있음", not left, left[:5])
    finally:
        for p in (led, front):
            p.terminate()
        for d in (led_dir, front_dir, seed_dir):
            shutil.rmtree(d, ignore_errors=True)
    print(f"\n통과 {OK}, 실패 {len(FAIL)}")
    sys.exit(1 if FAIL else 0)


if __name__ == "__main__":
    main()
