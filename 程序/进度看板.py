#!/usr/bin/env python3
"""本地进度看板：读取 强化训练进度.json，在浏览器实时显示 15 套完成轮次。

只读文件，不连接手机、不点击页面，可在批量任务运行时同时打开。
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from settings import count_sets, load_settings

ROOT = Path(__file__).resolve().parent
PROGRESS = ROOT / "强化训练进度.json"
LOG = ROOT / "运行日志.txt"
PORT = 8765

PAGE = r"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>强化训练进度</title>
<style>
  :root{
    --bg:#0a0e12; --card:#121920; --line:#1e2a33; --text:#e8f1f2;
    --muted:#7d8f9b; --accent:#17d1a3; --warn:#ffb84d; --err:#ff6b6b;
  }
  *{box-sizing:border-box;margin:0;padding:0}
  body{
    background:radial-gradient(1200px 600px at 20% -10%,#12303a 0%,var(--bg) 55%) fixed;
    color:var(--text);font-family:"PingFang SC","Microsoft YaHei",system-ui,-apple-system,sans-serif;
    min-height:100vh;padding:28px 22px 40px;
  }
  .wrap{max-width:1180px;margin:0 auto}
  header{display:flex;flex-wrap:wrap;align-items:flex-end;gap:14px;justify-content:space-between;margin-bottom:18px}
  h1{font-size:22px;letter-spacing:.5px;font-weight:600}
  h1 span{color:var(--accent)}
  .meta{display:flex;align-items:center;gap:10px;color:var(--muted);font-size:13px}
  .dot{width:8px;height:8px;border-radius:50%;background:var(--accent);box-shadow:0 0 0 4px rgba(23,209,163,.15)}
  .dot.idle{background:var(--muted);box-shadow:0 0 0 4px rgba(125,143,155,.15)}
  .panel{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:18px 20px}
  .summary{display:grid;grid-template-columns:minmax(240px,1fr) auto;gap:18px;align-items:center;margin-bottom:16px}
  .big{font-size:34px;font-weight:700;letter-spacing:1px}
  .big em{font-style:normal;color:var(--accent)}
  .big small{font-size:15px;color:var(--muted);font-weight:400;margin-left:6px}
  .bar{height:10px;border-radius:99px;background:#0d1419;border:1px solid var(--line);overflow:hidden;margin-top:12px}
  .bar i{display:block;height:100%;width:0;background:linear-gradient(90deg,#0f9f8a,#17d1a3);transition:width .5s ease}
  .stats{display:flex;gap:22px;text-align:right}
  .stats div span{display:block;font-size:12px;color:var(--muted);margin-top:4px}
  .stats div strong{font-size:20px;font-weight:600}
  .grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(206px,1fr));gap:12px}
  .card{background:var(--card);border:1px solid var(--line);border-radius:14px;padding:14px 15px 13px;position:relative;transition:border-color .25s,transform .25s}
  .card:hover{transform:translateY(-2px);border-color:#2b3d49}
  .card.done{border-color:rgba(23,209,163,.45);background:linear-gradient(160deg,rgba(23,209,163,.10),var(--card) 60%)}
  .card.active{border-color:rgba(255,184,77,.6);box-shadow:0 0 0 1px rgba(255,184,77,.2),0 10px 24px -18px rgba(255,184,77,.8)}
  .card .row{display:flex;align-items:center;justify-content:space-between}
  .card .no{font-size:15px;font-weight:600}
  .card .no b{color:var(--accent);font-size:19px;margin-right:2px}
  .tag{font-size:11px;padding:3px 8px;border-radius:99px;border:1px solid var(--line);color:var(--muted);white-space:nowrap}
  .tag.ok{color:var(--accent);border-color:rgba(23,209,163,.45);background:rgba(23,209,163,.08)}
  .tag.run{color:var(--warn);border-color:rgba(255,184,77,.45);background:rgba(255,184,77,.08)}
  .pips{display:flex;gap:6px;margin:13px 0 8px}
  .pips i{flex:1;height:6px;border-radius:99px;background:#0d1419;border:1px solid var(--line)}
  .pips i.on{background:var(--accent);border-color:var(--accent)}
  .card.active .pips i.on{background:var(--warn);border-color:var(--warn)}
  .foot{display:flex;align-items:center;justify-content:space-between;color:var(--muted);font-size:12px}
  .err{margin-top:14px;border:1px solid rgba(255,107,107,.35);background:rgba(255,107,107,.07);color:#ffc2c2;
       border-radius:12px;padding:11px 14px;font-size:13px;line-height:1.6;display:none}
  .err b{color:var(--err)}
  footer{margin-top:16px;color:#54646f;font-size:12px;line-height:1.7}
  .logbox{margin-top:14px}
  .loghead{display:flex;justify-content:space-between;color:var(--muted);font-size:12px;margin-bottom:9px}
  pre#log{max-height:230px;overflow:auto;font-family:Consolas,Menlo,monospace;font-size:12px;
          line-height:1.75;color:#9fb2bd;white-space:pre-wrap;word-break:break-all}
  pre#log b{color:var(--accent);font-weight:500}
  pre#log i{color:var(--warn);font-style:normal}
  @media (max-width:560px){.summary{grid-template-columns:1fr}.stats{text-align:left;justify-content:flex-start}}
</style>
</head>
<body>
<div class="wrap">
  <header>
    <h1>强化训练 <span>进度看板</span></h1>
    <div class="meta"><span class="dot" id="dot"></span><span id="status">读取中…</span></div>
  </header>

  <section class="panel summary">
    <div>
      <div class="big"><em id="doneRounds">0</em><small>/ 45 轮已完成</small></div>
      <div class="bar"><i id="barFill"></i></div>
    </div>
    <div class="stats">
      <div><strong id="doneSets">0</strong><span>套已完成</span></div>
      <div><strong id="nowSet">—</strong><span>当前套题</span></div>
      <div><strong id="updated">—</strong><span>最近更新</span></div>
    </div>
  </section>

  <div class="grid" id="grid"></div>
  <div class="err" id="err"></div>

  <section class="panel logbox">
    <div class="loghead"><span>最近进展</span><span id="logAge"></span></div>
    <pre id="log"></pre>
  </section>

  <footer>
    数据来自程序目录下的“强化训练进度.json”，每 3 秒自动刷新；本页面只读文件，不会操作手机。<br>
    关闭本窗口不会影响批量任务。
  </footer>
</div>

<script>
const TARGET = __TARGET__, TOTAL = __TOTAL__;

function fmtTime(value){
  if(!value) return "—";
  const d = new Date(value);
  if(Number.isNaN(d.getTime())) return value;
  return d.toLocaleTimeString("zh-CN", {hour12:false});
}

function render(data){
  const sets = data.sets || {};
  const current = data.current_set;
  let doneRounds = 0, doneSets = 0;
  let html = "";
  for(let i = 1; i <= TOTAL; i++){
    const item = sets[String(i)] || {};
    const rounds = Math.max(0, Math.min(TARGET, Number(item.rounds || 0)));
    doneRounds += rounds;
    const ok = rounds >= TARGET;
    if(ok) doneSets++;
    const active = current === i && !ok;
    const pips = Array.from({length: TARGET}, (_, idx) => idx + 1)
      .map(n => `<i class="${n <= rounds ? "on" : ""}"></i>`).join("");
    const tag = ok ? '<span class="tag ok">已完成</span>'
              : active ? '<span class="tag run">进行中</span>'
              : rounds > 0 ? '<span class="tag">待补足</span>' : '<span class="tag">未开始</span>';
    html += `<article class="card ${ok ? "done" : ""} ${active ? "active" : ""}">
      <div class="row"><span class="no"><b>${i}</b>套</span>${tag}</div>
      <div class="pips">${pips}</div>
      <div class="foot"><span>${rounds} / ${TARGET} 轮</span><span>${ok ? "✓" : (item.verified_at ? fmtTime(item.verified_at) : "")}</span></div>
    </article>`;
  }
  document.getElementById("grid").innerHTML = html;
  document.getElementById("doneRounds").textContent = doneRounds;
  document.getElementById("doneSets").textContent = doneSets;
  document.getElementById("nowSet").textContent = current ? `第 ${current} 套` : "—";
  document.getElementById("barFill").style.width = (doneRounds / (TARGET * TOTAL) * 100).toFixed(1) + "%";
  document.getElementById("updated").textContent = fmtTime(data.updated_at);

  const err = document.getElementById("err");
  const age = data.updated_at ? Date.now() - new Date(data.updated_at).getTime() : Infinity;
  if(data.last_error && age > 5 * 60 * 1000){
    err.style.display = "block";
    err.innerHTML = `<b>批量任务可能已中断：</b>${data.last_error}`;
  } else {
    err.style.display = "none";
  }

  const fresh = data.updated_at && (Date.now() - new Date(data.updated_at).getTime() < 10 * 60 * 1000);
  document.getElementById("dot").className = "dot" + (fresh ? "" : " idle");
  document.getElementById("status").textContent = fresh
    ? `运行中 · 更新于 ${fmtTime(data.updated_at)}`
    : `暂无新进展 · 最后 ${fmtTime(data.updated_at)}`;

  const logEl = document.getElementById("log");
  const lines = data.log_tail || [];
  if(lines.length){
    logEl.innerHTML = lines.map(line => {
      const safe = line.replace(/[&<>]/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;"}[c]));
      if(/^\[\d\d:\d\d:\d\d\]|通过|已核验|目标完成|整套结束/.test(safe)) return `<b>${safe}</b>`;
      if(/错误|异常|重试|中断/.test(safe)) return `<i>${safe}</i>`;
      return safe;
    }).join("\n");
    logEl.scrollTop = logEl.scrollHeight;
    document.getElementById("logAge").textContent = data.log_updated_at ? `更新于 ${fmtTime(data.log_updated_at)}` : "";
  }else{
    logEl.textContent = "暂无日志；使用根目录“开始答题.cmd”启动时才会写入日志。";
  }
}

async function tick(){
  try{
    const res = await fetch("/api/progress", {cache:"no-store"});
    const data = await res.json();
    render(data);
  }catch(e){
    document.getElementById("dot").className = "dot idle";
    document.getElementById("status").textContent = "读取失败，请确认看板服务仍在运行";
  }
}
tick();
setInterval(tick, 3000);
</script>
</body>
</html>
"""


def read_progress() -> dict:
    if not PROGRESS.exists():
        return {"sets": {}, "updated_at": None, "last_error": "尚未找到进度文件"}
    try:
        data = json.loads(PROGRESS.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return {"sets": {}, "updated_at": None, "last_error": f"进度文件读取失败：{exc}"}
    data["log_tail"] = read_log_tail()
    data["log_updated_at"] = (
        datetime.fromtimestamp(LOG.stat().st_mtime).isoformat(timespec="seconds")
        if LOG.exists() else None
    )
    return data


def read_log_tail(limit: int = 14) -> list[str]:
    if not LOG.exists():
        return []
    try:
        with LOG.open("rb") as handle:
            handle.seek(0, 2)
            size = handle.tell()
            handle.seek(max(0, size - 20000))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return []
    lines = [line.rstrip() for line in text.splitlines() if line.strip()]
    return lines[-limit:]


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        if self.path.startswith("/api/progress"):
            payload = json.dumps(read_progress(), ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        if self.path in {"/", "/index.html"}:
            settings = load_settings()
            page = (
                PAGE.replace("__TARGET__", str(settings["target_rounds"]))
                .replace("__TOTAL__", str(count_sets(settings["sets"])))
            )
            payload = page.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)
            return
        self.send_error(404)

    def log_message(self, *_args) -> None:
        return


def main() -> int:
    url = f"http://127.0.0.1:{PORT}/"
    open_browser = (
        "--no-browser" not in sys.argv[1:]
        and os.environ.get("PROGRESS_BOARD_NO_BROWSER") != "1"
    )
    try:
        server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    except OSError:
        print(f"端口 {PORT} 已被占用；看板可能已在运行，直接打开 {url}", file=sys.stderr)
        if open_browser:
            webbrowser.open(url)
        return 0
    print(f"进度看板已启动：{url}")
    print("关闭此窗口即停止看板（不影响批量答题）。")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
