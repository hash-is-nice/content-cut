# content-cut

Takes the pauses, ums and stammers out of a talking-head video. One command, all on your own computer.

```
python3 content_cut.py my-clip.mov
```

You get three new files next to the clip:

| File | What it is |
|---|---|
| `my-clip-cut.mp4` | the tightened video, ready to post |
| `my-clip-cuts.md` | every cut with its time, length and reason, plus the few worth a listen |
| `my-clip-cut.xml` | the same edit as a sequence for Premiere Pro (File > Import), Final Cut or Resolve, so you can nudge any join by hand |

The original is never changed, and nothing is uploaded anywhere.

It works as a plain script or as a [Claude Code](https://claude.com/claude-code) skill (`SKILL.md`).

## How it works

1. **whisper.cpp** writes down every word, including the ums (it's prompted to keep them).
2. **ffmpeg** measures how loud the sound is every 50 ms, and sets a quiet line from the clip's own background noise, so footage shot outside still works.
3. The two are lined up. Whisper's word times drift, so each word is snapped to where the sound actually restarts.
4. Pauses get shortened to a 0.2 s breath, fillers and repeated words come out, and the kept pieces are joined with a 10 ms audio fade so there are no clicks.

A pause only counts where the sound is quiet **and** no word was heard, so quiet speech and speech under music are left alone. Fillers joined straight onto a word (like "of-erm") are split at the quietest moment between them and listed in the cuts file under **Worth a listen**.

## Setup

You need Python 3, ffmpeg and whisper.cpp. On a Mac with [Homebrew](https://brew.sh):

```
brew install ffmpeg whisper-cpp
```

Then download a speech model into a `models/` folder here. `large-v3-turbo` is accurate and quick:

```
mkdir -p models
curl -L -o models/ggml-large-v3-turbo-q5_0.bin \
  https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3-turbo-q5_0.bin
```

The script finds any `models/ggml-*.bin` by itself. Or point at a model with `--model PATH` or the `CONTENT_CUT_MODEL` environment variable.

### As a Claude Code skill

Put this folder (or a link to it) in `~/.claude/skills/content-cut/`. Then ask Claude to "cut the pauses out of this video".

## Options

| Option | Default | What it does |
|---|---|---|
| `--pad` | 0.2 | seconds of pause left at each join |
| `--min-gap` | 0.5 | only shorten pauses longer than this |
| `--no-fillers` | | leave um, uh and erm in |
| `--no-repeats` | | leave repeated words in |
| `--dry-run` | | only write the cuts list |
| `--out DIR` | next to the video | where the results go |
| `--model PATH` | `models/` | which whisper.cpp model to use |

Finer settings (the quiet line, the shortest piece worth keeping, the filler list) are at the top of `content_cut.py`.

## Output format

- iPhone HDR footage (HLG or PQ) stays HDR: 10-bit HEVC with the colour tags carried over.
- Everything else: H.264, CRF 18, AAC 192k.
- Frame rate is fixed to the nearest standard rate (24, 25, 30, 60 and the 29.97-style ones), so the video and the XML match frame for frame.

## Limits

- English only for now (`-l en`).
- Retakes of a whole sentence aren't detected. That's a creative choice, so it's left to you.
- The XML is Final Cut Pro 7 XML (xmeml), which Premiere imports. Tested for valid XML and frame counts, not yet in every editor.

## More tools

- [clip-cutaway](https://github.com/hash-is-nice/clip-cutaway): run it on the cut video to find where B-roll would help, and what to show.

## Licence

MIT
