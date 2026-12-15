#!/usr/bin/env bash
# Cross-build the standalone LGPL CLI on macOS using Zig 0.14.1. No runtime network protocols.
set -euo pipefail
cache=$(cd "$1" && pwd)
src="$cache/ffmpeg-9.1.tar.xz"
digest=1a4d394ae63d190a526cd052eb4415c156b5c5e2df37efab41a7de0b8fde2433
test "$(zig version)" = 0.14.1
echo "$digest  $src" | shasum -a 256 -c -
work=$(mktemp -d "$cache/media-build.XXXXXXXX")
tar -xf "$src" -C "$work"
cd "$work/ffmpeg-9.1"
if ! command -v llvm-nm >/dev/null; then
  export PATH="$(dirname "$(xcrun -f llvm-nm)"):$PATH"
fi
export SOURCE_DATE_EPOCH=1704067200
./configure --arch=x86_64 --target-os=mingw32 --enable-cross-compile \
  --cc="zig cc -target x86_64-windows-gnu" --cxx="zig c++ -target x86_64-windows-gnu" \
  --ar="zig ar" --ranlib="zig ranlib" --nm=llvm-nm --disable-stripping \
  --disable-doc --enable-debug=0 --disable-asm --disable-autodetect --disable-network --disable-devices --disable-hwaccels \
  --disable-ffplay --disable-ffprobe --disable-avdevice --disable-everything --enable-small \
  --enable-ffmpeg --enable-protocol=pipe --enable-decoder=h264 --enable-parser=h264 --enable-demuxer=h264 \
  --enable-muxer=mp4,mjpeg --enable-encoder=mjpeg --enable-bsf=extract_extradata --enable-filter=scale,format,null,fps \
  --extra-ldflags="-s"
make -j6 ffmpeg.exe
cp COPYING.LGPLv2.1 "$cache/FFmpeg-COPYING.txt"
cp ffmpeg.exe "$cache/ffmpeg.exe"
shasum -a 256 "$cache/ffmpeg.exe"
