#!/usr/bin/env python3
"""content-cut: take the pauses, ums and stammers out of a talking video.

Writes three files next to the video (or into --out):
  <name>-cut.mp4   the tightened video, ready to post
  <name>-cuts.md   every cut with its time, length and reason, so you can check it
  <name>-cut.xml   the same edit as a Premiere / Final Cut sequence, so you can nudge any join

The original is only read. It is never changed, moved or deleted, and nothing is overwritten
(a -2, -3 ... is added if a file name is taken). Everything runs on your own computer with
ffmpeg and whisper.cpp. Nothing is uploaded.

Usage:
  python3 content_cut.py VIDEO [--model PATH] [--out DIR] [--pad 0.2] [--min-gap 0.5]
                             [--no-fillers] [--no-repeats] [--dry-run]
"""
import argparse, json, os, re, subprocess, sys, tempfile
from pathlib import Path
from urllib.parse import quote
from xml.sax.saxutils import escape

HERE = Path(__file__).resolve().parent

# Settings (all in seconds). Change here or on the command line.
PAD = 0.20            # breathing room left at every join
MIN_GAP = 0.50        # pauses longer than this get shortened
MIN_KEEP = 0.15       # a kept piece shorter than this is dropped (it would only be a flicker)
FADE = 0.01           # tiny audio fade at each join, so there are no clicks
SILENCE_MIN = 0.30    # quieter stretches shorter than this aren't treated as pauses
QUIET_MIX = 0.35      # quiet line: this far from the background noise up to the talking level
WIN = 0.05            # loudness measured in windows this long
FILLERS = {"um", "umm", "uh", "uhh", "erm", "er", "uhm", "hmm", "mm", "ah", "ahh"}
# Whisper tidies fillers away unless the prompt shows it they're welcome.
WHISPER_PROMPT = "Um, so, uh, I was like, erm, you know, ah, hmm."
STANDARD_FPS = [(24000 / 1001, 24, True), (24, 24, False), (25, 25, False), (30000 / 1001, 30, True),
                (30, 30, False), (50, 50, False), (60000 / 1001, 60, True), (60, 60, False)]


def run(cmd):
    return subprocess.run(cmd, capture_output=True, text=True)


def need(tool):
    if run(["which", tool]).returncode:
        sys.exit(f"content-cut needs {tool}. See README.md for how to get it.")


def find_model(arg):
    if arg:
        return Path(arg).expanduser()
    if os.environ.get("CONTENT_CUT_MODEL"):
        return Path(os.environ["CONTENT_CUT_MODEL"]).expanduser()
    found = sorted((HERE / "models").glob("ggml-*.bin"))
    if not found:
        sys.exit("No speech model found. Put a whisper.cpp model in models/, set CONTENT_CUT_MODEL, "
                 "or pass --model. See README.md.")
    return found[-1]


# ---------- measuring ----------

def probe(path):
    out = run(["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)])
    d = json.loads(out.stdout or "{}")
    v = next((s for s in d.get("streams", []) if s.get("codec_type") == "video"), None)
    a = next((s for s in d.get("streams", []) if s.get("codec_type") == "audio"), None)
    if not v:
        sys.exit("No video stream found in that file.")
    if not a:
        sys.exit("That video has no sound, so there's nothing to cut by.")
    w, h = v.get("width", 0), v.get("height", 0)
    rot = 0
    for sd in v.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = int(sd["rotation"])
    rot = rot or int((v.get("tags") or {}).get("rotate", 0) or 0)
    if abs(rot) in (90, 270):
        w, h = h, w
    num, _, den = (v.get("avg_frame_rate") or "30/1").partition("/")
    fps = float(num) / float(den or 1) if float(den or 1) else 30.0
    real, base, ntsc = min(STANDARD_FPS, key=lambda s: abs(s[0] - fps))
    return {
        "duration": float(d.get("format", {}).get("duration", 0) or 0),
        "w": w, "h": h, "fps": real, "timebase": base, "ntsc": ntsc,
        "hdr": v.get("color_transfer") in ("arib-std-b67", "smpte2084"),
        "transfer": v.get("color_transfer"), "primaries": v.get("color_primaries"),
        "matrix": v.get("color_space"),
        "rate": int(a.get("sample_rate", 48000)), "channels": int(a.get("channels", 2)),
    }


def dtw_preset(model):
    """whisper.cpp's accurate word timing (DTW) needs to know which model family it's using."""
    m = re.search(r"(tiny|base|small|medium|large-v[123](?:-turbo)?)(\.en)?", model.name)
    return m.group(0).replace("-", ".") if m else None


def transcribe(clip, model, tmp):
    """Word-by-word transcript from whisper.cpp: [(start, end, word)].
    Whisper's normal word times drift into pauses, so DTW timing is used where the model allows it.
    DTW gives the moment each word starts; each word is given until the next one starts, and
    find_cuts() trims that back to where the sound actually goes quiet."""
    wav = Path(tmp) / "a.wav"
    r = run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip), "-vn", "-ar", "16000", "-ac", "1",
             "-c:a", "pcm_s16le", str(wav)])
    if r.returncode:
        sys.exit("Couldn't read the sound from that video.")
    base = Path(tmp) / "t"
    preset = dtw_preset(model)
    extra = ["-nfa", "-dtw", preset] if preset else []      # DTW doesn't work with flash attention
    r = run(["whisper-cli", "-m", str(model), "-l", "en", "-ml", "1", "-sow", "-ojf", *extra,
             "--prompt", WHISPER_PROMPT, "-of", str(base), "-f", str(wav)])
    js = base.with_suffix(".json")
    if r.returncode or not js.exists():
        sys.exit("Transcription failed:\n" + r.stderr[-800:])
    raw = []
    for seg in json.loads(js.read_text(errors="replace")).get("transcription", []):
        t = seg.get("text", "").strip()
        if not t or re.fullmatch(r"\[.*\]|\(.*\)", t):     # [BLANK_AUDIO], (music) and so on
            continue
        o = seg.get("offsets", {})
        start, end = o.get("from", 0) / 1000, o.get("to", 0) / 1000
        dtw = [k.get("t_dtw", -1) for k in seg.get("tokens", [])
               if not k.get("text", "").startswith("[") and re.search(r"\w", k.get("text", ""))]
        if dtw and dtw[0] >= 0:
            start = dtw[0] / 100
            end = None                                      # filled in from the next word below
        raw.append([start, end, t])
    for i, w in enumerate(raw):
        if w[1] is None:
            w[1] = raw[i + 1][0] if i + 1 < len(raw) else w[0] + 0.5
        w[1] = max(w[1], w[0] + 0.05)
    return [tuple(w) for w in raw]


LAG = 0.15            # DTW tends to place a word about this late
SNAP = 0.60           # a word starting this soon after a pause is snapped to where the sound restarts


def align(words, quiet, dur):
    """Lines Whisper's words up with the sound. A word just after a pause starts where the sound
    comes back; otherwise a little before Whisper's time. Each word ends where the sound next goes
    quiet, or where the next word starts."""
    ends = [b for _, b in quiet]
    starts, prev = [], -1.0
    for s, _, _ in words:
        near = [b for b in ends if 0 <= s - b <= SNAP and b > prev]
        starts.append(max(near) if near else max(s - LAG, prev + 0.05, 0.0))
        prev = s
    out = []
    for i, (_, _, t) in enumerate(words):
        st = starts[i]
        en = starts[i + 1] if i + 1 < len(words) else dur
        for a, _ in quiet:
            if st + 0.05 < a < en:
                en = a
                break
        out.append((st, max(en, st + 0.05), t))
    return out, [w[0] for w in words]


def silences(clip):
    """Pauses, measured against the clip's own background noise, so noisy footage still works."""
    r = run(["ffmpeg", "-hide_banner", "-nostats", "-i", str(clip), "-vn", "-ac", "1", "-ar", "16000",
             "-af", f"aformat=channel_layouts=mono,aresample=16000,asetnsamples=n={int(16000 * WIN)},astats=metadata=1:reset=1,"
                    "ametadata=print:key=lavfi.astats.Overall.RMS_level:file=-",
             "-f", "null", "-"])
    lv = []
    for v in re.findall(r"RMS_level=(\S+)", r.stdout):
        try:
            lv.append(max(float(v), -90.0))
        except ValueError:
            lv.append(-90.0)
    if len(lv) < 10:
        return [], lv
    srt = sorted(lv)
    floor, talk = srt[len(srt) // 10], srt[len(srt) * 9 // 10]
    line = floor + QUIET_MIX * (talk - floor)
    runs, start = [], None
    for i, v in enumerate(lv + [0.0]):
        if v < line and start is None:
            start = i
        elif v >= line and start is not None:
            runs.append([start * WIN, i * WIN])
            start = None
    merged = []
    for a, b in runs:                                     # join pauses split by one loud blip
        if merged and a - merged[-1][1] <= WIN * 2:
            merged[-1][1] = b
        else:
            merged.append([a, b])
    return [(a, b) for a, b in merged if b - a >= SILENCE_MIN], lv


def norm(w):
    return re.sub(r"[^\w']", "", w.lower())


# ---------- deciding what to cut ----------

def dip(levels, t0, t1):
    """The quietest moment between two times: where two joined words are easiest to split."""
    i0, i1 = max(0, int(t0 / WIN)), min(len(levels), int(t1 / WIN) + 1)
    if i1 <= i0:
        return (t0 + t1) / 2
    i = min(range(i0, i1), key=lambda k: levels[k])
    return (i + 0.5) * WIN


def find_cuts(dur, words, anchors, quiet, levels, pad, min_gap, do_fillers, do_repeats):
    """Returns [(start, end, reason)] to remove."""
    half = pad / 2
    cuts = []
    # The audio and Whisper must agree: a quiet stretch with a real word in the middle of it is
    # quiet speech (or speech under music), so split the stretch around that word.
    spoken = [(s, e) for s, e, t in words if norm(t) not in FILLERS]
    agreed = []
    for a, b in quiet:
        for s, e in spoken:
            if a < (s + e) / 2 < b:
                agreed.append((a, s))
                a = e
        agreed.append((a, b))
    for a, b in agreed:
        if b - a <= min_gap:
            continue
        s = 0.0 if a <= 0.05 else a + half
        e = dur if b >= dur - 0.05 else b - half
        if e - s > 0.05:
            cuts.append((s, e, f"pause {b - a:.1f}s"))
    if do_fillers:
        for i, (fs, fe, t) in enumerate(words):
            if norm(t) not in FILLERS:
                continue
            # Joined straight onto a word: split at the quietest moment between the two.
            if i and not any(abs(b - fs) < 0.01 for a, b in quiet):
                fs = dip(levels, anchors[i - 1] + 0.05, anchors[i])
            if i + 1 < len(words) and not any(abs(a - fe) < 0.01 for a, b in quiet):
                fe = dip(levels, anchors[i] + 0.1, max(anchors[i] + 0.15, anchors[i + 1] - 0.05))
            # A pause on each side means the filler's edges are known from the sound itself.
            left = next((a for a, b in quiet if abs(b - fs) < 0.01), None)
            right = next((b for a, b in quiet if abs(a - fe) < 0.01), None)
            s = min(fs, left + half) if left is not None else fs
            e = max(fe, right - half) if right is not None else fe
            why = f'"{norm(t)}"' if left is not None and right is not None else f'"{norm(t)}" (joined to a word)'
            cuts.append((s, e, why))
    if do_repeats:
        n = [norm(w[2]) for w in words]
        i = 0
        while i < len(words):
            hit = 0
            for k in (3, 2, 1):
                if i + 2 * k <= len(words) and all(n[i:i + k]) and n[i:i + k] == n[i + k:i + 2 * k] \
                        and not set(n[i:i + k]) <= FILLERS:
                    hit = k
                    break
            if hit:
                nxt = words[i + hit][0]
                gap = nxt - words[i + hit - 1][1]
                cuts.append((words[i][0], nxt - (half if gap > half else 0),
                             f'repeat "{" ".join(n[i:i + hit])}"'))
                i += 2 * hit
            else:
                i += 1
    return cuts


def merge(cuts, dur):
    """Join overlapping cuts, and swallow kept pieces too short to matter."""
    out = []
    for s, e, why in sorted((max(0.0, s), min(dur, e), why) for s, e, why in cuts):
        if out and s - out[-1][1] < MIN_KEEP:
            ps, pe, pw = out[-1]
            out[-1] = (ps, max(pe, e), pw if why in pw else f"{pw} + {why}")
        else:
            out.append((s, e, why))
    if out and out[0][0] < MIN_KEEP:
        out[0] = (0.0, out[0][1], out[0][2])
    if out and dur - out[-1][1] < MIN_KEEP:
        out[-1] = (out[-1][0], dur, out[-1][2])
    return out


def keeps_from(cuts, dur, fps):
    """The pieces to keep, snapped to whole frames so the video and the XML match exactly."""
    snap = lambda t: round(t * fps) / fps
    keeps, t = [], 0.0
    for s, e, _ in cuts:
        if s - t >= MIN_KEEP:
            keeps.append((snap(t), snap(s)))
        t = e
    if dur - t >= MIN_KEEP:
        keeps.append((snap(t), snap(dur)))
    return [(s, e) for s, e in keeps if e > s]


def risky(cuts, words):
    """Cuts that swallow the middle of a real (non-filler) word: worth a listen."""
    flags = []
    for s, e, why in cuts:
        hit = [w[2] for w in words if norm(w[2]) not in FILLERS
               and s < (w[0] + w[1]) / 2 < e and not why.startswith("repeat")]
        if hit:
            flags.append((s, e, 'cuts into "' + " ".join(hit) + '"'))
        elif "joined" in why:
            flags.append((s, e, why.replace(" (joined to a word)", ", cut by estimate")))
    return flags


# ---------- writing ----------

def free_name(path):
    if not path.exists():
        return path
    n = 2
    while True:
        p = path.with_name(f"{path.stem}-{n}{path.suffix}")
        if not p.exists():
            return p
        n += 1


def render(clip, keeps, info, out):
    parts, labels = [], []
    for i, (s, e) in enumerate(keeps):
        d = e - s
        parts.append(f"[0:v]trim=start={s:.4f}:end={e:.4f},setpts=PTS-STARTPTS[v{i}]")
        parts.append(f"[0:a]atrim=start={s:.4f}:end={e:.4f},asetpts=PTS-STARTPTS,"
                     f"afade=t=in:d={FADE},afade=t=out:st={max(0, d - FADE):.4f}:d={FADE}[a{i}]")
        labels.append(f"[v{i}][a{i}]")
    graph = ";".join(parts) + ";" + "".join(labels) + f"concat=n={len(keeps)}:v=1:a=1[v][a]"
    if info["hdr"]:      # keep iPhone HDR colour: 10-bit HEVC with the colour tags carried over
        video = ["-c:v", "libx265", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p10le",
                 "-tag:v", "hvc1", "-x265-params", "log-level=error",
                 "-color_primaries", info["primaries"] or "bt2020",
                 "-color_trc", info["transfer"], "-colorspace", info["matrix"] or "bt2020nc"]
    else:
        video = ["-c:v", "libx264", "-crf", "18", "-preset", "medium", "-pix_fmt", "yuv420p"]
    r = run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(clip), "-filter_complex", graph,
             "-map", "[v]", "-map", "[a]", *video, "-fps_mode", "cfr", "-r", f"{info['fps']:.5f}",
             "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(out)])
    if r.returncode:
        sys.exit("ffmpeg couldn't write the cut video:\n" + r.stderr[-1500:])


def write_xml(clip, keeps, info, out):
    """Final Cut Pro 7 XML (xmeml). Premiere: File > Import. Resolve and Final Cut can read it too."""
    tb, ntsc = info["timebase"], "TRUE" if info["ntsc"] else "FALSE"
    f = lambda t: int(round(t * info["fps"]))
    total = f(info["duration"])
    rate = f"<rate><timebase>{tb}</timebase><ntsc>{ntsc}</ntsc></rate>"
    url = "file://localhost" + quote(str(Path(clip).resolve()))
    name = escape(Path(clip).name)
    file_full = (f'<file id="file-1"><name>{name}</name><pathurl>{escape(url)}</pathurl>{rate}'
                 f"<duration>{total}</duration><media><video><samplecharacteristics>"
                 f"<width>{info['w']}</width><height>{info['h']}</height></samplecharacteristics></video>"
                 f"<audio><samplecharacteristics><depth>16</depth><samplerate>{info['rate']}</samplerate>"
                 f"</samplecharacteristics><channelcount>{info['channels']}</channelcount></audio></media></file>")
    vclips, aclips, pos = [], [], 0
    for i, (s, e) in enumerate(keeps):
        a, b = f(s), f(e)
        ln = b - a
        if ln <= 0:
            continue
        fileref = file_full if not vclips else '<file id="file-1"/>'
        common = (f"<name>{name}</name><enabled>TRUE</enabled><duration>{total}</duration>{rate}"
                  f"<start>{pos}</start><end>{pos + ln}</end><in>{a}</in><out>{b}</out>")
        link = (f'<link><linkclipref>v{i}</linkclipref><mediatype>video</mediatype></link>'
                f'<link><linkclipref>a{i}</linkclipref><mediatype>audio</mediatype>'
                f'<trackindex>1</trackindex><clipindex>{i + 1}</clipindex></link>')
        vclips.append(f'<clipitem id="v{i}">{common}{fileref}{link}</clipitem>')
        aclips.append(f'<clipitem id="a{i}">{common}<file id="file-1"/>'
                      f"<sourcetrack><mediatype>audio</mediatype><trackindex>1</trackindex></sourcetrack>"
                      f"{link}</clipitem>")
        pos += ln
    seq = escape(Path(clip).stem + " cut")
    xml = ('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n<xmeml version="4">'
           f'<sequence id="seq-1"><name>{seq}</name><duration>{pos}</duration>{rate}'
           f"<media><video><format><samplecharacteristics>{rate}<width>{info['w']}</width>"
           f"<height>{info['h']}</height><pixelaspectratio>square</pixelaspectratio>"
           f"</samplecharacteristics></format><track>{''.join(vclips)}</track></video>"
           f"<audio><track>{''.join(aclips)}</track></audio></media></sequence></xmeml>\n")
    out.write_text(xml)


def ts(t):
    m, s = divmod(t, 60)
    return f"{int(m)}:{s:05.2f}"


def write_report(clip, info, cuts, keeps, flags, words, out, outputs):
    kept = sum(e - s for s, e in keeps)
    dur = info["duration"]
    lines = [f"# Cuts for {Path(clip).name}", "",
             f"- Before: {ts(dur)}  After: {ts(kept)}  Removed: {dur - kept:.1f}s "
             f"({(dur - kept) / dur * 100 if dur else 0:.0f}%) in {len(cuts)} cuts",
             f"- Files: {', '.join(o.name for o in outputs)}", ""]
    if flags:
        lines += ["## Worth a listen", "Cuts the script is least sure of. Play these joins.", ""]
        lines += [f"- {ts(s)} to {ts(e)}: {w}" for s, e, w in flags] + [""]
    lines += ["## Every cut", "", "| From | To | Length | Why |", "|---|---|---|---|"]
    lines += [f"| {ts(s)} | {ts(e)} | {e - s:.2f}s | {why} |" for s, e, why in cuts]
    lines += ["", "## What Whisper heard", "", " ".join(w[2] for w in words), ""]
    out.write_text("\n".join(lines))


def main():
    ap = argparse.ArgumentParser(description="Take the pauses, ums and stammers out of a talking video.")
    ap.add_argument("video")
    ap.add_argument("--model", help="whisper.cpp model file (.bin)")
    ap.add_argument("--out", help="folder for the results (default: next to the video)")
    ap.add_argument("--pad", type=float, default=PAD, help=f"seconds of pause left at each join (default {PAD})")
    ap.add_argument("--min-gap", type=float, default=MIN_GAP,
                    help=f"only shorten pauses longer than this (default {MIN_GAP})")
    ap.add_argument("--no-fillers", action="store_true", help="leave um, uh and erm in")
    ap.add_argument("--no-repeats", action="store_true", help="leave repeated words in")
    ap.add_argument("--dry-run", action="store_true", help="only write the cuts list")
    a = ap.parse_args()

    clip = Path(a.video).expanduser().resolve()
    if not clip.is_file():
        sys.exit(f"Can't find {clip}")
    for tool in ("ffmpeg", "ffprobe", "whisper-cli"):
        need(tool)
    model = find_model(a.model)
    if not model.exists():
        sys.exit(f"Speech model not found: {model}")
    outdir = Path(a.out).expanduser().resolve() if a.out else clip.parent
    outdir.mkdir(parents=True, exist_ok=True)

    info = probe(clip)
    print(f"Listening to {clip.name} ({info['duration']:.1f}s)...")
    with tempfile.TemporaryDirectory() as tmp:
        words = transcribe(clip, model, tmp)
    quiet, levels = silences(clip)
    words, anchors = align(words, quiet, info["duration"])
    cuts = merge(find_cuts(info["duration"], words, anchors, quiet, levels, a.pad, a.min_gap,
                           not a.no_fillers, not a.no_repeats), info["duration"])
    keeps = keeps_from(cuts, info["duration"], info["fps"])
    if not keeps:
        sys.exit("Nothing would be left after cutting. Try a bigger --min-gap.")
    flags = risky(cuts, words)

    stem = clip.stem
    report = free_name(outdir / f"{stem}-cuts.md")
    outputs = [report]
    if not a.dry_run and cuts:
        video, xml = free_name(outdir / f"{stem}-cut.mp4"), free_name(outdir / f"{stem}-cut.xml")
        print(f"Cutting {len(cuts)} bits out...")
        render(clip, keeps, info, video)
        write_xml(clip, keeps, info, xml)
        outputs = [video, xml, report]
    write_report(clip, info, cuts, keeps, flags, words, report, outputs)
    kept = sum(e - s for s, e in keeps)
    print(f"Done: {info['duration']:.1f}s -> {kept:.1f}s, {len(cuts)} cuts, {len(flags)} worth a listen.")
    for o in outputs:
        print(f"  {o}")


if __name__ == "__main__":
    main()
