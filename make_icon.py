from PIL import Image, ImageDraw
S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
# sfondo con gradiente verde GitHub -> blu
bg = Image.new("RGBA", (S, S))
px = bg.load()
for y in range(S):
    for x in range(S):
        t = (x + y) / (2 * S)
        px[x, y] = (int(35 + (31 - 35) * t), int(134 + (111 - 134) * t), int(54 + (235 - 54) * t), 255)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=230, fill=255)
img.paste(bg, (0, 0), mask)
d = ImageDraw.Draw(img)
w = 56
white = (255, 255, 255, 255)
# branch: linea principale + ramo
d.line((340, 250, 340, 774), fill=white, width=w)
d.line((340, 560, 340, 560), fill=white, width=w)
d.line((684, 330, 684, 400), fill=white, width=w)
d.line((684, 400, 340, 640), fill=white, width=w, joint="curve")
for cx, cy in ((340, 250), (340, 774), (684, 300)):
    r = 90
    d.ellipse((cx - r, cy - r, cx + r, cy + r), fill=white)
    r2 = 42
    d.ellipse((cx - r2, cy - r2, cx + r2, cy + r2), fill=(24, 100, 150, 255))
img = img.resize((256, 256), Image.LANCZOS)
img.save("assets/icon.png")
img.save("assets/icon.ico", sizes=[(256,256),(128,128),(64,64),(48,48),(32,32),(16,16)])
