#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
DEFAULT_OUTPUT="$REPO_ROOT/assets/demo.gif"
MAX_BYTES=$((8 * 1024 * 1024))

INPUT_VIDEO=""
OUTPUT_GIF="$DEFAULT_OUTPUT"
START_TIME=""
DURATION=""
FPS=14
WIDTH=900
RECORD_SECONDS=12

usage() {
    cat <<'EOF'
Usage: ./scripts/make_demo_gif.sh [OPTIONS] [input_video.mp4]

Converts a screen recording or launch video into a lightweight, dark-theme-friendly
README GIF (assets/demo.gif) strictly under 8 MB using two-pass ffmpeg palettegen.
If no input video is provided, guides or records a live Ubuntu desktop clip.

Options:
  --start SECONDS      Trim leading dead time (passed to ffmpeg -ss)
  --duration SECONDS   Limit output clip duration (passed to ffmpeg -t)
  --fps N              Frame rate between 12 and 15 (default: 14)
  --width PX           Output width in pixels (default: 900)
  --output PATH        Output GIF path (default: assets/demo.gif)
  --record-sec N       Seconds to record when capturing live desktop (default: 12)
  -h, --help           Show this help message and exit

Examples:
  ./scripts/make_demo_gif.sh demo.mp4
  ./scripts/make_demo_gif.sh --start 1.5 --duration 12 raw_capture.mp4
  ./scripts/make_demo_gif.sh --record-sec 15
EOF
}

while [[ $# -gt 0 ]]; do
    case "$1" in
        -h|--help)
            usage
            exit 0
            ;;
        --start)
            START_TIME="${2:?Missing value for --start}"
            shift 2
            ;;
        --duration)
            DURATION="${2:?Missing value for --duration}"
            shift 2
            ;;
        --fps)
            FPS="${2:?Missing value for --fps}"
            shift 2
            ;;
        --width)
            WIDTH="${2:?Missing value for --width}"
            shift 2
            ;;
        --output)
            OUTPUT_GIF="${2:?Missing value for --output}"
            shift 2
            ;;
        --record-sec)
            RECORD_SECONDS="${2:?Missing value for --record-sec}"
            shift 2
            ;;
        -*)
            echo "Error: Unknown option '$1'" >&2
            usage >&2
            exit 1
            ;;
        *)
            if [[ -z "$INPUT_VIDEO" ]]; then
                INPUT_VIDEO="$1"
            else
                echo "Error: Unexpected extra argument '$1'" >&2
                exit 1
            fi
            shift
            ;;
    esac
done

if ! command -v ffmpeg >/dev/null 2>&1; then
    echo "Error: 'ffmpeg' is required but not installed. Install with: sudo apt install ffmpeg" >&2
    exit 1
fi

TEMP_DIR="$(mktemp -d /tmp/superinstall-gif.XXXXXX)"
PALETTE_PNG="$TEMP_DIR/palette.png"
RAW_RECORDING=""

cleanup() {
    rm -rf "$TEMP_DIR"
    if [[ -n "$RAW_RECORDING" && -f "$RAW_RECORDING" ]]; then
        rm -f "$RAW_RECORDING"
    fi
}
trap cleanup EXIT

if [[ -z "$INPUT_VIDEO" ]]; then
    RAW_RECORDING="$TEMP_DIR/demo.mp4"
    echo "No input video provided. Preparing to record a ${RECORD_SECONDS}s SuperInstall demo..."
    echo "Flow to demonstrate: drag-and-drop .tar.gz -> confirm binary -> Ubuntu menu -> 1-click uninstall."

    if [[ -n "${WAYLAND_DISPLAY:-}" ]] && command -v wf-recorder >/dev/null 2>&1; then
        echo "Recording Wayland session for ${RECORD_SECONDS}s via wf-recorder..."
        timeout "${RECORD_SECONDS}s" wf-recorder -f "$RAW_RECORDING" || true
    elif [[ -n "${DISPLAY:-}" ]]; then
        RES="$(xdpyinfo 2>/dev/null | awk '/dimensions:/ {print $2; exit}' || true)"
        RES="${RES:-1920x1080}"
        echo "Recording X11 display (${DISPLAY}, ${RES}) for ${RECORD_SECONDS}s via ffmpeg x11grab..."
        ffmpeg -y -f x11grab -framerate 15 -video_size "$RES" -i "${DISPLAY}" -t "$RECORD_SECONDS" \
            -c:v libx264 -preset ultrafast -pix_fmt yuv420p "$RAW_RECORDING" >/dev/null 2>&1 || true
    fi

    if [[ ! -s "$RAW_RECORDING" ]]; then
        echo "Error: Could not capture screen automatically." >&2
        echo "Please record a 10-15s clip (e.g. Ubuntu Screenshot/OBS) and run:" >&2
        echo "  ./scripts/make_demo_gif.sh /path/to/recording.mp4" >&2
        exit 1
    fi
    INPUT_VIDEO="$RAW_RECORDING"
fi

if [[ ! -f "$INPUT_VIDEO" ]]; then
    echo "Error: Input video not found: $INPUT_VIDEO" >&2
    exit 1
fi

mkdir -p "$(dirname "$OUTPUT_GIF")"

TRIM_ARGS=()
if [[ -n "$START_TIME" ]]; then
    TRIM_ARGS+=(-ss "$START_TIME")
fi
if [[ -n "$DURATION" ]]; then
    TRIM_ARGS+=(-t "$DURATION")
fi

encode_gif() {
    local target_fps="$1"
    local target_width="$2"
    local vf_base="fps=${target_fps},scale=${target_width}:-1:flags=lanczos"

    ffmpeg -y "${TRIM_ARGS[@]}" -i "$INPUT_VIDEO" \
        -vf "${vf_base},palettegen=stats_mode=diff" \
        "$PALETTE_PNG" >/dev/null 2>&1

    ffmpeg -y "${TRIM_ARGS[@]}" -i "$INPUT_VIDEO" -i "$PALETTE_PNG" \
        -lavfi "${vf_base} [x]; [x][1:v] paletteuse=dither=bayer:bayer_scale=3" \
        "$OUTPUT_GIF" >/dev/null 2>&1
}

encode_gif "$FPS" "$WIDTH"
SIZE_BYTES="$(wc -c < "$OUTPUT_GIF")"

# Automatically step down if GIF exceeds GitHub's 8 MB target budget.
if (( SIZE_BYTES > MAX_BYTES )); then
    echo "GIF size ($((SIZE_BYTES / 1024)) KB) exceeds 8 MB; retrying at 12 fps / 780px..."
    encode_gif 12 780
    SIZE_BYTES="$(wc -c < "$OUTPUT_GIF")"
fi
if (( SIZE_BYTES > MAX_BYTES )); then
    echo "GIF size ($((SIZE_BYTES / 1024)) KB) still exceeds 8 MB; retrying at 10 fps / 700px..."
    encode_gif 10 700
    SIZE_BYTES="$(wc -c < "$OUTPUT_GIF")"
fi

if (( SIZE_BYTES > MAX_BYTES )); then
    echo "Warning: $OUTPUT_GIF is $((SIZE_BYTES / 1024)) KB (> 8 MB). Use --duration to trim the clip." >&2
else
    SIZE_MB="$(awk "BEGIN {printf \"%.2f\", $SIZE_BYTES / (1024*1024)}")"
    echo "Generated $OUTPUT_GIF (${SIZE_MB} MB / ${SIZE_BYTES} bytes) — under 8 MB limit."
fi

README_FILE="$REPO_ROOT/README.md"
if [[ -f "$README_FILE" ]]; then
    if grep -q "assets/demo.gif" "$README_FILE"; then
        echo "Verified: README.md references assets/demo.gif."
    else
        echo "Note: README.md does not yet contain ![SuperInstall Demo](assets/demo.gif)."
    fi
fi
