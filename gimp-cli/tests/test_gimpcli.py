import json
import shutil
from pathlib import Path

import pytest

from gimpcli.cli import UsageError, main, plan_outputs
from gimpcli.scheme import build_op, q

PIL = pytest.importorskip("PIL.Image")
HAS_GIMP = any(shutil.which(b) for b in ("gimp-console-2.10", "gimp-console"))
needs_gimp = pytest.mark.skipif(not HAS_GIMP, reason="GIMP 2.10 not installed")


# ---------------------------------------------------------------- pure Python

def test_quote_escapes():
    assert q('a"b\\c') == '"a\\"b\\\\c"'


@pytest.mark.parametrize("arg,expect", [
    ("800x600", "(gcli-resize img 800 600)"),
    ("800x", "(gcli-resize img 800 0)"),
    ("x600", "(gcli-resize img 0 600)"),
    ("50%", "(gcli-scale img 50.0)"),
])
def test_resize_specs(arg, expect):
    assert build_op("resize", arg).code == expect


@pytest.mark.parametrize("op,arg", [
    ("resize", "0x0"), ("resize", "abc"), ("resize", "-5%"),
    ("crop", "10x10"), ("crop", "0x10+0+0"), ("flip", "diagonal"),
    ("brightness-contrast", "2,0"), ("blur", "0"), ("sharpen", "1,2,3,4"),
])
def test_bad_args_rejected(op, arg):
    with pytest.raises(ValueError):
        build_op(op, arg)


def test_rotate_lossless_and_arbitrary():
    assert "ROTATE-90" in build_op("rotate", "90").code
    assert "ROTATE-90" in build_op("rotate", "-270").code
    assert "transform-rotate" in build_op("rotate", "30").code


def test_plan_outputs(tmp_path):
    a, b = tmp_path / "a.png", tmp_path / "b.jpg"
    assert plan_outputs([a], str(tmp_path / "x.webp"), None) == [tmp_path / "x.webp"]
    assert plan_outputs([a, b], str(tmp_path / "out"), "png") == [
        tmp_path / "out" / "a.png", tmp_path / "out" / "b.png"]
    assert plan_outputs([a, b], str(tmp_path / "{stem}_s.{ext}"), None) == [
        tmp_path / "a_s.png", tmp_path / "b_s.jpg"]
    with pytest.raises(UsageError):
        plan_outputs([a, b], str(tmp_path / "same.png"), None)  # template without {stem}
    with pytest.raises(UsageError):
        plan_outputs([a], str(a), None)  # would overwrite input


def test_dry_run_needs_no_gimp(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("PATH", "")
    src = tmp_path / "a.png"
    src.write_bytes(b"")
    code = main(["--json", "process", str(src), "-o", str(tmp_path / "o.jpg"),
                 "--resize", "10x", "--grayscale", "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0
    assert [p["op"] for p in out["pipeline"]] == ["resize", "grayscale"]
    assert "gimp-file-save" in out["script_fu"][0]


def test_missing_input_is_usage_error(tmp_path):
    assert main(["process", str(tmp_path / "nope.png"), "-o", str(tmp_path / "o.png")]) == 2


# ---------------------------------------------------------------- real GIMP

@pytest.fixture
def images(tmp_path):
    d = tmp_path / "in"
    d.mkdir()
    PIL.new("RGBA", (400, 200), (255, 0, 0, 128)).save(d / "a.png")
    PIL.new("RGB", (300, 300), (0, 128, 255)).save(d / "b.jpg")
    return d


def run_json(capsys, *argv):
    code = main(["--json", *argv])
    return code, json.loads(capsys.readouterr().out)


@needs_gimp
def test_process_directory(images, tmp_path, capsys):
    out = tmp_path / "out"
    code, data = run_json(capsys, "process", str(images), "-o", str(out), "-f", "png",
                          "--resize", "200x", "--rotate", "90", "--sharpen", "1")
    assert code == 0 and data["processed"] == 2
    assert PIL.open(out / "a.png").size == (100, 200)
    assert PIL.open(out / "b.png").size == (200, 200)


@needs_gimp
def test_grayscale_jpeg_and_crop(images, tmp_path, capsys):
    dst = tmp_path / "c.jpg"
    code, data = run_json(capsys, "process", str(images / "a.png"), "-o", str(dst),
                          "--crop", "100x50+10+10", "--grayscale", "--blur", "2")
    assert code == 0
    im = PIL.open(dst)
    assert im.size == (100, 50) and im.mode == "L"
    assert data["results"][0]["mode"] == "gray"


@needs_gimp
def test_bad_file_does_not_stop_batch(images, tmp_path, capsys):
    (images / "bad.png").write_text("not an image")
    code, data = run_json(capsys, "process", str(images), "-o", str(tmp_path / "o"),
                          "--fit", "50x50")
    assert code == 1
    by_name = {Path(r["input"]).name: r for r in data["results"]}
    assert not by_name["bad.png"]["ok"] and by_name["bad.png"]["error"]
    assert by_name["a.png"]["ok"] and (by_name["a.png"]["width"], by_name["a.png"]["height"]) == (50, 25)
    assert by_name["b.jpg"]["ok"]


@needs_gimp
def test_info(images, capsys):
    code, data = run_json(capsys, "info", str(images / "a.png"))
    assert code == 0
    img = data["images"][0]
    assert (img["width"], img["height"], img["alpha"]) == (400, 200, True)


@needs_gimp
def test_paths_with_quotes_and_spaces(tmp_path, capsys):
    d = tmp_path / 'we"ird dir'
    d.mkdir()
    PIL.new("RGB", (40, 20)).save(d / "x y.png")
    code, data = run_json(capsys, "process", str(d / "x y.png"), "-o", str(d / "o.png"),
                          "--resize", "20x")
    assert code == 0 and PIL.open(d / "o.png").size == (20, 10)
