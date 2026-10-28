#!/usr/bin/env python3
"""Media inspection, SRT timing and final mux. No ASR or semantic authoring."""
import argparse
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

STAMP = r'\d+:\d{2}:\d{2}[,.]\d{1,3}'
TIMING = re.compile(rf'^({STAMP})\s*-->\s*({STAMP})(?:\s+.*)?$')


def positive(value):
    number = float(value)
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError('Value must be finite and positive')
    return number


def ffmpeg(explicit=None):
    for candidate in [explicit, os.environ.get('FFMPEG_BINARY'), shutil.which('ffmpeg')]:
        if candidate:
            resolved = shutil.which(candidate) or (str(Path(candidate).resolve()) if Path(candidate).is_file() else None)
            if not resolved:
                raise ValueError(f'FFmpeg executable not found: {candidate}')
            return resolved
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except ImportError as error:
        raise ValueError('FFmpeg unavailable: use --ffmpeg, FFMPEG_BINARY, PATH or imageio_ffmpeg') from error


def run(binary, args, *, check=True):
    result = subprocess.run([binary, '-hide_banner', '-nostdin', *map(str, args)], capture_output=True, text=True)
    if check and result.returncode:
        raise ValueError(result.stderr.strip()[-6000:] or 'FFmpeg failed')
    return result


def prepare_output(path, inputs=(), force=False):
    path = Path(path).resolve()
    if path in {Path(i).resolve() for i in inputs}:
        raise ValueError('Output must not overwrite an input file')
    if path.exists() and not force:
        raise ValueError(f'Output exists; use --force to replace: {path}')
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def emit(data, output=None, *, inputs=(), force=False):
    value = json.dumps(data, ensure_ascii=False, indent=2)
    if output:
        prepare_output(output, inputs, force).write_text(value + '\n', encoding='utf-8')
    print(value)


def seconds(stamp):
    hours, minutes, rest = stamp.split(':')
    sec, fraction = re.split('[,.]', rest)
    if int(minutes) >= 60 or int(sec) >= 60:
        raise ValueError(f'Invalid SRT time: {stamp}')
    return int(hours) * 3600 + int(minutes) * 60 + int(sec) + int(fraction.ljust(3, '0')) / 1000


def timestamp(value):
    if not math.isfinite(value) or value < 0:
        raise ValueError('Timestamp must be non-negative and finite')
    ms = round(value * 1000)
    return f'{ms // 3600000:02}:{ms // 60000 % 60:02}:{ms // 1000 % 60:02},{ms % 1000:03}'


def read_srt(path, encoding=None):
    raw = Path(path).read_bytes()
    encoding = encoding or ('utf-16' if raw[:2] in [b'\xff\xfe', b'\xfe\xff'] else 'utf-8-sig')
    text = raw.decode(encoding).replace('\r\n', '\n').replace('\r', '\n').strip()
    rows, warnings = [], []
    if not text:
        raise ValueError('SRT has no captions')
    for number, block in enumerate(re.split(r'\n[ \t]*\n+', text), 1):
        lines = block.strip().split('\n')
        if lines and lines[0].strip().isdigit():
            lines = lines[1:]
        match = TIMING.fullmatch(lines[0].strip()) if lines else None
        if not match:
            raise ValueError(f'Invalid timing in SRT block {number}')
        start, end = map(seconds, match.groups())
        content = '\n'.join(lines[1:]).strip()
        if end <= start or not content:
            raise ValueError(f'Empty text or non-positive duration in SRT block {number}')
        if rows and start < rows[-1]['start']:
            warnings.append(f'Block {number} starts before the preceding block; source order retained')
        if any(old['start'] < end and start < old['end'] for old in rows):
            warnings.append(f'Block {number} overlaps another caption; retained for review')
        rows.append(dict(start=start, end=end, text=content))
    return rows, warnings


def write_srt(rows, path):
    chunks = []
    for i, row in enumerate(rows, 1):
        start, end = timestamp(row['start']), timestamp(row['end'])
        if start == end:
            raise ValueError(f'Caption {i} collapsed below SRT millisecond precision')
        chunks.append(f'{i}\n{start} --> {end}\n{row["text"]}')
    Path(path).write_text('\n\n'.join(chunks) + '\n', encoding='utf-8')


def probe(binary, path):
    if not Path(path).is_file():
        raise ValueError(f'Media does not exist: {path}')
    result = run(binary, ['-i', path], check=False)
    video, audio = [], []
    for line in result.stderr.splitlines():
        if 'Stream #' not in line:
            continue
        if 'Video:' in line:
            codec = re.search(r'Video:\s*([^\s,(]+)', line)
            size = re.search(r'\b(\d{2,6})x(\d{2,6})\b', line)
            fps = re.search(r'\b(\d+(?:\.\d+)?) fps\b', line)
            video.append(dict(codec=codec[1] if codec else None,
                              size=[int(size[1]), int(size[2])] if size else None,
                              fps=float(fps[1]) if fps else None))
        if 'Audio:' in line:
            codec = re.search(r'Audio:\s*([^\s,(]+)', line)
            rate = re.search(r'(\d+) Hz', line)
            audio.append(dict(codec=codec[1] if codec else None, sample_rate=int(rate[1]) if rate else None))
    if not video and not audio:
        raise ValueError(result.stderr.strip()[-3000:] or 'No media streams found')
    duration = re.search(r'Duration: (\d+):(\d{2}):(\d{2}(?:\.\d+)?)', result.stderr)
    return dict(path=str(Path(path).resolve()),
                duration=sum(float(n) * scale for n, scale in zip(duration.groups(), [3600, 60, 1])) if duration else None,
                video=video, audio=audio)


def tempo(speed):
    values = []
    while speed > 2:
        values.append(2.0)
        speed /= 2
    while speed < .5:
        values.append(.5)
        speed /= .5
    values.append(speed)
    return ','.join(f'atempo={v:.12g}' for v in values)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--ffmpeg', help='Explicit FFmpeg executable (before subcommand)')
    sub = parser.add_subparsers(dest='command', required=True)
    p = sub.add_parser('inspect');p.add_argument('input');p.add_argument('--silence', action='store_true')
    p.add_argument('--output');p.add_argument('--force', action='store_true')
    p = sub.add_parser('srt');p.add_argument('input');p.add_argument('--encoding');p.add_argument('--output');p.add_argument('--force', action='store_true')
    p = sub.add_parser('retime');p.add_argument('input');p.add_argument('output');p.add_argument('--encoding')
    p.add_argument('--speed', type=positive, default=1.0);p.add_argument('--offset', type=float, default=0);p.add_argument('--force', action='store_true')
    p = sub.add_parser('decode');p.add_argument('input');p.add_argument('output');p.add_argument('--rate', type=int, default=16000);p.add_argument('--force', action='store_true')
    p = sub.add_parser('mux');p.add_argument('video');p.add_argument('audio');p.add_argument('output')
    p.add_argument('--speed', type=positive, default=1.0);p.add_argument('--fps', type=positive, default=30)
    p.add_argument('--video-at-speed', action='store_true');p.add_argument('--force', action='store_true')
    p = sub.add_parser('verify');p.add_argument('input');p.add_argument('--expect-audio', action='store_true');p.add_argument('--output');p.add_argument('--force', action='store_true')
    args = parser.parse_args()
    if args.command in ['srt', 'retime']:
        rows, warnings = read_srt(args.input, args.encoding)
        if args.command == 'srt':
            emit(dict(captions=rows, duration=max(c['end'] for c in rows), warnings=warnings), args.output, inputs=[args.input], force=args.force)
        else:
            if not math.isfinite(args.offset):
                raise ValueError('Offset must be finite')
            for row in rows:
                row['start'] = row['start'] / args.speed + args.offset
                row['end'] = row['end'] / args.speed + args.offset
            out = prepare_output(args.output, [args.input], args.force)
            write_srt(rows, out)
            emit(dict(output=str(out), speed=args.speed, captions=len(rows), warnings=warnings))
        return
    binary = ffmpeg(args.ffmpeg)
    if args.command == 'inspect':
        data = probe(binary, args.input)
        if args.silence:
            result = run(binary, ['-i', args.input, '-vn', '-af', 'silencedetect=noise=-32dB:d=0.17', '-f', 'null', '-'])
            data['silence_events'] = [dict(kind=kind, time=float(value)) for kind, value in
                                      re.findall(r'silence_(start|end):\s*(-?[\d.]+)', result.stderr)]
        emit(data, args.output, inputs=[args.input], force=args.force)
    elif args.command == 'decode':
        if args.rate <= 0:
            raise ValueError('Sample rate must be positive')
        out = prepare_output(args.output, [args.input], args.force)
        run(binary, ['-v', 'error', '-y', '-i', args.input, '-vn', '-ar', args.rate, '-ac', '1', '-c:a', 'pcm_s16le', '-f', 'wav', out])
        emit(dict(output=str(out), sample_rate=args.rate, channels=1))
    elif args.command == 'mux':
        video, audio = probe(binary, args.video), probe(binary, args.audio)
        if not video['video'] or not audio['audio'] or not video['duration']:
            raise ValueError('Mux requires a finished video with a known duration and a valid audio stream')
        out = prepare_output(args.output, [args.video, args.audio], args.force)
        factor = 1 if args.video_at_speed else args.speed
        duration = video['duration'] / factor
        vf = f'setpts=(PTS-STARTPTS)/{factor:.12g},fps={args.fps:.12g},format=yuv420p'
        run(binary, ['-v', 'error', '-y', '-i', args.video, '-i', args.audio, '-map', '0:v:0', '-map', '1:a:0',
                     '-vf', vf, '-af', tempo(args.speed) + ',apad', '-c:v', 'libx264', '-preset', 'fast', '-crf', '18',
                     '-c:a', 'aac', '-b:a', '192k', '-t', duration, '-movflags', '+faststart', out])
        emit(dict(output=str(out), expected_duration=duration, speed=args.speed, pitch_preserved=True))
    elif args.command == 'verify':
        data = probe(binary, args.input)
        if not data['video']:
            raise ValueError('Expected a video stream')
        if args.expect_audio and not data['audio']:
            raise ValueError('Expected an audio stream')
        run(binary, ['-v', 'error', '-xerror', '-i', args.input, '-f', 'null', '-'])
        data['full_decode'] = 'passed'
        emit(data, args.output, inputs=[args.input], force=args.force)


if __name__ == '__main__':
    try:
        main()
    except (ValueError, UnicodeError, OSError) as error:
        print(f'Error: {error}', file=sys.stderr)
        sys.exit(1)
