"""Assemble recorded console frames into a GIF for the README.

    solver/.venv/bin/python scripts/make_gif.py docs/media/frames docs/img/demo.gif
"""

import sys
from pathlib import Path

from PIL import Image

frames_dir, out = Path(sys.argv[1]), Path(sys.argv[2])
width = int(sys.argv[3]) if len(sys.argv) > 3 else 960

frames = []
for path in sorted(frames_dir.glob("*.png")):
    image = Image.open(path).convert("RGB")
    height = round(image.height * width / image.width)
    frames.append(image.resize((width, height), Image.LANCZOS))
if not frames:
    sys.exit(f"no frames in {frames_dir}")

# One shared palette keeps the dark background from flickering between frames.
palette = frames[len(frames) // 2].quantize(colors=128, method=Image.Quantize.MEDIANCUT)
quantised = [f.quantize(palette=palette, dither=Image.Dither.NONE) for f in frames]
quantised[0].save(out, save_all=True, append_images=quantised[1:], duration=200, loop=0, optimize=True)
print(f"{out}: {len(frames)} frames, {out.stat().st_size / 1e6:.1f} MB")
