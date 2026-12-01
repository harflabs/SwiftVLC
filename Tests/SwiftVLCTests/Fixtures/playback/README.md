# Playback outcome fixtures

Original synthetic media generated for SwiftVLC; no third-party content.

`early-video-end.mp4` has 1 s of 64x36 video under 5 s of audio. After the
video track ends, the picture on screen is seconds older than the audio
position: pausing must not move the playback time back to it (patch 0066).

`inexact-sar.mp4` is 320x136 with a 817:816 sample aspect ratio. No whole
number of square pixels has exactly that display aspect ratio, so the extended
vmem output must accept the nearest pixel (patch 0067).

`anamorphic-dar.mkv` is 64x48 Matroska with a 3:2 sample aspect ratio. FFmpeg
stores its display size as the aspect ratio 2:1 (DisplayUnit 3), which the
demuxer must turn back into 3:2, not 2:3 (patch 0074).

`resolution-switch.ts` is one video-only MPEG-TS program that changes from
160x90 to 320x180 after 2 s. The decoder keeps its video output and restarts
the display in place, which must keep the playback rate (patch 0069).

Regenerate: `scripts/ci/make-playback-fixtures.sh` (needs FFmpeg with libx264;
set `FFMPEG` to pick a binary). The checked-in assets are bound by SHA256SUMS;
encoder versions can change bytes.
