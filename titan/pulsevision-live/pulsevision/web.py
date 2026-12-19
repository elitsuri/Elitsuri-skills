"""Hebrew RTL dashboard and phone-camera pages (no external assets)."""

DASHBOARD_PAGE = """<!DOCTYPE html>
<html lang="he" dir="rtl">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PulseVision Live — קריאת דופק מהפנים</title>
<style>
body{font-family:system-ui,Arial,sans-serif;background:#0b1220;color:#e8f0fe;
margin:0;padding:20px}
h1{font-size:26px;margin:0 0 4px}
.sub{color:#9db4d8;margin-bottom:18px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(240px,1fr));
gap:16px}
.card{background:#131f38;border:1px solid #24406e;border-radius:14px;
padding:16px}
.bpm{font-size:72px;font-weight:800;color:#4ade80;line-height:1}
.unit{color:#9db4d8;font-size:18px}
.meter{height:14px;background:#0b1220;border-radius:8px;overflow:hidden}
.meter>div{height:100%;background:linear-gradient(90deg,#f59e0b,#4ade80);
width:0%}
button{background:#1d4ed8;color:#fff;border:0;border-radius:10px;
padding:10px 16px;font-size:15px;cursor:pointer;margin:2px}
button:hover{background:#2563eb}
canvas{width:100%;height:140px;background:#0b1220;border-radius:10px}
table{width:100%;border-collapse:collapse;font-size:14px}
td,th{padding:4px 6px;border-bottom:1px solid #24406e;text-align:right}
.warn{background:#3a2a10;border:1px solid #b45309;color:#fcd34d;
border-radius:10px;padding:10px 14px;margin-top:16px}
.log{font-family:monospace;font-size:12px;color:#9db4d8;direction:ltr;
text-align:left;white-space:pre-wrap}
a{color:#7dd3fc}
</style></head>
<body>
<h1>💓 PulseVision Live</h1>
<div class="sub">קריאת דופק מהפנים במצלמה (rPPG) — הערכה בלבד, לא מכשיר רפואי.
תאורה ותנועה משפיעות על הדיוק.</div>
<div class="grid">
<div class="card"><div>דופק משוער</div>
<div><span class="bpm" id="bpm">--</span> <span class="unit">BPM</span></div>
<div id="status">ממתין למצלמה או לסימולציה…</div></div>
<div class="card"><div>ביטחון המדידה</div>
<div class="meter"><div id="confbar"></div></div>
<div id="conf">0%</div>
<div id="detail"></div></div>
<div class="card"><div>סימולציה (דופק ידוע לבדיקה)</div>
<button onclick="sim(55)">55</button><button onclick="sim(72)">72</button>
<button onclick="sim(90)">90</button><button onclick="sim(120)">120</button>
<button onclick="resetSession()">איפוס</button>
<div>מצלמת טלפון: פתחו בטלפון את כתובת ה־Phone שהשרת הדפיס.</div>
</div></div>
<div class="card" style="margin-top:16px"><div>אות הדופק החי (ירוק מסונן)</div>
<canvas id="graph" width="900" height="140"></canvas></div>
<div class="grid" style="margin-top:16px">
<div class="card"><div>היסטוריית מדידות</div>
<table><thead><tr><th>שעה</th><th>BPM</th><th>ביטחון</th><th>מקור</th></tr>
</thead><tbody id="history"></tbody></table></div>
<div class="card"><div>לוג</div><div class="log" id="log"></div></div>
</div>
<div class="warn">⚠️ זו הערכה ניסיונית מהמצלמה, לא מדידה רפואית. שבו בשקט,
פנים לתאורה טובה, בלי תנועה — וחכו כ־15 שניות לקריאה יציבה.</div>
<script>
const token = new URLSearchParams(location.search).get('token') || '';
async function api(path, opts) {
  const r = await fetch(path + (path.includes('?') ? '&' : '?')
    + 'token=' + encodeURIComponent(token), opts);
  return r.json();
}
async function sim(bpm) {
  await api('/api/simulate', {method:'POST',
    headers:{'Content-Type':'application/json'},
    body: JSON.stringify({bpm})});
}
async function resetSession() { await api('/api/reset', {method:'POST'}); }
function draw(signal) {
  const c = document.getElementById('graph'), x = c.getContext('2d');
  x.clearRect(0,0,c.width,c.height);
  if (!signal || signal.length < 2) return;
  const max = Math.max(...signal.map(Math.abs)) || 1;
  x.strokeStyle = '#4ade80'; x.lineWidth = 2; x.beginPath();
  signal.forEach((v,i) => {
    const px = i/(signal.length-1)*c.width;
    const py = c.height/2 - v/max*(c.height/2-6);
    i ? x.lineTo(px,py) : x.moveTo(px,py);
  });
  x.stroke();
}
async function tick() {
  try {
    const s = await api('/api/state');
    const e = s.estimate || {};
    document.getElementById('bpm').textContent =
      e.bpm ? Math.round(e.bpm) : '--';
    const conf = Math.round((e.confidence||0)*100);
    document.getElementById('conf').textContent = conf + '%';
    document.getElementById('confbar').style.width = conf + '%';
    document.getElementById('status').textContent = e.bpm
      ? 'מקור: ' + s.source + ' · חלון ' + (e.coverage_seconds||0) + ' שניות'
      : (s.roi && s.roi.ok ? 'אוספים אות… ' + (e.coverage_seconds||0)
         + ' / 15 שניות' : 'לא זוהו פנים — קרבו את הפנים למצלמה');
    document.getElementById('detail').textContent =
      'FFT: ' + (e.spectral_bpm ?? '-') + ' · אוטוקורלציה: '
      + (e.autocorr_bpm ?? '-') + ' · תנועה: '
      + Math.round((e.motion_fraction||0)*100) + '%';
    draw(s.signal);
    document.getElementById('history').innerHTML =
      (s.history||[]).slice().reverse().map(h =>
        '<tr><td>' + new Date(h.time*1000).toLocaleTimeString('he-IL')
        + '</td><td>' + h.bpm + '</td><td>'
        + Math.round(h.confidence*100) + '%</td><td>' + h.source
        + '</td></tr>').join('');
    document.getElementById('log').textContent = (s.log||[]).join('\\n');
  } catch (err) { /* server momentarily busy */ }
}
setInterval(tick, 700); tick();
</script></body></html>
"""

PHONE_PAGE = """<!DOCTYPE html>
<html lang="he" dir="rtl">
<head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>PulseVision Live — מצלמה</title>
<style>
body{font-family:system-ui,Arial,sans-serif;background:#0b1220;color:#e8f0fe;
margin:0;padding:16px;text-align:center}
video{width:100%;max-width:480px;border-radius:14px;transform:scaleX(-1)}
button{background:#16a34a;color:#fff;border:0;border-radius:12px;
padding:14px 22px;font-size:17px;cursor:pointer}
#msg{color:#9db4d8;margin-top:12px}
</style></head>
<body>
<h2>💓 מצלמת PulseVision</h2>
<p>שבו מול תאורה טובה, פנים במרכז, בלי תנועה כ־15 שניות.</p>
<video id="v" autoplay playsinline muted></video>
<canvas id="c" width="96" height="72" style="display:none"></canvas>
<p><button id="start">הפעל מצלמה ושדר</button></p>
<div id="msg"></div>
<script>
const token = new URLSearchParams(location.search).get('token') || '';
const v = document.getElementById('v'), c = document.getElementById('c');
const msg = document.getElementById('msg');
let sending = false;
document.getElementById('start').onclick = async () => {
  try {
    const stream = await navigator.mediaDevices.getUserMedia(
      {video: {facingMode: 'user', width: 640, height: 480}, audio: false});
    v.srcObject = stream;
    msg.textContent = 'משדר… החזיקו את הפנים במרכז בלי לזוז';
    setInterval(sendFrame, 83);  // ~12 fps
  } catch (e) {
    msg.textContent = 'אין גישה למצלמה: ' + e.message
      + ' (צריך HTTPS — הפעילו את השרת עם --tls)';
  }
};
async function sendFrame() {
  if (sending || v.readyState < 2) return;
  sending = true;
  try {
    const x = c.getContext('2d', {willReadFrequently: true});
    x.drawImage(v, 0, 0, 96, 72);
    const data = x.getImageData(0, 0, 96, 72).data;
    const rgb = new Uint8Array(96 * 72 * 3);
    for (let i = 0, j = 0; i < data.length; i += 4, j += 3) {
      rgb[j] = data[i]; rgb[j+1] = data[i+1]; rgb[j+2] = data[i+2];
    }
    await fetch('/api/frame?w=96&h=72&token=' + encodeURIComponent(token),
      {method: 'POST', body: rgb,
       headers: {'Content-Type': 'application/octet-stream'}});
  } catch (e) { /* drop frame, keep streaming */ }
  sending = false;
}
</script></body></html>
"""
