#!/bin/sh
# One hourly notice for the dispatcher: question round, deferred items, counters, memory, page. Arg: minutes (default 50).
sleep $(( ${1:-50} * 60 ))
cd "$(dirname "$0")/.." || exit 1
python3 ctl.py tick-open 2>&1
echo "HOURLY TICK $(date +%H:%M)"
echo "== круг вопросов =="; python3 ctl.py round-draw 2>&1
echo "== отложенное: наступило =="; python3 ctl.py seen 2>&1; python3 ctl.py deferred --due 2>&1 | cut -c1-300
F="$(python3 ctl.py setting state_dir)/.deferred-full"   # full list once a day: 23 h, so a drifting tick never skips a day
if [ -z "$(find "$F" -mmin -1380 2>/dev/null)" ]; then
  echo "== отложенное целиком (раз в сутки) =="; python3 ctl.py deferred 2>&1 | cut -c1-230; touch "$F"
fi
python3 ctl.py protocol 2>&1
echo "== доска =="; python3 ctl.py board 2>&1
echo "== лимит =="; python3 ctl.py usage-sample --note "часовой замер" 2>&1 | tail -1
echo "== память =="; free -m | sed -n 2p
echo "== страница ==";
if D=$(python3 ctl.py dispatcher-scratch 2>&1) && E=$(python3 ctl.py checked 2>&1 && python3 export_artifact.py --out "$D" 2>&1); then
  echo "$E" | tail -3
  U=$(python3 ctl.py setting publish_url)
  if [ -n "$U" ]; then
    echo "ИЗДАТЬ: Artifact publish url=$U file_path=$D/index.html files={\"owner.json\": \"$D/owner.json\"}"
  else echo "выгружено в $D (publish_url не задан: издать некуда)"; fi
else echo "‼ страница не издана: $(E=${E:-$D}; (echo "$E" | grep -m1 ОТКАЗ) || echo "$E" | tail -1 )" | cut -c1-300; fi
echo "== принять тик =="; python3 ctl.py tick-status 2>&1
