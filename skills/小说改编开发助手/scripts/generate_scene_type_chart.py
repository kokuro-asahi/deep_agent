"""Generate an internal scene distribution preview from key_scenes.json."""
import argparse
from collections import Counter
import json
from pathlib import Path


DEFAULT_COLORS = {
    "甜蜜/高糖": "#E8A0BF",
    "虐心/催泪": "#6A7FA0",
    "燃/热血": "#D4763A",
    "爽/解气": "#5BA882",
    "震撼/反转": "#8B5A9E",
    "其他高光": "#AAAAAA",
}
FALLBACK_COLORS = ["#C4A572", "#7AA8A0", "#B07B6A", "#5D7A9E", "#8B9460"]


def _hex_rgb(hex_str: str) -> tuple[int, int, int]:
    h = hex_str.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _generate_with_pillow(data: dict, output_path: str) -> None:
    """High-DPI anti-aliased Pillow renderer when matplotlib is unavailable."""
    from PIL import Image, ImageDraw, ImageFont

    categories = data.get("categories") or []
    title = str(data.get("title") or "名场面分类统计")
    total = data.get("total", sum(int(c.get("count", 0)) for c in categories))
    if not categories:
        print("无分类数据，跳过图表生成")
        return

    w, h = 2200, 560
    img = Image.new("RGB", (w, h), (255, 255, 255))
    draw = ImageDraw.Draw(img)

    fonts = Path(__file__).resolve().parents[1] / "assets/fonts"
    fp_bold = str(fonts / "NotoSansSC-Bold.ttf")
    fp_reg = str(fonts / "NotoSansSC-Regular.ttf")
    f_title = ImageFont.truetype(fp_bold, 44)
    f_seg = ImageFont.truetype(fp_bold, 30)
    f_leg = ImageFont.truetype(fp_reg, 26)
    f_foot = ImageFont.truetype(fp_reg, 24)

    tb = draw.textbbox((0, 0), title, font=f_title)
    draw.text(((w - (tb[2] - tb[0])) / 2, 34), title, font=f_title, fill=(32, 50, 70))

    bar_x0, bar_x1 = 80, w - 80
    bar_w = bar_x1 - bar_x0
    bar_y0, bar_y1 = 130, 320
    sum_ratio = sum(float(c.get("ratio", 0)) for c in categories) or 100.0

    cursor = float(bar_x0)
    narrow = []
    for i, cat in enumerate(categories):
        raw_ratio = float(cat.get("ratio", 0))
        norm = (raw_ratio / sum_ratio) if sum_ratio > 0 else 0.0
        seg_w = norm * bar_w
        x0 = int(round(cursor))
        x1 = min(bar_x1, int(round(cursor + seg_w)))
        if i == len(categories) - 1:
            x1 = bar_x1
        name = str(cat.get("name", ""))
        count = int(cat.get("count", 0))
        hex_c = DEFAULT_COLORS.get(name) or FALLBACK_COLORS[i % len(FALLBACK_COLORS)]
        rgb = _hex_rgb(hex_c)
        if x1 - x0 > 6:
            draw.rounded_rectangle([x0 + 3, bar_y0, x1 - 3, bar_y1], radius=16, fill=rgb)
        if norm * 100.0 >= 9.0 and (x1 - x0) >= 165:
            line1 = name
            line2 = f"{count}个 · {raw_ratio:.0f}%"
            b1 = draw.textbbox((0, 0), line1, font=f_seg)
            b2 = draw.textbbox((0, 0), line2, font=f_leg)
            cx = (x0 + x1) / 2
            cy = (bar_y0 + bar_y1) / 2
            draw.text((cx - (b1[2] - b1[0]) / 2, cy - 36), line1, font=f_seg, fill=(255, 255, 255))
            draw.text((cx - (b2[2] - b2[0]) / 2, cy + 6), line2, font=f_leg, fill=(255, 255, 255))
        else:
            narrow.append((name, count, raw_ratio, rgb))
        cursor += norm * bar_w

    if narrow:
        lx, ly = bar_x0, 368
        for name, count, ratio, rgb in narrow:
            draw.rounded_rectangle([lx, ly, lx + 34, ly + 30], radius=7, fill=rgb)
            txt = f"{name} {count}个·{ratio:.0f}%"
            draw.text((lx + 44, ly - 1), txt, font=f_leg, fill=(44, 62, 80))
            bb = draw.textbbox((0, 0), txt, font=f_leg)
            lx += 44 + (bb[2] - bb[0]) + 42

    foot = f"共 {total} 个原著名场面"
    fb = draw.textbbox((0, 0), foot, font=f_foot)
    draw.text(((w - (fb[2] - fb[0])) / 2, h - 56), foot, font=f_foot, fill=(130, 142, 155))

    final = img.resize((1600, 408), Image.LANCZOS)
    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    final.save(output_path, "PNG")
    print(f"图已保存（Pillow 高清渲染）: {output_path}")



def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.suffix.lower() != ".png":
        parser.error("输出文件应为 PNG")
    scenes = json.loads(args.source.read_text(encoding="utf-8"))["scenes"]
    counts = Counter(scene["emotion_type"] for scene in scenes)
    categories = [{"name": name, "count": count, "ratio": 100 * count / len(scenes)}
                  for name, count in counts.most_common()]
    _generate_with_pillow({"categories": categories}, str(args.output))


if __name__ == "__main__":
    main()
