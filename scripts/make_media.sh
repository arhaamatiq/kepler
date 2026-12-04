#!/usr/bin/env bash
# Turn the recorded console session into the README's media: an MP4 of the
# whole run and a short GIF. ffmpeg comes from a throwaway Python environment.
set -euo pipefail
cd "$(dirname "$0")/.."

ffmpeg=$(uv run -q --no-project --python 3.12 --with imageio-ffmpeg \
  python -c "import imageio_ffmpeg; print(imageio_ffmpeg.get_ffmpeg_exe())")
media=docs/media

"$ffmpeg" -v error -y -i $media/demo.webm -c:v libx264 -preset slow -crf 26 -pix_fmt yuv420p \
  -movflags +faststart -an $media/demo.mp4
# The GIF covers the urgent request and the satellite loss.
"$ffmpeg" -v error -y -ss 10 -t 14 -i $media/demo.webm \
  -vf "fps=6,scale=960:-1:flags=lanczos,split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none" \
  docs/img/demo.gif
rm -f $media/demo.webm
cp $media/console.png docs/img/console.png
ls -la $media docs/img/demo.gif docs/img/console.png
