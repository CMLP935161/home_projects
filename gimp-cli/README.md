# gimpcli

A command-line tool for batch image processing that drives **GIMP 2.10 headless**.
It turns each command into Script-Fu and runs every file in **one** GIMP launch,
which takes about 2 seconds. Output can be human-readable or JSON (`--json`), so
it works in scripts and for AI agents.

It's written in plain Python 3.9+ and has no dependencies besides GIMP.

## Install

```bash
sudo apt install gimp          # or your platform's GIMP 2.10
pip install -e ./gimp-cli      # gives you the `gimpcli` command
gimpcli doctor                 # shows which GIMP binary it found
```

If GIMP isn't on `PATH`, set `GIMP_BIN=/path/to/gimp-console` or pass `--gimp PATH`.

## Usage

```bash
# Resize every image in a folder to 1200px wide and save as JPEG
gimpcli process photos/ -o web/ -f jpg --resize 1200x

# Operations run in the order you give them
gimpcli process scan.png -o clean.png --crop 2000x1400+50+80 --grayscale --auto-levels --sharpen 1.5,0.6

# Output templates: {stem} {name} {ext} {dir}
gimpcli process shots/*.png -o 'thumbs/{stem}_thumb.webp' --fit 256x256

# Flatten XCF files to PNG
gimpcli process art/ -r -o export/ -f png

# Inspect images
gimpcli --json info a.png b.xcf

# Show the Script-Fu without running it
gimpcli process a.png -o b.png --rotate 30 --dry-run

# Run raw Script-Fu
gimpcli eval '(gimp-message "hello")'
gimpcli eval @my-script.scm
```

### Operations

| Flag | Argument | What it does |
|---|---|---|
| `--resize` | `WxH`, `Wx`, `xH`, `N%` | Scale. Leave out one side to keep the aspect ratio |
| `--fit` | `WxH` | Shrink to fit inside the box. Never enlarges |
| `--crop` | `WxH+X+Y` | Crop to a rectangle |
| `--canvas` | `WxH` | Change the canvas size, keeping the image centred |
| `--rotate` | degrees | Rotate clockwise. 90, 180 and 270 are lossless |
| `--flip` | `h` / `v` | Mirror the image |
| `--autocrop` | | Trim borders of a uniform colour |
| `--grayscale` | | Convert to grayscale mode |
| `--desaturate` | | Remove colour but stay in RGB |
| `--invert` | | Invert colours |
| `--auto-levels` | | Stretch levels |
| `--equalize` | | Equalize the histogram |
| `--blur` | radius | Gaussian blur |
| `--sharpen` | `R[,AMT[,THR]]` | Unsharp mask |
| `--brightness-contrast` | `B,C` | Each value from -1 to 1 |
| `--flatten` | | Merge all layers onto the background (removes alpha) |
| `--merge` | | Merge visible layers and keep alpha |
| `--strip-alpha` | | Remove the alpha channel |

`gimpcli ops` prints the same list.

### Saving

The output format comes from the file extension. Any format GIMP can export works.
Images with several layers are merged before saving to a single-layer format. JPEG
and BMP are flattened first. `.xcf` keeps the layers. Existing files are never
replaced unless you pass `--overwrite`.

### Exit codes and JSON

| Code | Meaning |
|---|---|
| 0 | All files succeeded |
| 1 | At least one file failed. The others were still processed |
| 2 | Usage error, such as a bad argument, a missing input or an output that already exists |
| 3 | GIMP not found |

With `--json` you get one entry per file: `ok`, `input`, `output`, `input_size`,
`width`, `height`, `mode` (rgb/gray/indexed), `layers` and `alpha`. A failed entry
also has `error` and `step`. Set `GIMPCLI_DEBUG=1` to include GIMP's full log
when something fails.

## How it works

Each file becomes one GIMP `-b` batch command. It is wrapped in Script-Fu's
`catch`, so a corrupt file is reported and the next file still runs. Each file's
result is written as a JSON line to a temporary status file, because GIMP's
stdout mixes in its own warnings. GIMP starts each `-b` command in a fresh
environment, so the helper functions are included in every command.

## Notes

- Built for GIMP 2.10, the version Ubuntu 24.04 ships. GIMP 3.0 renamed and
  changed many PDB procedures, so it isn't supported yet.
- Ubuntu's GIMP 2.10 has no Python-Fu, which is why the CLI uses Script-Fu.

## Tests

```bash
pip install -e './gimp-cli[test]'
pytest gimp-cli          # the GIMP tests are skipped if GIMP isn't installed
```
