"""Self-contained start page for the unprivileged browser."""
from base64 import b64encode
from hashlib import sha256
from html import escape
from urllib.parse import urlsplit


# Artwork is part of the page. Opening a tab never fetches logos or favicons.
_SITES = (
    ("哔哩哔哩", "https://www.bilibili.com/", """
      <g fill="none" stroke="#ff86ae" stroke-width="5" stroke-linecap="round">
        <rect x="7" y="16" width="50" height="39" rx="10"/>
        <path d="M20 7l9 9m15-9-9 9M22 30v9m20-9v9"/>
      </g>"""),
    ("抖音", "https://www.douyin.com/", """
      <path d="M34 8h9c1 8 6 12 13 13v9c-5 0-10-2-13-5v16a17 17 0 1 1-20-17v10a7.5 7.5 0 1 0 11 7z" fill="#ff4674" transform="translate(2 2)"/>
      <path d="M32 6h9c1 8 6 12 13 13v9c-5 0-10-2-13-5v16a17 17 0 1 1-20-17v10a7.5 7.5 0 1 0 11 7z" fill="#4ff7ed"/>
      <path d="M34 8h9c1 8 6 12 13 13v7c-5 0-10-2-13-5v16a17 17 0 0 1-28 13 17 17 0 0 1 8-26v8a7.5 7.5 0 1 0 11 7z" fill="white"/>"""),
    ("央视网", "https://www.cctv.com/", """
      <path d="M5 32a27 27 0 0 1 54 0c0 15-12 27-27 27S5 47 5 32" fill="#fff"/>
      <path d="M7 21A27 27 0 0 1 58 34C47 18 24 14 7 21Z" fill="#ff5360"/>
      <g stroke="#172d45" stroke-width="3.7" stroke-linecap="round" stroke-linejoin="round" fill="none">
        <path d="M18 29a6 6 0 1 0 0 10m13-10a6 6 0 1 0 0 10M34 28h9m-5 0v12m8-12 4 12 4-12"/>
      </g>"""),
    ("爱奇艺", "https://www.iqiyi.com/", """
      <rect x="3" y="12" width="58" height="40" rx="12" fill="none" stroke="#71ef6e" stroke-width="4"/>
      <path d="M12 29v10m0-16v1m15 3c-8-5-11 0-11 6s4 10 11 6m0-12v16m7-14v10m0-16v1m5 3 5 9m4-9-6 16m11-14v10m0-16v1"
            fill="none" stroke="#71ef6e" stroke-width="3.5" stroke-linecap="round"/>"""),
    ("腾讯视频", "https://v.qq.com/", """
      <path d="M12 11Q14 3 22 6Q43 14 57 27Q62 32 57 37Q42 51 21 58Q13 60 12 53Q7 31 12 11" fill="#56dbf9"/>
      <path d="M12 11Q14 3 22 6Q43 14 57 27Q60 30 59 33Q50 24 28 22L12 47Q9 23 12 11" fill="#ffbd48"/>
      <path d="M22 19Q22 14 27 16L50 29Q54 32 50 35L27 48Q22 50 22 45Z" fill="#52d37f"/>
      <path d="M28 23L44 32L28 41Z" fill="white"/>"""),
    ("优酷", "https://www.youku.com/", """
      <path d="M25 10A24 24 0 1 0 48 50" stroke="#45c6ff" stroke-width="9" fill="none" stroke-linecap="round"/>
      <path d="M36 8a24 24 0 0 1 19 31" stroke="#ff6584" stroke-width="9" fill="none" stroke-linecap="round"/>
      <path d="M25 22q0-3 3-2l17 10q3 2 0 4L28 44q-3 1-3-2z" fill="#fff"/>"""),
)

# Native hyperlinks and GET submission also work without JavaScript. Keep
# arrow navigation away from text editing, IME candidates and GTK shortcuts.
_KEYS = """document.addEventListener('keydown', e => {
  if (!e.key.startsWith('Arrow')) return;
  if (e.isComposing || e.keyCode === 229 || e.ctrlKey || e.altKey || e.metaKey || e.shiftKey) return;
  const input = document.querySelector('input');
  const links = [...document.querySelectorAll('nav a')];
  const i = links.indexOf(e.target);
  const cols = getComputedStyle(document.querySelector('nav')).gridTemplateColumns.split(' ').length;
  let next;
  if (i < 0) {
    if (e.key === 'ArrowDown') next = links[0];
  } else {
    if (e.key === 'ArrowUp') next = i < cols ? input : links[i - cols];
    if (e.key === 'ArrowDown' && (Math.floor(i / cols) + 1) * cols < links.length)
      next = links[Math.min(i + cols, links.length - 1)];
    if (e.key === 'ArrowLeft') next = links[i - 1];
    if (e.key === 'ArrowRight') next = links[i + 1];
  }
  if (next) { e.preventDefault(); next.focus(); }
});"""

_PAGE = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<meta http-equiv="Content-Security-Policy" content="default-src 'none';base-uri 'none';form-action https://www.baidu.com;style-src 'unsafe-inline';script-src 'sha256-KEY_HASH'">
<title>起始页 · SlintMac</title>
<style>
*{box-sizing:border-box}
body{margin:0;background:#0b1b32;color:#effbff;font:18px/1.4 "Noto Sans CJK SC","Microsoft YaHei",sans-serif}
.sky{position:fixed;inset:0;overflow:hidden;pointer-events:none;background:
  radial-gradient(ellipse at 76% 40%,#30678180,transparent 56%),
  linear-gradient(#0d1d34 2%,#193957 44%,#39768a 63%,#86cec9 78%,#0f3146 79%,#0b1b32)}
.land{width:100%;height:100%}
.moon{position:absolute;top:11%;right:12%;width:clamp(58px,6.3vw,104px);height:auto}
main{position:relative;min-height:100vh;display:flex;align-items:center;justify-content:center;
  flex-direction:column;padding:36px 4vw 12vh}
h1{display:flex;align-items:center;gap:13px;margin:0;color:#f1fbff;
  font:600 clamp(33px,3vw,44px)/1.2 "Noto Sans",sans-serif;letter-spacing:-1.2px}
h1 svg{width:1.26em;height:1.26em}
form{display:flex;align-items:center;width:min(780px,85%);padding:7px 7px 7px 24px;
  gap:16px;margin:clamp(26px,5vh,48px) 0 clamp(38px,7vh,64px);
  border-radius:24px;background:#f4fbff;box-shadow:0 12px 28px #02112730}
form:focus-within{box-shadow:0 0 0 4px #82edf555,0 14px 28px #02112745}
input,button{border:none;outline:none;font:inherit}
input{padding:0;min-width:0;flex:1;background:transparent;font-size:21px;color:#12283c;caret-color:#14706f}
input::placeholder{color:#617585;opacity:1}
button{height:56px;min-width:112px;border-radius:18px;font-size:19px;font-weight:600;
  background:#125c69;color:white;cursor:pointer}
button:hover,button:focus{background:#087d7d}
button:focus{outline:3px solid #20384d;outline-offset:1px}
nav{display:grid;width:min(1080px,100%);grid-template-columns:repeat(6,minmax(0,1fr));gap:clamp(12px,1.3vw,20px)}
a{display:flex;align-items:center;justify-content:center;flex-direction:column;gap:10px;
  text-decoration:none;color:inherit;font-weight:500;font-size:clamp(18px,1.6vw,22px);
  min-height:clamp(118px,19vh,154px);border-radius:22px;
  background:linear-gradient(145deg,#213d56f5,#10273ef5);border:1px solid #c4f6ff3d;box-shadow:0 9px 18px #07172f29}
a svg{width:clamp(48px,4.4vw,62px);height:auto}
a:hover,a:focus{outline:3px solid #98fff2;outline-offset:3px;background:#17445b;color:white}
a:active,button:active{background:#0c5261}
h2{width:min(1080px,100%);display:flex;align-items:center;gap:9px;font-size:17px;font-weight:600;
  margin:30px 0 12px;color:#fff;text-shadow:0 1px 4px #06223e}
.saved a{min-height:58px;padding:0 12px;flex-direction:row;gap:9px;border-radius:16px;
  background:#112d45e8;font-size:17px}
.saved a:hover,.saved a:focus{background:#17445b}
.saved span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
@media(max-width:840px){nav{grid-template-columns:repeat(3,minmax(0,1fr))}form{width:100%}a{min-height:114px}main{padding-bottom:6vh}}
@media(max-width:520px){h1{font-size:28px}.moon{display:none}button{min-width:72px;height:46px}
  input{font-size:17px}form{padding-left:14px;gap:8px}a,.saved a{font-size:15px}.saved a{padding:0 7px}}
@media(max-height:560px){main{padding:24px 4vw}form{margin:20px 0 26px}a{min-height:108px}h2{margin-top:19px}}
</style>
</head><body>
<div class="sky" aria-hidden="true">
<svg class="moon" viewBox="0 0 100 100"><path fill="#d5fff5" d="M67 6A46 46 0 1 1 8 68A43 43 0 0 0 67 6"/></svg>
<svg class="land" viewBox="0 0 1440 720" preserveAspectRatio="none">
<defs>
  <linearGradient id="lake" x2="0" y2="1"><stop stop-color="#4b99a5"/><stop offset=".42" stop-color="#23516c"/><stop offset="1" stop-color="#0f223c"/></linearGradient>
  <linearGradient id="trail"><stop stop-color="#b4e9ff" stop-opacity="0"/><stop offset="1" stop-color="#d0ffff"/></linearGradient>
  <path id="pine" d="M0 0l-6 18 3-1-8 16 5-2-9 17h13v8h4v-8h13L6 31l5 2-8-16 3 1z"/>
</defs>
<path d="M33 105h.5M83 221h.2M131 72h.5M223 178h.3M252 65h.3M314 192h.3M364 126h.4M408 78h.4M475 183h.3M550 49h.5M610 89h.6M751 38h.5M850 101h.3M943 63h.4M1068 159h.4M1170 50h.3M1306 202h.3M1370 91h.4M1411 167h.5"
      stroke="#c9faff" stroke-opacity=".72" stroke-linecap="round" stroke-width="2.5"/>
<path fill="#dafdf8" d="M168 116l2 6 5 2-5 1-2 6-1-6-6-1 6-2zm852-34 1 4 5 2-5 1-1 4-1-4-4-1 4-2zm326 182 2 6 6 2-6 1-2 6-1-6-6-1 6-2z"/>
<path d="M340 184l138-59-10 6z" fill="url(#trail)" opacity=".5"/>
<path fill="#386687" d="M0 335l65-26 41 19 37-4 55 34 79-39 75 39 54-10 178 75 290 6 161-61 89 12 81-66 35 7 93-49 25 20 27-5 55 28V567H0z"/>
<path fill="#214963" d="M0 315l55-46 21 12 16-6 39 38 17 4 33 31 31 4 77 60 119 18 206 95 186-7 130-50 70 7 111-57 83-8 123-81 19 3 47-39 67-10V563H0z"/>
<path fill="#497e91" d="M55 269l21 12 16-6 39 38 17 4 33 31-58-30-11-1-25-19-21 9 7-14zM1383 293l-23 24-24 15-19-3-61 41 39-8 24-16 12 3 39-27z"/>
<path fill="#18364f" d="M0 374l77 13 81 57 73 16 83 45 64 6 80 35 51 15H0zM1440 371l-91 45-63 4-101 57-58 9-123 61-91 14h527z"/>
<path fill="url(#lake)" d="M0 558H1440V720H0z"/>
<path d="M89 565h1260M239 575h278m11 0h113m171-1h156m-703 21h83m19-4h55m293-5h142m-247 16h77m-174 10h95m80 42h122m-278-23h42m401-20h121m-88 51h114m-471 25h117"
      stroke="#9ddedd" stroke-opacity=".35" stroke-width="2" stroke-linecap="round"/>
<path d="M1173 565h86m-63 6h70m-102 5h73m-58 8h89m-76 7h42m7 4h14m-94 6h77m-58 8h97m-75 9h34m-86 8h91m-49 12h55m-76 19h66"
      stroke="#adfff2" stroke-opacity=".56" stroke-width="3" stroke-linecap="round"/>
<path fill="#102a43" d="M0 469l78 42 68 13 29 25 62 14 108 22H0zM1440 498l-69 18-21 24-152 20-43 16h285z"/>
<g fill="#0a1a32">
  <path d="M0 539l84 22 39 39 120 28 51 43 206 49H0zM1440 548l-58 22-53 49-32 5-36 28-121 20-85 48h385z"/>
  <use href="#pine" transform="translate(23 412) scale(2.9)"/><use href="#pine" transform="translate(68 477) scale(1.9)"/>
  <use href="#pine" transform="translate(118 528) scale(1.5)"/><use href="#pine" transform="translate(173 548) scale(1.4)"/>
  <use href="#pine" transform="translate(1427 434) scale(2.4)"/><use href="#pine" transform="translate(1382 481) scale(2)"/>
  <use href="#pine" transform="translate(1351 526) scale(1.5)"/><use href="#pine" transform="translate(1302 548) scale(1.5)"/>
</g>
</svg>
</div>
<main>
<h1><svg viewBox="0 0 48 48" aria-hidden="true">
  <circle cx="24" cy="24" r="21.5" fill="none" stroke="#abfff2" stroke-width="2.5"/>
  <path d="M37 11l-8 18-18 8 8-18z" fill="#91ffea"/><path d="M29 29l-18 8 8-18z" fill="#f0ffff"/>
  <circle cx="24" cy="24" r="3.5" fill="#184259"/>
</svg>SlintMac</h1>
<form action="https://www.baidu.com/s" method="get" accept-charset="UTF-8" role="search">
  <svg width="25" height="25" viewBox="0 0 24 24" fill="none" stroke="#42647b" stroke-width="2.2" aria-hidden="true">
    <circle cx="10" cy="10" r="7.5"/><path d="m16 16 6 6" stroke-linecap="round"/>
  </svg>
  <input type="text" name="wd" aria-label="百度搜索" placeholder="输入关键词，用百度搜索" autofocus required
         autocomplete="off" spellcheck="false" enterkeyhint="search" maxlength="512">
  <button type="submit">搜索</button>
</form>
<nav aria-label="常用网站">
"""


def render(bookmarks) -> str:
    """Render up to six approved favourites, without embedding any page state in JS."""
    digest = b64encode(sha256(_KEYS.encode()).digest()).decode("ascii")
    parts = [_PAGE.replace("KEY_HASH", digest)]
    for name, url, art in _SITES:
        parts.append(f'<a href="{url}"><svg viewBox="0 0 64 64" aria-hidden="true">{art}</svg>{name}</a>')
    parts.append("</nav>")
    saved = []
    for title, url in bookmarks:
        try:
            target = urlsplit(url)
            if target.scheme not in ("https", "http") or not target.hostname or target.username is not None:
                continue
        except ValueError:
            continue
        title = title.strip() or target.hostname
        saved.append(f'<a href="{escape(url, quote=True)}"><span dir="auto">{escape(title)}</span></a>')
        if len(saved) == 6:
            break
    if saved:
        parts.extend(['<h2>我的收藏</h2><nav class="saved" aria-label="我的收藏">', *saved, "</nav>"])
    parts.append(f"</main><script>{_KEYS}</script></body></html>")
    return "".join(parts)
