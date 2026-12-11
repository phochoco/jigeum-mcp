#!/bin/bash
# 촬영 화면(mcp.filmdrim.com)을 "저장하지 않는 중계"로 바꾼다.
# 사용: sudo bash update_front2.sh <기록 서버 MCP 주소>
set -u
LEDGER="${1:?기록 서버 주소가 필요합니다}"
D=/opt/bemyagent-mcp
OLD=/var/lib/bemyagent/jigeum
SEED=/var/lib/bemyagent/jigeum-seed
EMPTY=/var/lib/bemyagent/front-empty
TS=$(date +%Y%m%d%H%M%S)
KEY=/etc/bemyagent/platform_key

[ -s "$KEY" ] || { echo "ERR: $KEY 없음"; exit 1; }
cd "$(dirname "$0")"

# 1) 심사용 예시 기록 3건(pinned/keep)과 그 축소본만 사본 폴더로
mkdir -p "$SEED"
python3 - "$OLD" "$SEED" <<'PY'
import json, os, shutil, sys
old, seed = sys.argv[1], sys.argv[2]
rd = os.path.join(old, "records")
n = 0
for fn in sorted(os.listdir(rd)) if os.path.isdir(rd) else []:
    if not fn.endswith(".json"):
        continue
    r = json.load(open(os.path.join(rd, fn), encoding="utf-8"))
    if not (r.get("pinned") or r.get("keep")):
        continue
    shutil.copy2(os.path.join(rd, fn), os.path.join(seed, fn))
    for i in range(2):
        sp = os.path.join(old, "shots", f"{fn[:-5]}_{i}.jpg")
        if os.path.exists(sp):
            shutil.copy2(sp, os.path.join(seed, f"{fn[:-5]}_{i}.jpg"))
    n += 1
print("seed records:", n)
PY
ls "$SEED"
[ "$(ls "$SEED"/*.json 2>/dev/null | wc -l)" -ge 3 ] || { echo "ERR: 예시 기록이 3건보다 적음. 멈춤"; exit 1; }
chown -R root:nogroup "$SEED"; chmod 750 "$SEED"; chmod 640 "$SEED"/*

# 2) 예전 저장 폴더(거래 기록, 사진, 지문)는 관리자만 열 수 있는 압축본으로 남기고 지운다
if [ -d "$OLD" ]; then
  tar czf "/root/jigeum_front_old_$TS.tgz" -C /var/lib/bemyagent jigeum && chmod 600 "/root/jigeum_front_old_$TS.tgz"
  rm -rf "$OLD"
fi
mkdir -p "$EMPTY"; chown nobody:nogroup "$EMPTY"

# 3) 새 코드
for f in jigeum_server.py jigeum_store.py; do cp "$D/$f" "$D/$f.bak.$TS"; cp "$f" "$D/$f"; done
mkdir -p /etc/systemd/system/bemyagent-jigeum.service.d
cat > /etc/systemd/system/bemyagent-jigeum.service.d/front.conf <<EOF
[Service]
Environment=JIGEUM_MODE=front
Environment=LEDGER_URL=$LEDGER
Environment=LEDGER_KEY_FILE=$KEY
Environment=MCP_PATH=/jmcp
Environment=SEED_DIR=$SEED
Environment=STATE_DIR=$EMPTY
EOF
systemctl daemon-reload
systemctl restart bemyagent-jigeum
sleep 4
curl -fsS -m 3 http://127.0.0.1:8001/j/health >/dev/null && echo "OK 1/5 촬영 화면 뜸" || { echo "ERR: 안 뜸"; journalctl -u bemyagent-jigeum -n 20 --no-pager; exit 1; }

# 4) 예시 기록이 기록 서버로 사진까지 되살아났는지 (keeper가 바로 한 번 돈다)
ok=""
for i in $(seq 1 20); do
  c=$(curl -s -o /dev/null -w "%{http_code}" https://mcp.filmdrim.com/j/r/S5AZ-8T2D)
  [ "$c" = "200" ] && { ok=1; break; }; sleep 2
done
[ -n "$ok" ] && echo "OK 2/5 예시 기록 페이지(기록 서버에서 읽음)" || echo "ERR 2/5 예시 기록 페이지 $c"
for n in S5AZ-8T2D YHFE-89UZ LHA5-J9PU; do
  for i in 0 1; do echo -n "$n/$i:$(curl -s -o /dev/null -w "%{http_code}" https://mcp.filmdrim.com/j/r/$n/img/$i) "; done
done; echo " <- 3/5 예시 사진(모두 200이어야 함)"

# 5) 촬영 화면 저장 폴더가 비어 있는지
cnt=$(find "$EMPTY" -type f | wc -l)
[ "$cnt" = "0" ] && echo "OK 4/5 촬영 화면 저장 파일 0개" || { echo "ERR 4/5 저장 파일 $cnt개"; find "$EMPTY" -type f | head; }
$D/venv/bin/python - <<'PY'
import asyncio
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client
async def m():
    async with streamablehttp_client("http://127.0.0.1:8001/jmcp") as (r, w, _):
        async with ClientSession(r, w) as s:
            await s.initialize()
            t = [x.name for x in (await s.list_tools()).tools]
            print("OK 5/5 촬영 화면 도구 0개" if not t else f"ERR 5/5 도구 {t}")
asyncio.run(m())
PY
journalctl -u bemyagent-jigeum --since "2 min ago" --no-pager | grep -i "keeper" | tail -3
echo "되돌리기: sudo cp $D/jigeum_server.py.bak.$TS $D/jigeum_server.py; sudo cp $D/jigeum_store.py.bak.$TS $D/jigeum_store.py; sudo tar xzf /root/jigeum_front_old_$TS.tgz -C /var/lib/bemyagent; (front.conf 이전 값으로) sudo systemctl daemon-reload; sudo systemctl restart bemyagent-jigeum"
