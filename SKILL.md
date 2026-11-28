---
name: content-cut
description: Use when someone wants the pauses, ums, ahs and stammers taken out of a talking-head video ("content cut", "cut video", "cut the pauses", "remove the ums", "tighten this clip", "jump cut this"). Runs locally with ffmpeg and whisper.cpp and writes a tightened video, a list of every cut, and a Premiere / Final Cut XML of the same edit. Never changes the original and never uploads anything.
---

# content-cut

Takes the dead air out of a talking video. Everything runs on this computer.

## Steps

1. **Check the tools.** `ffmpeg`, `ffprobe` and `whisper-cli` must be installed, plus a whisper.cpp model (see README.md). If one is missing, say what it is and how to get it. Don't install anything without asking.
2. **Say what will happen** in one line: it listens to the video, finds the pauses and filler words, and writes three new files next to it. The original isn't touched.
3. **Run it:**
   ```
   python3 "<this skill folder>/content_cut.py" "<video>"
   ```
   Useful options: `--pad 0.3` leaves more breathing room at each join (default 0.2 s), `--min-gap 0.8` only shortens longer pauses (default 0.5 s), `--no-fillers`, `--no-repeats`, `--dry-run` (cuts list only), `--out DIR`, `--model PATH`.
   About 10 to 20 seconds for a one-minute clip on an Apple silicon Mac [?, measured on one machine].
4. **Read `<name>-cuts.md` back** in plain words: before and after length, how many cuts, and anything under **Worth a listen** (fillers joined straight onto a word, cut by estimate). Give those times so they can be checked first.
5. **Show the files.** On a Mac, `open -R "<name>-cut.mp4"` highlights the result in Finder.
6. If they want to adjust a join by hand: in Premiere, File > Import the `-cut.xml`. It opens as a sequence of the kept pieces of the original clip, so any cut can be dragged open.

## What gets cut

- **Pauses** longer than `--min-gap`, shortened to leave `--pad` at the join. A pause only counts where the sound is quiet **and** Whisper heard no word there, so quiet speech or speech under music is left alone.
- **Fillers**: um, uh, erm, er, ah, hmm, mm.
- **Repeats** of one to three words in a row ("the the", "I think I think"). The first copy goes. Retakes of whole sentences are left for a person to choose.

## Good to know

- Whisper's word times drift, so the script uses whisper.cpp's DTW timing (more precise) and then snaps each word to where the sound really starts. A filler with a pause on each side is cut cleanly; one joined to a word is split at the quietest moment between them and flagged.
- iPhone HDR footage stays HDR (10-bit HEVC with the colour tags kept). Everything else comes out as H.264.
- Nothing is overwritten: a name that's taken gets `-2`, `-3` and so on.
