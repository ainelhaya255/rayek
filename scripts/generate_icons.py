"""Generate PWA PNG icons from static/icon.svg (embedded PNG) — run after cloning.
Chrome installability needs PNG 192+512 (any) + maskable; SVG alone gives only a shortcut.
Usage: pip install pillow && python scripts/generate_icons.py"""
import base64, io, pathlib, re
from PIL import Image
root = pathlib.Path(__file__).resolve().parent.parent
svg = (root/"static/icon.svg").read_text()
b64 = re.search(r"data:image/png;base64,([A-Za-z0-9+/=]+)", svg).group(1)
src = Image.open(io.BytesIO(base64.b64decode(b64))).convert("RGB")
for name, size in [("icon-192.png",192),("icon-512.png",512),("apple-touch-icon.png",180),("favicon-32.png",32)]:
    src.resize((size,size), Image.LANCZOS).save(root/"static"/name)
mask = Image.new("RGB",(512,512),(5,8,32))
inner = src.resize((410,410), Image.LANCZOS); mask.paste(inner,(51,51))
mask.save(root/"static/icon-maskable-512.png")
print("icons generated")
