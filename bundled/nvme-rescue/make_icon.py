"""Draws the app icon: a life ring around an M.2 drive."""
from PIL import Image, ImageDraw
S = 1024
im = Image.new("RGBA", (S, S)); d = ImageDraw.Draw(im)
d.ellipse((30, 30, S-30, S-30), fill="#FFFFFF")
for a in (20, 110, 200, 290):
    d.pieslice((30, 30, S-30, S-30), a, a+50, fill="#E8541A")
d.ellipse((215, 215, S-215, S-215), fill="#0F2537")
chip = Image.new("RGBA", (S, S)); c = ImageDraw.Draw(chip)
c.rounded_rectangle((270, 415, 754, 609), 22, fill="#2E9E6B")
for x in (330, 480): c.rounded_rectangle((x, 455, x+120, 569), 10, fill="#14212B")
c.rounded_rectangle((632, 480, 692, 544), 8, fill="#14212B")
for y in range(432, 590, 24):
    if y not in (456,): c.rectangle((722, y, 754, y+13), fill="#F0C24B")
c.ellipse((252, 487, 302, 537), fill="#0F2537")
im.alpha_composite(chip.rotate(35, resample=Image.BICUBIC))
im.resize((256, 256), Image.LANCZOS).save("nvme-rescue.png"); im.resize((48, 48), Image.LANCZOS).save("nvme-rescue-48.png")
