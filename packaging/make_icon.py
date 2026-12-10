"""Иконка PhotoPack: синий квадрат, две «фотографии» стопкой. Запуск: python packaging/make_icon.py"""
from pathlib import Path

from PIL import Image, ImageDraw

S = 1024
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
d = ImageDraw.Draw(img)
d.rounded_rectangle((40, 40, S - 40, S - 40), radius=210, fill=(47, 111, 237, 255))

# задняя карточка — повёрнутая, полупрозрачная
back = Image.new("RGBA", (S, S), (0, 0, 0, 0))
ImageDraw.Draw(back).rounded_rectangle((260, 250, 800, 690), radius=56, fill=(255, 255, 255, 120))
img.alpha_composite(back.rotate(12, resample=Image.BICUBIC, center=(530, 470)))

# передняя карточка с «горами» и «солнцем»
d.rounded_rectangle((210, 340, 790, 820), radius=60, fill=(255, 255, 255, 255))
d.polygon([(270, 760), (430, 540), (540, 680), (610, 600), (730, 760)], fill=(47, 111, 237, 255))
d.ellipse((600, 410, 690, 500), fill=(255, 183, 77, 255))

out = Path(__file__).resolve().parent.parent / "photopack" / "icon.ico"
img.save(out, sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
img.resize((256, 256), Image.LANCZOS).save(Path(__file__).resolve().parent / "icon.png")
print(out)
