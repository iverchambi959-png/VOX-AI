import os
import math
from PIL import Image, ImageDraw, ImageFilter

OUT_DIR = "Assets"
os.makedirs(OUT_DIR, exist_ok=True)

def create_screw():
    size = 32
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx, cy = size // 2, size // 2
    d.ellipse([cx-10, cy-8, cx+10, cy+12], fill=(0, 0, 0, 180))
    for r in range(10, 0, -1):
        c = int(50 + (10 - r) * 14)
        d.ellipse([cx-r, cy-r, cx+r, cy+r], fill=(c, c+5, c+12, 255))
    d.line([cx-5, cy-5, cx+5, cy+5], fill=(20, 24, 30, 255), width=2)
    d.line([cx-5, cy+5, cx+5, cy-5], fill=(20, 24, 30, 255), width=2)
    d.arc([cx-9, cy-9, cx+9, cy+9], 200, 340, fill=(255, 255, 255, 130), width=1)
    img.save(f"{OUT_DIR}/screw_hex.png")

def create_needle():
    w, h = 24, 90
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    cx = w // 2
    d.polygon([(cx+2, 10), (cx+4, h-15), (cx, h-15)], fill=(0, 0, 0, 110))
    d.polygon([(cx, 8), (cx+2, h-16), (cx-2, h-16)], fill=(230, 25, 35, 255))
    d.ellipse([cx-6, h-22, cx+6, h-10], fill=(45, 52, 62, 255), outline=(180, 190, 200, 255))
    img.save(f"{OUT_DIR}/vu_needle.png")

def create_glass(name, w, h):
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    poly = [(0, 0), (int(w*0.55), 0), (int(w*0.25), h), (0, h)]
    d.polygon(poly, fill=(255, 255, 255, 18))
    d.rounded_rectangle([1, 1, w-2, h-2], radius=6, outline=(255, 255, 255, 45), width=1)
    d.line([4, 2, w-4, 2], fill=(0, 0, 0, 140), width=3)
    img.save(f"{OUT_DIR}/{name}.png")

def create_led(name, color_rgb):
    size = 32
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    cx, cy = size // 2, size // 2
    glow = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    gd = ImageDraw.Draw(glow)
    gd.ellipse([cx-10, cy-10, cx+10, cy+10], fill=(*color_rgb, 180))
    glow = glow.filter(ImageFilter.GaussianBlur(4))
    img = Image.alpha_composite(img, glow)
    d = ImageDraw.Draw(img)
    d.ellipse([cx-4, cy-4, cx+4, cy+4], fill=(*color_rgb, 255))
    d.ellipse([cx-2, cy-2, cx+1, cy+1], fill=(255, 255, 255, 220))
    img.save(f"{OUT_DIR}/{name}.png")

def create_meter_seg(name, color_rgb):
    w, h = 14, 22
    img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle([2, 2, w-2, h-2], radius=2, fill=(*color_rgb, 240))
    d.rectangle([4, 4, w-4, h//2], fill=(255, 255, 255, 90))
    img.save(f"{OUT_DIR}/{name}.png")

def create_ai_button():
    w, h = 220, 64
    for state, alpha_glow in [("off", 50), ("on", 210)]:
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        glow = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        gd = ImageDraw.Draw(glow)
        gd.rounded_rectangle([8, 8, w-8, h-8], radius=10, fill=(0, 229, 255, alpha_glow))
        glow = glow.filter(ImageFilter.GaussianBlur(6))
        img = Image.alpha_composite(img, glow)
        d = ImageDraw.Draw(img)
        bg = (14, 65, 80, 255) if state == "off" else (0, 195, 225, 255)
        txt_col = (0, 229, 255, 255) if state == "off" else (10, 18, 26, 255)
        d.rounded_rectangle([10, 10, w-10, h-10], radius=8, fill=bg, outline=(0, 229, 255, 255), width=2)
        bars = [10, 22, 14, 26, 16, 10]
        for idx, bh in enumerate(bars):
            bx = 28 + idx * 6
            by = h // 2 - bh // 2
            d.rounded_rectangle([bx, by, bx+3, by+bh], radius=1, fill=txt_col)
        img.save(f"{OUT_DIR}/btn_ai_listen_{state}.png")

def create_toggle_switch():
    w, h = 36, 56
    for state, dy in [("up", -10), ("down", 10)]:
        img = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        cx, cy = w // 2, h // 2
        d.ellipse([cx-11, cy-11, cx+11, cy+11], fill=(55, 62, 72, 255), outline=(160, 170, 180, 255), width=2)
        d.line([cx, cy, cx, cy + dy*2], fill=(210, 220, 230, 255), width=6)
        d.ellipse([cx-5, cy + dy*2 - 5, cx+5, cy + dy*2 + 5], fill=(240, 245, 250, 255))
        img.save(f"{OUT_DIR}/switch_toggle_{state}.png")
        def create_knob_filmstrip(name, size, style="dark", frames=64):
    strip = Image.new("RGBA", (size, size * frames), (0, 0, 0, 0))
    start_ang = math.radians(-135)
    end_ang = math.radians(135)

    for f in range(frames):
        pos = f / (frames - 1)
        ang = start_ang + pos * (end_ang - start_ang)
        frame = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        d = ImageDraw.Draw(frame)
        cx, cy = size // 2, size // 2
        r = size // 2 - 4

        d.ellipse([cx-r+2, cy-r+5, cx+r+2, cy+r+5], fill=(0, 0, 0, 170))

        if style == "hero_cyan":
            d.arc([3, 3, size-3, size-3], 135, 135 + int(pos * 270), fill=(0, 229, 255, 255), width=4)
            body_col, cap_col, ptr_col = (28, 34, 44, 255), (42, 50, 64, 255), (0, 229, 255, 255)
        elif style == "silver":
            body_col, cap_col, ptr_col = (185, 195, 205, 255), (220, 228, 235, 255), (20, 25, 32, 255)
        else:
            body_col, cap_col, ptr_col = (32, 38, 48, 255), (48, 56, 68, 255), (0, 229, 255, 255)

        kr = r - 5
        d.ellipse([cx-kr, cy-kr, cx+kr, cy+kr], fill=body_col, outline=(90, 100, 115, 255), width=1)
        cr = int(kr * 0.76)
        d.ellipse([cx-cr, cy-cr, cx+cr, cy+cr], fill=cap_col)
        d.arc([cx-kr+1, cy-kr+1, cx+kr-1, cy+kr-1], 210, 330, fill=(255, 255, 255, 110), width=2)

        x1 = cx + math.sin(ang) * (cr * 0.35)
        y1 = cy - math.cos(ang) * (cr * 0.35)
        x2 = cx + math.sin(ang) * (kr - 2)
        y2 = cy - math.cos(ang) * (kr - 2)
        d.line([x1, y1, x2, y2], fill=ptr_col, width=max(2, size // 24))

        strip.paste(frame, (0, f * size))

    strip.save(f"{OUT_DIR}/{name}.png")

def create_chassis():
    w, h = 1140, 650
    img = Image.new("RGBA", (w, h), (18, 23, 31, 255))
    d = ImageDraw.Draw(img)
    for y in range(h):
        c = int(26 - (y / h) * 12)
        d.line([0, y, w, y], fill=(c, c+5, c+12, 255))

    for vx in range(280, 860, 14):
        d.rounded_rectangle([vx, 6, vx+8, 18], radius=2, fill=(8, 10, 14, 255))
        d.rounded_rectangle([vx, h-18, vx+8, h-6], radius=2, fill=(8, 10, 14, 255))

    d.rounded_rectangle([24, 42, w-24, 130], radius=8, fill=(22, 28, 38, 255), outline=(55, 65, 80, 255), width=1)
    d.rounded_rectangle([24, 140, w-24, 285], radius=8, fill=(14, 19, 26, 255), outline=(0, 180, 210, 90), width=1)

    panels = [
        (24, 312, 274, 480, (20, 26, 35, 255)),
        (282, 312, 410, 480, (24, 30, 40, 255)),
        (418, 312, 603, 480, (24, 30, 40, 255)),
        (611, 312, 703, 480, (24, 30, 40, 255)),
        (711, 312, 809, 480, (24, 30, 40, 255)),
        (817, 312, 985, 480, (195, 204, 212, 255)),
        (993, 312, 1116, 480, (24, 30, 40, 255)),
    ]
    for x1, y1, x2, y2, col in panels:
        d.rounded_rectangle([x1, y1, x2, y2], radius=6, fill=col, outline=(70, 80, 95, 255), width=1)

    par_panels = [
        (24, 508, 254, 602),
        (262, 508, 512, 602),
        (520, 508, 810, 602),
        (818, 508, 1116, 602),
    ]
    for x1, y1, x2, y2 in par_panels:
        d.rounded_rectangle([x1, y1, x2, y2], radius=6, fill=(22, 28, 38, 255), outline=(65, 75, 90, 255), width=1)

    img.save(f"{OUT_DIR}/chassis_base.png")

if name == "main":
    create_chassis()
    create_screw()
    create_needle()
    create_glass("glass_pitch", 840, 108)
    create_glass("glass_eq", 230, 126)
    create_glass("glass_preset", 200, 36)
    create_led("led_cyan_on", (0, 229, 255))
    create_led("led_amber_on", (255, 166, 43))
    create_meter_seg("seg_cyan", (0, 229, 255))
    create_meter_seg("seg_amber", (255, 166, 43))
    create_ai_button()
    create_toggle_switch()
    create_knob_filmstrip("knob_hero_cyan", 84, style="hero_cyan", frames=64)
    create_knob_filmstrip("knob_hero_dark", 84, style="dark", frames=64)
    create_knob_filmstrip("knob_silver_la2a", 60, style="silver", frames=64)
    create_knob_filmstrip("knob_rack_std", 56, style="dark", frames=64)
    create_knob_filmstrip("knob_mini_trim", 44, style="dark", frames=64)
    print("Todas las piezas PNG de VOX-AI generadas correctamente en Assets/")
