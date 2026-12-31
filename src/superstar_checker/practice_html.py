"""离线自测卷。题库内容只作为转义后的文本写入，不加载外部资源。"""

from html import escape
from secrets import token_urlsafe

_STYLE = """
*{box-sizing:border-box} :root{--ink:#142d30;--accent:#09685d;--line:#d4dfdc;--muted:#536b6a}
body{margin:0;background:#fafbf8;color:var(--ink);font:16px/1.7 system-ui,'Microsoft YaHei',sans-serif;overflow-wrap:anywhere}
main,footer>div{width:min(43rem,90%);margin:auto}header{padding:42px 0 24px;border-bottom:2px solid var(--ink)}
.kicker{display:flex;align-items:center;gap:9px;font-size:14px;font-weight:650;color:var(--accent)}
.kicker:before{content:'';width:21px;height:15px;border:solid currentColor;border-width:3px 0;background:linear-gradient(currentColor,currentColor) left center/68% 3px no-repeat}
h1{font-size:clamp(1.65rem,5vw,2.3rem);line-height:1.35;letter-spacing:.015em;margin:15px 0 9px}
p{margin:0}header p,.meta,small{color:var(--muted);font-size:14px}.meta{font-weight:600}.meta b{color:var(--accent);margin-right:14px;font:600 16px monospace}
article{padding:27px 0 31px;border-bottom:1px solid var(--line);scroll-margin:20px}
h2{font-size:18px;line-height:1.65;margin:9px 0 15px;font-weight:600;white-space:pre-wrap}
label{display:flex;align-items:baseline;gap:12px;padding:9px 13px;background:white;border:1px solid var(--line);border-radius:7px;margin:7px 0;cursor:pointer}
label:has(:checked){border-color:var(--accent);background:#e8f4ef}input{accent-color:var(--accent);margin:0}input:is([type=radio],[type=checkbox]){width:16px;height:16px;flex:none;transform:translateY(2px)}
label b{color:var(--accent)}input[type=text],textarea,button{font:inherit;color:inherit}input[type=text],textarea{width:100%;min-width:0;padding:10px 12px;border-radius:6px;border:1px solid #a8bab6;background:white;margin:4px 0}textarea{resize:vertical}
aside{border-left:3px solid var(--accent);margin-top:16px;padding:12px 16px;background:#e8f4ef;white-space:pre-wrap}aside[data-wrong]{background:#fff0e5;border-color:#ad491c}aside p{margin-top:6px}
footer{position:sticky;bottom:0;background:#fafbf8;border-top:1px solid var(--line)}footer>div{display:flex;gap:10px;align-items:center;justify-content:space-between;padding:15px 0}
button{border:0;background:var(--accent);color:white;cursor:pointer;padding:9px 21px;border-radius:7px;font-weight:600;flex:none}button:hover{background:#004f46}button.secondary{background:white;color:var(--accent);border:1px solid var(--accent)}button:disabled{cursor:default;opacity:.65}.mark{margin-top:10px}.actions{display:flex;gap:8px;align-items:center;flex-wrap:wrap;justify-content:flex-end}@media(max-width:600px){footer>div{flex-wrap:wrap}.actions{width:100%;justify-content:flex-end}}
#progress{font-size:14px;font-weight:600}progress:not([hidden]){display:block;width:min(40vw,230px);height:7px;margin-top:6px;accent-color:var(--accent)}
article:last-child{border:0}small{display:block;padding:0 0 22px} :focus-visible{outline:3px solid #4675c1;outline-offset:3px}
@media print{body{background:white}main{width:100%}footer{display:none}article{break-inside:avoid}}
"""

_SCRIPT = """
const cards = [...document.querySelectorAll('article')];
const progress = document.querySelector('#progress'), bar = document.querySelector('progress');
const action = document.querySelector('#grade');
const retry = document.querySelector('#retry'), showAll = document.querySelector('#show-all');
let round = cards;
function sync() {
  const count = round.filter(c => c.dataset.key ? c.querySelector(':checked') :
    [...c.querySelectorAll('textarea,input')].every(x=>x.value.trim())).length;
  progress.textContent = `本轮 ${round.length} 题 · 已答 ${count} / ${round.length} 题`;
  bar.max = round.length;
  bar.value = count;
}
function prepare() {
  cards.forEach(c=>delete c.dataset.retry);
  for (const card of round) {
    card.querySelector('aside').hidden = true;
    card.querySelectorAll('input,textarea').forEach(x=>{
      x.disabled=false;
      if (x.matches('input[type=text],textarea')) x.value=''; else x.checked=false;
    });
    const mark = card.querySelector('.mark');
    if (mark) { mark.hidden = true; mark.textContent = '加入重练'; }
  }
  bar.hidden=false;
  action.textContent='核对答案';
  retry.hidden=true;
  showAll.hidden = round.length === cards.length;
  sync();
}
function grade() {
  let right = 0, auto = 0;
  for (const card of round) {
    const feedback = card.querySelector('aside'), result = feedback.querySelector('strong');
    const key = card.dataset.key;
    if (key) {
      auto++;
      const answer = [...card.querySelectorAll(':checked')].map(x=>x.value).join('');
      const ok = answer === key;
      right += Number(ok);
      result.textContent = ok ? '正确' : answer ? '答错了' : '未作答';
      feedback.toggleAttribute('data-wrong', !ok);
      if (ok) delete card.dataset.retry; else card.dataset.retry = 'true';
    } else {
      const done = [...card.querySelectorAll('textarea,input')].every(x=>x.value.trim());
      result.textContent = done ? '请对照参考答案自评' : '未作答';
      feedback.toggleAttribute('data-wrong', !done);
      if (done) delete card.dataset.retry; else card.dataset.retry = 'true';
    }
    feedback.hidden = false;
    card.querySelectorAll('input,textarea').forEach(x=>x.disabled=true);
    const mark = card.querySelector('.mark');
    if (mark) {
      mark.hidden = false;
      mark.disabled = false;
      mark.textContent = card.dataset.retry ? '已加入重练' : '加入重练';
    }
  }
  const parts = auto ? [`答对 ${right} / ${auto} 题`] : [];
  if (auto < round.length) parts.push(`${round.length-auto} 题自评`);
  progress.textContent = `本轮 ${round.length} 题 · ${parts.join(' · ')}`;
  bar.hidden = true;
  action.textContent = '重新练习';
  retry.hidden = !round.some(c=>c.dataset.retry);
}
function startRetry() {
  const picked = cards.filter(c=>c.dataset.retry);
  if (!picked.length) return;
  round = picked;
  cards.forEach(c=>c.hidden = !picked.includes(c));
  prepare();
}
document.addEventListener('input', sync);
document.querySelectorAll('.mark').forEach(button=>button.addEventListener('click', ()=>{
  const card = button.closest('article');
  if (card.dataset.retry) { delete card.dataset.retry; button.textContent = '加入重练'; }
  else { card.dataset.retry = 'true'; button.textContent = '已加入重练'; }
  retry.hidden = !round.some(c=>c.dataset.retry);
}));
action.addEventListener('click', ()=>{
  if (bar.hidden) prepare(); else grade();
  window.scrollTo(0,0);
});
retry.addEventListener('click', ()=>{ startRetry(); window.scrollTo(0,0); });
showAll.addEventListener('click', ()=>{
  round = cards;
  cards.forEach(c=>c.hidden=false);
  prepare();
  window.scrollTo(0,0);
});
prepare();
"""


def _card(q, index):
    controls = []
    key = ""
    answer = q.answer
    if q.type in ("单选", "多选", "判断"):
        mode = "checkbox" if q.type == "多选" else "radio"
        options = q.choices or ["正确", "错误"]
        if q.type == "判断":
            key, answer = ("A", "正确") if answer == "true" else ("B", "错误")
        else:
            key = answer
        for letter, text in zip("ABCDEFGH", options):
            controls.append(f'<label><input type="{mode}" name="q{index}" value="{letter}">'
                            f'<b>{letter}</b><span>{escape(text)}</span></label>')
    elif q.type == "填空":
        for n in range(1, len(answer) + 1):
            controls.append(f'<input type="text" aria-label="第 {n} 空" placeholder="第 {n} 空">')
        answer = "\n".join(f"第 {n} 空：{text}" for n, text in enumerate(answer, 1))
    else:
        controls.append('<textarea rows="4" aria-label="简答" placeholder="写下你的思路"></textarea>')
    subjective = q.type in ("填空", "简答")
    mark = '<button class="mark" type="button" hidden>加入重练</button>' if subjective else ''
    manual = ' data-manual="true"' if subjective else ''
    return (f'<article data-key="{key}"{manual} aria-labelledby="t{index}">'
            f'<div class="meta"><b>{index:02d}</b>{q.type}题</div><h2 id="t{index}">{escape(q.stem)}</h2>'
            f'{"".join(controls)}{mark}<aside hidden><strong></strong><p>参考答案：{escape(answer)}</p>'
            f'<p>解析：{escape(q.explanation)}</p></aside></article>')


def render_quiz(quiz):
    nonce = token_urlsafe(24)
    title = escape(quiz.title)
    total = len(quiz.questions)
    cards = "".join(_card(q, i) for i, q in enumerate(quiz.questions, 1))
    return f'''<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'nonce-{nonce}'; script-src 'nonce-{nonce}'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style nonce="{nonce}">{_STYLE}</style></head><body>
<main><header><div class="kicker">离线自测　/　全卷共 {total} 题</div><h1>{title}</h1>
<p>选择、判断自动判分，填空和简答自行核对。关闭页面后不保留作答。</p></header>
<noscript>请在浏览器中启用 JavaScript 后核对答案。</noscript>{cards}
<small>AI 练习卷 · 答案仅供参考，遇到疑问请查阅教材。</small></main>
<footer><div><div><div id="progress" aria-live="polite"></div><progress aria-label="作答进度" max="{total}" value="0"></progress></div>
<div class="actions"><button id="retry" class="secondary" type="button" hidden>只练错题</button><button id="show-all" class="secondary" type="button" hidden>重置全部题目</button><button id="grade" type="button">核对答案</button></div></div></footer><script nonce="{nonce}">{_SCRIPT}</script></body></html>'''
