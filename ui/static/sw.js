/* Farm UI service worker — shows an animated "starting" page if the app is
   down (e.g. during ./restart.sh --ui) and reloads once it answers /health.
   It does NOT cache the app or its API: only failed navigations are covered,
   so there is no stale-shell risk. */
const HEALTH = "/health";

const STARTING_HTML = `<!doctype html><html lang="en"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Llama RPC Farm — starting…</title>
<style>
  :root{--bg:#0b0f14;--fg:#e7eef7;--muted:#7d8aa0;--accent:#4ea1ff;--accent2:#8b5cf6}
  *{box-sizing:border-box}
  html,body{height:100%}
  body{margin:0;background:radial-gradient(1200px 700px at 50% -10%,#16233a 0%,var(--bg) 55%);
    color:var(--fg);font:15px/1.5 system-ui,-apple-system,Segoe UI,Roboto,sans-serif;
    display:flex;align-items:center;justify-content:center;overflow:hidden}
  .bg{position:fixed;inset:-20%;background:
    radial-gradient(closest-side,rgba(78,161,255,.16),transparent 70%) 20% 30%/45% 45% no-repeat,
    radial-gradient(closest-side,rgba(139,92,246,.16),transparent 70%) 80% 70%/50% 50% no-repeat;
    filter:blur(10px);animation:drift 14s ease-in-out infinite alternate}
  @keyframes drift{from{transform:translate3d(-2%,-1%,0) scale(1)}to{transform:translate3d(3%,2%,0) scale(1.08)}}
  .card{position:relative;text-align:center;padding:40px 44px;max-width:520px}
  .ring{width:112px;height:112px;margin:0 auto 26px;position:relative}
  .ring i{position:absolute;inset:0;border-radius:50%;border:2px solid transparent;
    border-top-color:var(--accent);border-right-color:var(--accent2);animation:spin 1.15s linear infinite}
  .ring i:nth-child(2){inset:12px;border-top-color:var(--accent2);border-right-color:transparent;
    border-left-color:var(--accent);animation-duration:1.7s;animation-direction:reverse}
  .ring i:nth-child(3){inset:24px;border-top-color:var(--accent);border-right-color:transparent;
    border-bottom-color:var(--accent2);animation-duration:2.3s}
  .ring b{position:absolute;inset:34px;border-radius:50%;
    background:linear-gradient(135deg,var(--accent),var(--accent2));
    box-shadow:0 0 28px rgba(78,161,255,.55);animation:pulse 1.9s ease-in-out infinite}
  @keyframes spin{to{transform:rotate(360deg)}}
  @keyframes pulse{0%,100%{transform:scale(.9);opacity:.85}50%{transform:scale(1.06);opacity:1}}
  h1{margin:0 0 8px;font-size:22px;font-weight:650;letter-spacing:.2px}
  p{margin:0;color:var(--muted);font-size:14px}
  .bar{margin:26px auto 0;width:240px;height:4px;border-radius:4px;background:#1b2432;overflow:hidden}
  .bar span{display:block;height:100%;width:38%;border-radius:4px;
    background:linear-gradient(90deg,var(--accent),var(--accent2));animation:slide 1.4s ease-in-out infinite}
  @keyframes slide{0%{transform:translateX(-110%)}100%{transform:translateX(370%)}}
  .dots::after{content:'';animation:dots 1.5s steps(4,end) infinite}
  @keyframes dots{0%{content:''}25%{content:'.'}50%{content:'..'}75%{content:'...'}}
  .slow{margin-top:14px;font-size:12px;color:#5f6b7f;opacity:0;transition:opacity .5s}
  .slow.on{opacity:1}
</style></head><body>
<div class="bg"></div>
<div class="card">
  <div class="ring"><i></i><i></i><i></i><b></b></div>
  <h1>Llama RPC Farm is starting<span class="dots"></span></h1>
  <p id="msg">Waiting for the control plane to come back up.</p>
  <div class="bar"><span></span></div>
  <p class="slow" id="slow">This can take ~20–30s after a restart. Hang tight.</p>
</div>
<script>
  var started=Date.now(), slow=document.getElementById('slow'), msg=document.getElementById('msg');
  function poll(){
    fetch('${HEALTH}?t='+Date.now(),{cache:'no-store'})
      .then(function(r){ return r.json().catch(function(){return {ready:true};}).then(function(d){
        if(r && r.status<500 && !(d && d.ready===false)){ msg.textContent='Ready — reloading…'; location.reload(); return; }
        throw 0;
      }); })
      .catch(function(){});
    if(Date.now()-started>12000) slow.classList.add('on');
    setTimeout(poll, 1500);
  }
  setTimeout(poll, 700);
</script></body></html>`;

self.addEventListener("install", (e) => { self.skipWaiting(); });
self.addEventListener("activate", (e) => { e.waitUntil(self.clients.claim()); });
self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method === "GET" && req.mode === "navigate") {
    e.respondWith(
      fetch(req).catch(() =>
        new Response(STARTING_HTML, {
          status: 503,
          headers: { "Content-Type": "text/html; charset=utf-8", "Cache-Control": "no-store" },
        })
      )
    );
  }
});
