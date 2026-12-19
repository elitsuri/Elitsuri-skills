"""Embedded web pages: phone camera client + desktop dashboard.

Both pages are dependency-free HTML/JS served by the local server.
The phone page uses getUserMedia, downscales video to a 160x120 grayscale
raster on a canvas, and POSTs raw frames to /frame. The dashboard polls
/state and /frame.raw and draws the feed with tracking overlays.
"""

PHONE_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DiceVision Live - Phone Camera</title>
<style>
 body{font-family:system-ui,sans-serif;background:#0b1220;color:#e8eefc;margin:0;padding:16px}
 h1{font-size:20px} video{width:100%;border-radius:12px;background:#000}
 button{background:#22c55e;color:#04120a;border:0;border-radius:10px;
        padding:14px 20px;font-size:17px;font-weight:700;width:100%}
 #status{margin:12px 0;font-size:16px} .warn{color:#fbbf24}
</style></head><body>
<h1>DiceVision Live - phone camera</h1>
<p>Point the camera at the die / shaker box. Frames stay on your local WiFi.</p>
<video id="v" autoplay playsinline muted></video>
<canvas id="c" width="160" height="120" style="display:none"></canvas>
<div id="status">Not connected.</div>
<button id="start">Start camera and stream</button>
<script>
const v=document.getElementById('v'), c=document.getElementById('c'),
      ctx=c.getContext('2d',{willReadFrequently:true}),
      statusEl=document.getElementById('status');
let streaming=false, sent=0, errors=0;
const TOKEN=new URLSearchParams(location.search).get('token')||'';
async function start(){
  if(streaming) return;  // double-tap guard
  try{await navigator.wakeLock?.request('screen');}catch(e){}
  if(!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia){
    statusEl.innerHTML='<span class="warn">Camera API unavailable. Browsers '+
      'require a secure context (HTTPS or localhost) for camera access. '+
      'Restart the server with --tls and open the https:// address, or see README.</span>';
    return;
  }
  try{
    const stream=await navigator.mediaDevices.getUserMedia(
      {video:{facingMode:'environment',width:{ideal:640},height:{ideal:480}},audio:false});
    v.srcObject=stream; streaming=true;
    statusEl.textContent='Streaming frames to DiceVision server...';
    loop();
  }catch(e){ statusEl.innerHTML='<span class="warn">Camera error: '+e.message+'</span>'; }
}
async function loop(){
  if(!streaming) return;
  // Center-crop to 4:3 instead of squashing the sensor aspect.
  const vw=v.videoWidth||640, vh=v.videoHeight||480;
  const cw=Math.min(vw, vh*4/3), ch=cw*3/4;
  ctx.drawImage(v,(vw-cw)/2,(vh-ch)/2,cw,ch,0,0,160,120);
  const img=ctx.getImageData(0,0,160,120).data;
  const gray=new Uint8Array(160*120);
  for(let i=0,j=0;i<img.length;i+=4,j++)
    gray[j]=(img[i]*0.299+img[i+1]*0.587+img[i+2]*0.114)|0;
  try{
    const r=await fetch('/frame?w=160&h=120&token='+TOKEN,{method:'POST',
      headers:{'Content-Type':'application/octet-stream'},body:gray});
    if(r.ok){sent++;}else{errors++;}
  }catch(e){errors++;}
  statusEl.textContent='Streaming. Frames sent: '+sent+'  errors: '+errors;
  setTimeout(loop,50);  // ~20 fps
}
document.getElementById('start').onclick=start;
</script></body></html>"""

DASHBOARD_PAGE = """<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>DiceVision Live - Dashboard</title>
<style>
 body{font-family:system-ui,sans-serif;background:#0b1220;color:#e8eefc;margin:0;padding:18px}
 h1{margin:0 0 4px} .sub{color:#93a4c4;margin-bottom:14px}
 .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:16px}
 .card{background:#121c33;border:1px solid #22345e;border-radius:14px;padding:16px}
 canvas{width:100%;image-rendering:pixelated;border-radius:10px;background:#000}
 .big{font-size:64px;font-weight:800;line-height:1}
 .bar{height:14px;background:#1c2a4a;border-radius:7px;overflow:hidden}
 .bar>div{height:100%;background:#22c55e;transition:width .15s}
 .dist{display:flex;gap:6px;align-items:flex-end;height:90px;margin-top:10px}
 .dist div{flex:1;background:#2b4a8f;border-radius:6px 6px 0 0;text-align:center;
           font-size:13px;padding-top:4px;min-height:18px}
 button{background:#2563eb;color:#fff;border:0;border-radius:9px;
        padding:10px 16px;font-size:15px;font-weight:600;cursor:pointer}
 table{width:100%;border-collapse:collapse;font-size:14px}
 td,th{padding:5px 6px;border-bottom:1px solid #22345e;text-align:left}
 .muted{color:#93a4c4;font-size:14px}
</style></head><body>
<h1>DiceVision Live</h1>
<div class="sub">Phone-over-WiFi die tracking and probabilistic outcome prediction.
Prediction sharpens as motion decays; it is never certainty mid-shake.</div>
<div class="grid">
 <div class="card"><h2>Live feed + tracking</h2>
  <canvas id="feed" width="160" height="120"></canvas>
  <p class="muted" id="track">Waiting for frames. Open /phone on your phone,
  or run a simulation.</p>
  <button onclick="simulate()">Run simulation roll</button>
  <button onclick="resetAll()">Reset</button></div>
 <div class="card"><h2>Prediction</h2>
  <div class="big" id="best">-</div>
  <p>Confidence <b id="conf">-</b></p>
  <div class="bar"><div id="confbar" style="width:0%"></div></div>
  <div class="dist" id="dist"></div>
  <p class="muted" id="basis"></p></div>
 <div class="card"><h2>Roll log &amp; accuracy</h2>
  <p id="acc" class="muted">No rolls scored yet. Chance baseline: 16.7%.</p>
  <table><thead><tr><th>Final</th><th>Predicted</th><th>Conf.</th><th>Hit</th></tr></thead>
  <tbody id="rolls"></tbody></table></div>
</div>
<script>
const feed=document.getElementById('feed'), fctx=feed.getContext('2d');
const TOKEN=new URLSearchParams(location.search).get('token')||'';
async function simulate(){await fetch('/simulate?token='+TOKEN,{method:'POST'});}
async function resetAll(){await fetch('/reset?token='+TOKEN,{method:'POST'});}
async function tick(){
  try{
    const s=await (await fetch('/state?token='+TOKEN)).json();
    const raw=await (await fetch('/frame.raw?token='+TOKEN)).arrayBuffer();
    if(s.frame_size && raw.byteLength===s.frame_size[0]*s.frame_size[1]){
      const [w,h]=s.frame_size; feed.width=w; feed.height=h;
      const img=fctx.createImageData(w,h), g=new Uint8Array(raw);
      for(let i=0,j=0;j<g.length;i+=4,j++){
        img.data[i]=img.data[i+1]=img.data[i+2]=g[j]; img.data[i+3]=255;}
      fctx.putImageData(img,0,0);
      if(s.bbox){fctx.strokeStyle='#22c55e';fctx.lineWidth=1;
        fctx.strokeRect(s.bbox[0],s.bbox[1],s.bbox[2]-s.bbox[0],s.bbox[3]-s.bbox[1]);}
      if(s.centroid){fctx.fillStyle='#f59e0b';
        fctx.beginPath();fctx.arc(s.centroid[0],s.centroid[1],2.5,0,7);fctx.fill();}
    }
    document.getElementById('track').textContent=
      'Source: '+s.source+' | frames: '+s.frames_received+
      ' | speed: '+s.speed_px_s+' px/s | spin: '+s.spin_rad_s+' rad/s'+
      ' | energy: '+s.energy+' | face read: '+(s.face_read??'-')+
      (s.settled?' | SETTLED':'');
    if(s.prediction){
      document.getElementById('best').textContent=s.prediction.best_face;
      document.getElementById('conf').textContent=
        Math.round(s.prediction.confidence*100)+'%';
      document.getElementById('confbar').style.width=
        (s.prediction.confidence*100)+'%';
      document.getElementById('basis').textContent=s.prediction.basis;
      const d=document.getElementById('dist'); d.innerHTML='';
      for(const [face,p] of Object.entries(s.prediction.distribution)){
        const el=document.createElement('div');
        el.style.height=Math.max(18,p*90)+'px';
        el.textContent=face+' '+Math.round(p*100)+'%'; d.appendChild(el);}
    }
    const a=s.accuracy;
    document.getElementById('acc').textContent=a.rolls_scored?
      ('Accuracy: '+a.correct+'/'+a.rolls_scored+' = '+
       Math.round(a.rate*100)+'% (chance baseline 16.7%)') :
      'No rolls scored yet. Chance baseline: 16.7%.';
    document.getElementById('rolls').innerHTML=s.rolls.slice().reverse().map(r=>
      '<tr><td>'+(r.final_face??'-')+'</td><td>'+(r.predicted_face??'-')+
      '</td><td>'+Math.round(r.confidence*100)+'%</td><td>'+
      (r.correct===null?'-':r.correct?'yes':'no')+'</td></tr>').join('');
  }catch(e){/* server momentarily busy */}
  setTimeout(tick,120);
}
tick();
</script></body></html>"""
