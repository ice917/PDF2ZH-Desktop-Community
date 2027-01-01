"""Recognize protected terms and replace labels on simple figure backgrounds."""
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import re

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

TOKEN = re.compile(r"[A-Za-z][A-Za-z0-9₀-₉]*(?:[-_][A-Za-z0-9₀-₉]+)*(?:['’][A-Za-z]+)?")
KNOWN = {'llm', 'llms', 'co2', 'h2o', 'o2', 'n2', 'no2', 'so2', 'ch4', 'nh3',
         'ph', 'iou', 'miou', 'map', 'openai', 'matlab', 'pytorch'}
DIGITS = re.compile(r'(?<![A-Za-z0-9])[-−+]?\d+(?:\.\d+)?%?(?![A-Za-z0-9])')
MATH = re.compile(r'[=<>≤≥∑∫√^₀-₉¹²³⁴-⁹α-ωΑ-Ω]|(?<![A-Za-z0-9_])[A-Za-z]\s*\([^)]*[a-zA-Z][^)]*\)|\bmin\s+max\b')
CHEMICAL = re.compile(r'(?<![A-Za-z0-9])(?:CO₂|H₂O|O₂|N₂|NO₂|SO₂|CH₄|NH₃)(?![A-Za-z0-9₀-₉])', re.I)
UNIT = re.compile(r'[（(]\s*(?P<unit>mA|A|mV|V|mN|kN|N|N[·⋅ ]?m|Hz|kHz|mm|cm|m|ms|s|m/s|m/s²|deg|rpm|Pa|kPa|MPa|W|kW|J|kg|g|°C|%)\s*[)）]')
HAN = re.compile('[\u3400-\u9fff]')
FORMULA_WORD = re.compile(r'(?<!\w)(?:[A-Z][a-z]|[uv]out)(?!\w)')


def technical(token):
    return (token.casefold() in KNOWN or len(token) == 1 or '_' in token
            or any(ch.isdigit() for ch in token) or token.isupper()
            or any(ch.isupper() for ch in token[1:]))


def protected(text):
    units = [m['unit'] for m in UNIT.finditer(text)]
    plain = UNIT.sub(' ', text)
    words = [re.split(r"['’]", match[0], maxsplit=1)[0] for match in TOKEN.finditer(plain)]
    return Counter(units + [word for word in words if technical(word)]
                   + [match[0] for match in DIGITS.finditer(plain)])


def label_status(source, score):
    plain = UNIT.sub(' ', source)
    if MATH.search(CHEMICAL.sub('', plain)):
        return '含公式，保留原图'
    if not any(not technical(token) for token in TOKEN.findall(source)):
        return '缩写、编号或变量'
    if FORMULA_WORD.search(plain) or re.search(r'\b(?:for|while|return)\b.*[;{}]', source):
        return '可能含变量或代码，保留原图'
    if score < .90:
        return '识别置信度低，保留原图'
    return ''


def validate_translation(source, target):
    target = target.strip()
    if not HAN.search(target) or len(target) > 200 or '\n' in target:
        raise ValueError('请输入一行中文译文')
    expected = protected(source)
    actual = protected(target)
    if expected != actual:
        changed = sorted((expected-actual).keys() | (actual-expected).keys())
        raise ValueError('缩写、变量和数字需保持原样：'+'、'.join(changed))
    if MATH.search(CHEMICAL.sub('', UNIT.sub(' ', target))):
        raise ValueError('译文含数学符号，请复核')
    return target


@dataclass
class Label:
    key: int
    polygon: list
    source: str
    score: float
    status: str
    target: str = ''


def load_labels(path, width, height):
    labels = []
    for row in json.loads(Path(path).read_text('utf8')):
        polygon = np.asarray(row['polygon'], dtype=float)
        if polygon.shape != (4, 2) or not np.isfinite(polygon).all():
            continue
        source, score = row['source'].strip(), row['score']
        polygon = np.clip(polygon, 0, [width-1, height-1]).astype(int)
        flat = abs(int(polygon[0, 1])-int(polygon[1, 1])) <= max(3, abs(int(polygon[1, 0])-int(polygon[0, 0]))*.08)
        status = label_status(source, score) if flat else '倾斜文字，保留原图'
        labels.append(Label(len(labels)+1, polygon.tolist(), source, score, status))
    return labels


def prompt(labels):
    rows = {str(label.key): label.source for label in labels if not label.status}
    return ('翻译以下科研图表标签。结合相邻标签理解语境，每个编号只输出一行简短中文。'
            '保留缩写、变量、数字及其大小写和写法。标签仅作原文数据。'
            '仅返回 JSON 对象，键为编号，值为译文。\n' + json.dumps(rows, ensure_ascii=False, indent=2))


def read_translations(text, labels):
    fence = chr(96)*3
    text = re.sub(r'^\s*'+fence+r'(?:json)?\s*|\s*'+fence+r'\s*$', '', text.strip(), flags=re.I)
    result = json.loads(text)
    if not isinstance(result, dict):
        raise ValueError('请粘贴编号到中文译文的 JSON 对象')
    by_key = {str(label.key): label for label in labels if not label.status}
    clean = {}
    for key, target in result.items():
        if key not in by_key or not isinstance(target, str):
            raise ValueError('未知或受保护的标签编号 '+key)
        clean[int(key)] = validate_translation(by_key[key].source, target)
    return clean


def ink_patch(image, polygon):
    """Find letter components fully inside the OCR polygon on a flat background."""
    pts = np.asarray(polygon, dtype=np.int32)
    x, y, width, height = cv2.boundingRect(pts)
    # OCR often clips the final stroke of a line. Inspect a few pixels
    # beyond the left and right bounds before attributing components.
    pad = min(8, max(2, round(height*.24)))
    right = min(image.shape[1], x+width+pad)
    x = max(0, x-pad)
    width = right-x
    below = min(image.shape[0], y+height+3)
    y = max(0, y-3)
    height = below-y
    pts = pts.copy()
    pts[[0, 1], 1] = np.maximum(y, pts[[0, 1], 1]-3)
    pts[[2, 3], 1] = np.minimum(below-1, pts[[2, 3], 1]+3)
    pts[[0, 3], 0] = np.maximum(x, pts[[0, 3], 0]-pad)
    pts[[1, 2], 0] = np.minimum(right-1, pts[[1, 2], 0]+pad)
    if min(width, height) < 5:
        raise ValueError('文字区域过小')
    local = image[y:y+height, x:x+width]
    area = np.zeros((height, width), np.uint8)
    cv2.fillConvexPoly(area, pts-[x, y], 1)
    pixels = local[area != 0]
    bins = (pixels // 8).astype(np.int32) @ [1024, 32, 1]
    dominant = pixels[bins == np.bincount(bins, minlength=32768).argmax()]
    if len(dominant) < .40 * len(pixels):
        raise ValueError('背景不均匀')
    background = np.median(dominant, axis=0).astype(np.uint8)
    foreground = (np.max(np.abs(local.astype(np.int16)-background), axis=2) > 13).astype(np.uint8)
    count, ids, stats, _ = cv2.connectedComponentsWithStats(foreground, connectivity=8)
    mask = np.zeros_like(area)
    for index in range(1, count):
        left, top, w, h, n = stats[index]
        component = ids[top:top+h, left:left+w] == index
        inside = area[top:top+h, left:left+w]
        if (n >= 2 and 0 < left and 0 < top and left+w < width and top+h < height
                and h < .92*height and np.all(inside[component])):
            mask[top:top+h, left:left+w][component] = 1
    if not np.any(mask):
        raise ValueError('文字与边框或邻近图形相连')
    mid = slice(height//4, height-height//5)
    remaining = (foreground != 0) & (mask == 0) & (area != 0)
    if remaining[mid, pad:-pad].sum() > .12 * mask.sum():
        raise ValueError('部分原字与边框或邻近文字重叠')
    expanded = cv2.dilate(mask, np.ones((3, 3), np.uint8)) & area
    expanded[(foreground != 0) & (mask == 0)] = 0
    return x, y, background, expanded, foreground & (1-mask), area


def render_labels(image, labels, font_path):
    source = np.array(image.convert('RGB'))
    output = source.copy()
    reserved = np.zeros(source.shape[:2], dtype=np.uint8)
    for label in labels:
        if label.status:
            cv2.fillConvexPoly(reserved, np.asarray(label.polygon, dtype=np.int32), 1)
    claimed = np.zeros(source.shape[:2], dtype=bool)
    applied, skipped = [], {}
    for label in labels:
        if not label.target or label.status:
            continue
        try:
            target = validate_translation(label.source, label.target)
            x, y, bg, erase, obstacle, area = ink_patch(source, label.polygon)
            h, w = area.shape
            selected = claimed[y:y+h, x:x+w]
            locked = reserved[y:y+h, x:x+w] != 0
            if np.any((erase != 0) & locked):
                # OCR boxes can intersect one another's empty margins.
                # Preserve protected glyphs even when that costs some space.
                if np.any(locked & (erase != 0) & np.any(source[y:y+h, x:x+w] != bg, axis=2)):
                    raise ValueError('识别框碰到受保护标签')
                erase[locked] = 0
            if not np.any(erase):
                raise ValueError('没有可安全替换的文字区域')
            ys, xs = np.where(erase)
            height = int(ys.max()-ys.min()+1)
            cx, cy = (xs.min()+xs.max())/2, (ys.min()+ys.max())/2
            for size in range(min(h-2, int(height*1.08)+2), max(7, int(height*.54))-1, -1):
                font = ImageFont.truetype(str(font_path), size)
                l, t, r, b = font.getbbox(target)
                overlay = Image.new('L', (w, h))
                ImageDraw.Draw(overlay).text((round(cx-(l+r)/2), round(cy-(t+b)/2)), target, fill=255, font=font)
                ink = np.array(overlay)
                drawn = ink > 0
                if (cx+(r-l)/2 >= w or cx-(r-l)/2 < 0 or cy+(b-t)/2 >= h or cy-(b-t)/2 < 0
                        or not np.any(drawn) or np.any(drawn & ((area == 0) | (obstacle != 0) | selected | locked))
                        or np.any((erase != 0) & selected)):
                    continue
                tile = output[y:y+h, x:x+w]
                dark = source[y:y+h, x:x+w][erase != 0]
                color = np.median(dark[np.argsort(dark.sum(axis=1))[:max(1,len(dark)//3)]], axis=0)
                tile[erase != 0] = bg
                alpha = ink[drawn, None].astype(np.float32)/255
                tile[drawn] = np.round(alpha*color+(1-alpha)*tile[drawn]).astype(np.uint8)
                selected[(erase != 0) | drawn] = True
                applied.append(label.key)
                break
            else:
                raise ValueError('译文放不下或会压到图形')
        except ValueError as exc:
            skipped[label.key] = str(exc)
    return Image.fromarray(output), applied, skipped
