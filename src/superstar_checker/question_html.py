"""把结构化题目写为一个可离线阅读、打印的 HTML 文件。"""

import base64
from html import escape

from .session_store import STORE_DIR
from .export_files import export_path
from .question_content import labeled_choices
from .question_tables import table_html

EXPORT_DIR = STORE_DIR / "exports"
_STYLE = """
* { box-sizing: border-box }
body { margin: auto; max-width: 48rem; padding: 2rem 1.25rem; color: #213142;
       background: white; font: 1rem/1.8 "Microsoft YaHei", sans-serif; overflow-wrap: anywhere }
header { border-bottom: 2px solid #334a5a; padding-bottom: .75rem }
h1 { margin: 0; font: bold 1.85rem/1.4 "STIX Two Text", "SimSun", serif }
header p { margin: .3rem 0 0; color: #506275 }
article { border-bottom: 1px solid #d2d9df; padding: 1.1rem 0 }
h2 { font-size: 1rem; margin: 0 0 .45rem; break-after: avoid }
.stem, .option { margin: .3rem 0 }
.option { padding-left: 1.25rem }
table { border-collapse: collapse; margin: .6rem 0; max-width: 100% }
th, td { border: 1px solid #83919c; padding: .2rem .6rem; text-align: start }
th { background: #edf2f5 }
img { max-width: 100%; max-height: 19rem; width: auto; height: auto; vertical-align: middle }
.missing { color: #723c24 }
.blank { margin: .4rem 0 0; color: #536272 }
.line { display: inline-block; width: min(65%, 22rem); border-bottom: 1px solid currentColor }
@page { size: A4; margin: 16mm 18mm }
@media print { body { max-width: none; padding: 0; font-size: 11pt }
               .option, .blank, math, img { break-inside: avoid } }
"""


def write_html(title, questions, images, filename=""):
    path = export_path(EXPORT_DIR, title, "html", filename)
    missing = 0
    # 重复出现的同一张图也会占文件空间，单独限制实际嵌入的 PNG 总量。
    remaining = 32 * 1024 * 1024

    def render(parts):
        nonlocal missing, remaining
        for part in parts:
            if isinstance(part, str):
                yield escape(part)
            elif "rows" in part:
                yield table_html(part, lambda cell: "".join(render(cell)))
            elif "mathml" in part:
                # 解析器按 MathML 标签白名单生成，已转义所有文本。
                yield part["mathml"]
            else:
                alt = escape(part["alt"] or "题图", quote=True)
                data = images.get(part["url"]) if part["url"] and remaining else None
                if data and len(data) <= remaining:
                    remaining -= len(data)
                    png = base64.b64encode(data).decode("ascii")
                    yield f'<img alt="{alt}" src="data:image/png;base64,{png}">'
                else:
                    missing += 1
                    yield f'<span class="missing">[{alt} · 图片未能嵌入]</span>'

    with path.open("x", encoding="utf-8") as out:
        try:
            out.write('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                      '<meta name="viewport" content="width=device-width, initial-scale=1">'
                      '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
                      'img-src data:; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">')
            out.write(f'<title>{escape(title)}</title><style>{_STYLE}</style></head><body><main>'
                      f'<header><h1>{escape(title)}</h1><p>共 {len(questions)} 题</p></header>')
            for question in questions:
                blanks = question["blank_count"]
                label = escape(question["type_name"])
                spaces = f" · {blanks} 空" if blanks else ""
                out.write(f'<article><h2>第 {question["number"]} 题 · {label}{spaces}</h2><div class="stem">')
                out.writelines(render(question["stem"]))
                out.write("</div>")
                for label, option, _ in labeled_choices(question):
                    out.write(f'<div class="option">{escape(label)}. ')
                    out.writelines(render(option))
                    out.write("</div>")
                for i in range(1, blanks + 1):
                    out.write(f'<p class="blank">第 {i} 空　<span class="line"></span></p>')
                out.write("</article>")
            out.write("</main></body></html>")
        except BaseException:
            out.close()
            path.unlink(missing_ok=True)
            raise
    return path, missing
