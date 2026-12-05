#!/usr/bin/env bash
# Turn the recorded console session into the README's media: an MP4 of the
# whole run and a short animated WebP, a quarter the size of the same GIF.
# ffmpeg comes from a throwaway Python environment.
set -euo pipefail
cd "$(dirname "$0")/.."

ffmpeg=$(uv run -q --no-project --python 3.12 --with imageio-ffmpeg \
  python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())")
media=docs/media

# The first seconds are the page loading.
"$ffmpeg" -v error -y -ss 7 -i $media/demo.webm -c:v libx264 -preset slow -crf 26 -pix_fmt yuv420p \
  -movflags +faststart -an $media/demo.mp4
# The animation covers the urgent request and the satellite loss.
"$ffmpeg" -v error -y -ss 18.5 -t 15 -i $media/demo.webm \
  -vf "fps=8,scale=1100:-1:flags=lanczos" -c:v libwebp_anim -lossless 0 -q:v 65 \
  -compression_level 6 -loop 0 docs/img/demo.webp
rm -f $media/demo.webm
ls -la $media docs/img/demo.webp docs/img/console.png
