"""在本机排版受限 TeX；不运行 TeX 引擎、不访问外部文件。"""

import io
import re
import warnings
from threading import Lock

from PIL import Image, ImageOps

from .client import ChaoxingError

_RENDER_LOCK = Lock()  # MathText 的解析器和 rcParams 在同一进程内共享。
_ALIASES = {'ge': r'\geq', 'le': r'\leq', 'ne': r'\neq', 'tfrac': r'\frac', 'displaystyle': ''}
_GRID = re.compile(r'(.*?)\\begin\{(cases|aligned|matrix|pmatrix|bmatrix|vmatrix)\}(.+?)\\end\{\2\}(.*)')
_BRACKETS = {'cases': (r'\{', ''), 'pmatrix': ('(', ')'), 'bmatrix': ('[', ']'), 'vmatrix': ('|', '|')}


def _check_size(width, height):
    if not (0 < width <= 2400 and 0 < height <= 800):
        raise ValueError


def _cell(expr, params):
    """先限出版面再光栅化，返回墨迹蒙版和基线位置。"""
    from matplotlib.mathtext import MathTextParser

    text = '$' + expr + '$'
    box = MathTextParser('path').parse(text, **params)
    _check_size(box.width, box.height)
    parsed = MathTextParser('agg').parse(text, **params)
    height, width = memoryview(parsed.image).shape
    mask = Image.frombytes('L', (width, height), bytes(parsed.image))
    if not mask.getbbox():
        raise ValueError
    return mask, round(parsed.height - parsed.depth)


def _grid(match, params):
    """MathText 没有数组环境。只拼单层、规则的行列；原生卡片仍保存完整 TeX。"""
    prefix, env, content, suffix = match.groups()
    lines = content.split(r'\\')
    if any(r'\&' in line for line in lines):
        raise ValueError
    rows = [[value.strip() for value in line.split('&')] for line in lines]
    cols = len(rows[0])
    # aligned 中常把后续等号接到右列，如 x&=a+b\\&=c。其他空格子容易掩盖漏写的内容。
    allow_indent = env == 'aligned' and cols == 2
    if (len(rows) > 8 or cols > (2 if env in ('cases', 'aligned') else 8) or len(rows) * cols > 32
            or any(len(row) != cols or not all(row[1:] if allow_indent else row) for row in rows)
            or any(x in content for x in (r'\begin', r'\end'))):
        raise ValueError
    empty = (Image.new('L', (1, 1)), 0)
    cells = [[_cell(value, params) if value else empty for value in row] for row in rows]
    widths = [max(img.width for img, _ in col) for col in zip(*cells)]
    baselines = [max(y for _, y in row) for row in cells]
    heights = [top + max(img.height - y for img, y in row) for top, row in zip(baselines, cells)]
    gap = 1 if env == 'aligned' else 32
    width, height = sum(widths) + (cols - 1) * gap, sum(heights) + (len(rows) - 1) * 10
    _check_size(width, height)
    table = Image.new('L', (width, height))
    y = 0
    for row, top, size in zip(cells, baselines, heights):
        x = 0
        for col, ((img, baseline), span) in enumerate(zip(row, widths)):
            free = span - img.width
            offset = free if allow_indent and col == 0 else 0
            if env.endswith('matrix'):
                offset = free // 2
            table.paste(img, (x + offset, y + top - baseline))
            x += span + gap
        y += size + 10

    def bracket(symbol):
        mask, _ = _cell(symbol, params)
        mask = mask.crop(mask.getbbox())
        return mask.resize((mask.width, height), Image.Resampling.LANCZOS)

    left, right = _BRACKETS.get(env, ('', ''))
    pieces = [table]
    if left:
        pieces.insert(0, bracket(left))
    if right:
        pieces.append(bracket(right))
    if prefix.strip():
        pieces.insert(0, _cell(prefix.strip(), params)[0])
    if suffix.strip():
        pieces.append(_cell(suffix.strip(), params)[0])
    width = sum(p.width for p in pieces) + 6 * (len(pieces) - 1)
    height = max(p.height for p in pieces)
    _check_size(width, height)
    result = Image.new('L', (width, height))
    x = 0
    for img in pieces:
        result.paste(img, (x, (height - img.height) // 2))
        x += img.width + 6
    return result


def formula_png(expr: str, *, inline=False) -> bytes:
    """题库保持原有 Word 插图尺寸；作答用两倍像素、透明背景的行内图。"""
    from matplotlib import rc_context
    from matplotlib.font_manager import FontProperties
    from matplotlib.mathtext import MathTextParser, math_to_image

    try:
        if (not 1 <= len(expr) <= 500 or not expr.isascii() or not expr.isprintable()
                or '$' in expr or expr.count('{') > 40 or re.search(r'\\(?:hspace|kern|rule|include|input)', expr)):
            raise ValueError
        with _RENDER_LOCK, rc_context({'text.usetex': False}), warnings.catch_warnings():
            warnings.simplefilter('error', UserWarning)
            buf = io.BytesIO()
            if inline:
                expr = re.sub(r'\\([a-zA-Z]+)', lambda m: _ALIASES.get(m[1], m[0]), expr)
                params = dict(dpi=144, prop=FontProperties(size=18, math_fontfamily='stix'))
                grid = _GRID.fullmatch(expr)
                mask = _grid(grid, params) if grid else _cell(expr, params)[0]
                mask = ImageOps.expand(mask, border=3)
                image = Image.new('RGBA', mask.size, 'black')
                image.putalpha(mask)
                image.save(buf, 'PNG')
            else:
                text = '$' + expr + '$'
                font = FontProperties(size=15)
                box = MathTextParser('path').parse(text, dpi=150, prop=font)
                _check_size(box.width, box.height)
                math_to_image(text, buf, prop=font, dpi=150, format='png')
            return buf.getvalue()
    except Exception:
        raise ChaoxingError('公式无法完整渲染，请简化 $$...$$ 中的 LaTeX 或换成内嵌 PNG。') from None
