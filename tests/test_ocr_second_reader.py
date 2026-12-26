"""The second OCR reader: its gate, its replace decision, its limits, its labels and its off switch.

A stand-in reader process speaks the real reader's protocol, so the whole path from the gate to the stored
label runs without the model. Each test sets its own thresholds and guard values; the shipped entry's values
are measured later and no test pins them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import sys
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

import pytest

from evermatter import embedding_backend, extract, media_models, ocr_models, ocr_second_reader
from evermatter.cloud_cell import CLOUD_MODE_ENV
from evermatter.ocr_facts import (
    MAX_EXTRACTION_ENGINE_BYTES,
    OcrFacts,
    engine_with_ocr_text,
    ocr_text_available,
)
from evermatter.ocr_models import OcrReading, OcrWord

# Speaks the reader process's protocol: one configuration line, then one reply per request. Each start and
# each read is logged, so a test counts model loads and reads. `behaviour_file` says what the next read does.
_STAND_IN = r'''
import json, pathlib, sys, time
behaviour_file, log_file = sys.argv[1], sys.argv[2]
def log(entry):
    with open(log_file, "a") as handle:
        handle.write(entry + "\n")
log("start")
requests = sys.stdin.buffer
requests.readline()
start = json.loads(pathlib.Path(behaviour_file).read_text()).get("start", {})
time.sleep(start.get("delay", 0))
if start.get("fails"):
    sys.exit(4)
print(json.dumps({"ready": True, "peak_rss_kib": {"load:detector": 100}}), flush=True)
for line in iter(requests.readline, b""):
    request = json.loads(line)
    log("read " + ",".join(request["recognisers"]))
    behaviour = json.loads(pathlib.Path(behaviour_file).read_text())
    mode = behaviour["mode"]
    names = request["recognisers"]
    if mode == "regions":
        print(json.dumps({"regions": {n: behaviour["regions"].get(n, []) for n in names}}), flush=True)
    elif mode == "hang":
        time.sleep(60)
    elif mode == "exit":
        sys.exit(3)
    elif mode == "error":
        print(json.dumps({"error": "the recogniser failed"}), flush=True)
        sys.exit(1)
    elif mode == "not-json":
        print("this is not json", flush=True)
    elif mode == "not-regions":
        print(json.dumps({"regions": {n: "some text" for n in names}}), flush=True)
    elif mode == "oversize":
        print("x" * behaviour["bytes"], flush=True)
'''

JAPANESE = "東京タワーの展望台へ行きます"
CYRILLIC = "Привет мир это проверка текста"


@dataclass
class Harness:
    entry: dict
    behaviour_file: Path
    log_file: Path

    def behave(self, mode: str, **fields: object) -> None:
        # What the next start does stays as it was; `start_behaves` sets it.
        start = json.loads(self.behaviour_file.read_text()).get("start", {}) if self.behaviour_file.exists() else {}
        self.behaviour_file.write_text(json.dumps({"mode": mode, "start": start, **fields}))

    def start_behaves(self, **fields: object) -> None:
        """Set what the next reader process start does: `delay` seconds before it is ready, or `fails`."""
        current = json.loads(self.behaviour_file.read_text())
        self.behaviour_file.write_text(json.dumps({**current, "start": fields}))

    def regions(self, **by_recogniser: list[tuple[str, float]]) -> None:
        self.behave(
            "regions",
            regions={name: [{"text": text, "score": score} for text, score in found] for name, found in by_recogniser.items()},
        )

    def log(self) -> list[str]:
        return self.log_file.read_text().splitlines() if self.log_file.exists() else []

    def starts(self) -> int:
        return self.log().count("start")

    def reads(self) -> list[str]:
        return [line for line in self.log() if line.startswith("read ")]


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def reader(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A personal install with the second reader on: a stand-in process, fake model files and a fake artifact."""
    entry = copy.deepcopy(media_models.model_spec(ocr_second_reader.KIND))
    entry["decision"]["kana_share"] = 0.2
    entry["timeout_seconds"] = 20.0
    entry["start_timeout_seconds"] = 20.0
    entry["recognisers"]["japanese"].update(threshold=0.4, guard={"min_letters": 4, "min_score": 0.6}, replaceable_scripts=["Latn"])
    entry["recognisers"]["cyrillic"].update(threshold=0.6, guard={"min_letters": 4, "min_score": 0.6}, replaceable_scripts=[])

    models = tmp_path / "site" / "rapidocr" / "models"
    models.mkdir(parents=True)
    for name, data in (("det.onnx", b"detector"), ("rec.onnx", b"japanese recogniser")):
        (models / name).write_bytes(data)
    entry["rapidocr"]["detector"] = {"file": "det.onnx", "sha256": _sha(b"detector")}
    entry["recognisers"]["japanese"]["model"].update(file="rec.onnx", sha256=_sha(b"japanese recogniser"))
    monkeypatch.setattr(ocr_second_reader, "_installed_package", lambda: (models.parent, entry["rapidocr"]["version"]))
    monkeypatch.setattr(ocr_second_reader, "_missing_runtime_modules", lambda: [])  # the core CI tier installs no extra

    cyrillic = entry["recognisers"]["cyrillic"]
    cyrillic["model"]["sha256"], cyrillic["characters"]["sha256"] = _sha(b"cyrillic recogniser"), _sha(b"characters")
    monkeypatch.setenv(embedding_backend.ARTIFACT_DIR_ENV, str(tmp_path / "artifacts"))
    served = media_models.artifact_spec(entry)
    installed = embedding_backend.artifact_dir(entry["model"], served)
    installed.mkdir(parents=True)
    contents = {"cyrillic.onnx": b"cyrillic recogniser", "cyrillic_dict.txt": b"characters", "source.json": b"{}", "LICENSES.txt": b"Apache"}
    for name, data in contents.items():
        (installed / name).write_bytes(data)
    digest = embedding_backend.artifact_sha256(installed, served.files)
    entry["artifact"]["digest"] = digest
    (installed / "artifact.json").write_text(json.dumps({
        "model": entry["model"], "revision": served.revision, "quantization": served.quantization,
        "file_format": served.file_format, "digest": digest[:16],
    }))
    monkeypatch.setattr(media_models, "model_spec", lambda kind: dict(entry))

    stand_in = tmp_path / "stand_in.py"
    stand_in.write_text(_STAND_IN)
    harness = Harness(entry, tmp_path / "behaviour.json", tmp_path / "reader.log")
    harness.behave("regions", regions={})
    monkeypatch.setattr(
        ocr_second_reader, "_reader_command",
        lambda: [sys.executable, str(stand_in), str(harness.behaviour_file), str(harness.log_file)],
    )
    monkeypatch.setattr(
        ocr_models, "installed_models",
        lambda cmd: (ocr_models.Model(name="eng", script="Latin", is_script_model=False, vertical=False),),
    )
    monkeypatch.setenv(ocr_second_reader.SETTING_ENV, "on")
    monkeypatch.setenv(ocr_models.ALWAYS_LANGS_ENV, "eng")
    monkeypatch.delenv(ocr_models.WORD_FLOOR_ENV, raising=False)
    monkeypatch.delenv(CLOUD_MODE_ENV, raising=False)
    ocr_second_reader.shutdown()
    yield harness
    ocr_second_reader.shutdown()


def _reading(*words: tuple[str, float]) -> OcrReading:
    return OcrReading(" ".join(word for word, _ in words), tuple(OcrWord(confidence, word) for word, confidence in words))


#: One word of three kept at the floor of 70: a kept share of a third.
POOR = _reading(("harbour", 90.0), ("lantern", 20.0), ("zyxqv", 10.0))
WELL = _reading(("harbour", 90.0), ("lantern", 85.0), ("repaired", 90.0))


def _read(reading: OcrReading = POOR, *, scene_frame: bool = False) -> ocr_second_reader.SecondRead | None:
    return ocr_second_reader.read_again(reading, Path("page.png"), tesseract_cmd="tesseract", scene_frame=scene_frame)


# --- The gate ---------------------------------------------------------------------------------------


def test_a_poorly_read_picture_is_read_again(reader: Harness) -> None:
    reader.regions(japanese=[(JAPANESE, 0.95)])

    result = _read()

    assert result is not None and result.text == JAPANESE
    assert reader.reads() == ["read japanese,cyrillic"]


def test_only_the_recognisers_whose_threshold_is_above_the_kept_share_read(reader: Harness) -> None:
    half = _reading(("harbour", 90.0), ("lantern", 20.0))  # kept share 0.5: above Japanese's 0.4, below Cyrillic's 0.6

    _read(half)

    assert reader.reads() == ["read cyrillic"]


@pytest.mark.parametrize(
    "case",
    [
        pytest.param({"reading": WELL}, id="a well read picture"),
        pytest.param({"reading": _reading()}, id="a picture with no recognised word"),
        pytest.param({"scene_frame": True}, id="a video scene frame"),
    ],
)
def test_these_pictures_never_start_the_reader_process(reader: Harness, case: dict) -> None:
    assert _read(**case) is None
    assert reader.starts() == 0


def test_a_picture_that_ocr_routes_by_script_never_starts_the_reader_process(reader: Harness, monkeypatch) -> None:
    monkeypatch.delenv(ocr_models.ALWAYS_LANGS_ENV)

    assert _read() is None
    assert reader.starts() == 0


def test_a_scanned_pdf_page_never_starts_the_reader_process(reader: Harness, tmp_path: Path, monkeypatch) -> None:
    Image = pytest.importorskip("PIL.Image")

    @contextmanager
    def render(_page):
        yield Image.new("L", (40, 20), 255)

    monkeypatch.setattr(extract, "_render_pdf_page", render)
    monkeypatch.setattr(extract, "_ocr_png", lambda source, *, combined=True, start=None: POOR)
    monkeypatch.setenv("EVERMATTER_TESSERACT_CMD", "tesseract")

    assert extract._ocr_pdf_page(SimpleNamespace(close=lambda: None)) == (POOR.text, False)
    assert reader.starts() == 0


# --- The replace decision -----------------------------------------------------------------------------


def _decide(reader: Harness, tesseract_text: str, **regions: list[tuple[str, float]]):
    found = {name: [ocr_second_reader.Region(text, score) for text, score in items] for name, items in regions.items()}
    return ocr_second_reader.decide(OcrReading(tesseract_text, ()), found, reader.entry)


def test_a_japanese_reading_replaces_text_tesseract_read_as_latin_letters(reader: Harness) -> None:
    winner = _decide(reader, "harbour lantern zyxqv", japanese=[(JAPANESE, 0.95)])

    assert winner is not None and winner.name == "japanese" and winner.text == JAPANESE


def test_a_poorly_read_cyrillic_page_gets_the_cyrillic_text(reader: Harness) -> None:
    winner = _decide(reader, "Привет мир ghbdtn", cyrillic=[(CYRILLIC, 0.9)])

    assert winner is not None and winner.name == "cyrillic"


def test_a_recogniser_does_not_replace_a_script_the_entry_does_not_let_it_replace(reader: Harness) -> None:
    assert _decide(reader, "harbour lantern zyxqv", cyrillic=[(CYRILLIC, 0.9)]) is None


def test_cyrillic_text_does_not_replace_a_japanese_reading(reader: Harness) -> None:
    assert _decide(reader, "東京タワーの展望台", cyrillic=[(CYRILLIC, 0.9)]) is None


@pytest.mark.parametrize("tesseract_text", ["हिन्दी भाषा में पाठ", "สวัสดีครับ ทดสอบข้อความ"], ids=["Devanagari", "Thai"])
def test_a_reading_that_tesseract_made_in_a_protected_script_keeps_its_text(reader: Harness, tesseract_text: str) -> None:
    assert _decide(reader, tesseract_text, japanese=[(JAPANESE, 0.95)]) is None


def test_a_picture_in_which_tesseract_read_no_letter_takes_the_second_readers_text(reader: Harness) -> None:
    assert _decide(reader, "1234 !!", japanese=[(JAPANESE, 0.95)]) is not None


def test_the_higher_scoring_candidate_replaces_when_two_may(reader: Harness) -> None:
    winner = _decide(reader, "", japanese=[(JAPANESE, 0.7)], cyrillic=[(CYRILLIC, 0.9)])

    assert winner is not None and winner.name == "cyrillic"


def test_a_few_stray_characters_do_not_replace_text(reader: Harness) -> None:
    assert _decide(reader, "harbour lantern", japanese=[("東京", 0.99)]) is None  # two letters, under the guard's four


def test_text_the_recogniser_scores_under_the_guard_does_not_replace(reader: Harness) -> None:
    assert _decide(reader, "harbour lantern", japanese=[(JAPANESE, 0.55)]) is None  # above the region floor, under 0.6


def test_one_stray_kana_does_not_make_chinese_text_japanese(reader: Harness) -> None:
    assert _decide(reader, "harbour lantern", japanese=[("這是一份中文文件的測試內容ー", 0.95)]) is None


def test_latin_output_keeps_tesseracts_text(reader: Harness) -> None:
    assert _decide(reader, "harbour lantern", japanese=[("harbour lantern repaired", 0.95)], cyrillic=[("harbour lantern", 0.9)]) is None


def test_a_region_under_the_region_floor_is_in_no_text(reader: Harness) -> None:
    winner = _decide(reader, "harbour lantern", japanese=[(JAPANESE, 0.95), ("残りのテキスト", 0.2)])

    assert winner is not None and winner.text == JAPANESE


# --- The text, the confidence and the label of a stored picture ---------------------------------------


def _picture_ocr(reader: Harness, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reading: OcrReading = POOR, *, scene_frame: bool = False):
    Image = pytest.importorskip("PIL.Image")
    picture = tmp_path / "label.png"
    Image.new("RGB", (60, 20), "white").save(picture)
    monkeypatch.setattr(extract, "_ocr_png", lambda source, *, combined=True, start=None: reading)
    monkeypatch.setenv("EVERMATTER_TESSERACT_CMD", "tesseract")
    return extract._ocr_image(picture, scene_frame=scene_frame)


def test_a_replaced_picture_stores_the_second_readers_text_and_all_of_tesseracts_outside_search(reader: Harness, tmp_path, monkeypatch) -> None:
    reader.regions(japanese=[(JAPANESE, 0.95), ("残りのテキスト", 0.2)])

    result = _picture_ocr(reader, tmp_path, monkeypatch)

    assert result.text == JAPANESE
    assert result.ocr.low_confidence_text == POOR.text  # the kept word "harbour" is withheld too
    assert result.ocr.confidence == POOR.confidence  # Tesseract's mean word confidence
    assert result.ocr.text_available is True
    assert ocr_text_available(engine_with_ocr_text(result.engine, result.ocr)) is True
    assert result.engine.startswith("tesseract+rapidocr-") and not result.engine.endswith(("-kept", "-stopped"))


def test_a_picture_that_keeps_tesseracts_text_is_labelled_kept(reader: Harness, tmp_path, monkeypatch) -> None:
    result = _picture_ocr(reader, tmp_path, monkeypatch)

    assert result.text == "harbour"
    assert result.ocr.low_confidence_text == "lantern zyxqv"
    assert result.engine.startswith("tesseract+rapidocr-") and result.engine.endswith("-kept")


def test_a_picture_the_gate_does_not_pass_keeps_the_label_tesseract(reader: Harness, tmp_path, monkeypatch) -> None:
    assert _picture_ocr(reader, tmp_path, monkeypatch, WELL).engine == "tesseract"
    assert reader.starts() == 0


def test_a_scene_frame_keeps_the_label_tesseract(reader: Harness, tmp_path, monkeypatch) -> None:
    assert _picture_ocr(reader, tmp_path, monkeypatch, scene_frame=True).engine == "tesseract"
    assert reader.starts() == 0


def test_the_worker_tells_image_ocr_which_pictures_are_scene_frames(vault: Path, monkeypatch) -> None:
    from evermatter import media_worker, preserve

    seen: list[dict] = []

    def extract_text(view, **kwargs):
        seen.append(kwargs)
        return extract.ExtractResult("", "image", "tesseract")

    monkeypatch.setattr(extract, "extract_text", extract_text)
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    for name, scene in (("photo.png", False), ("frame.png", True)):
        stub = preserve.preserve_bytes(vault, scope="Rental", category="image", filename=name, data=b"png-" + name.encode())
        sidecar = vault / stub.sidecar_path
        if scene:
            sidecar.write_text(sidecar.read_text(encoding="utf-8").replace("\n---\n", "\nparent_media: Rental/clips/demo.mp4\n---\n", 1), encoding="utf-8")
        media_worker.MediaWorker(vault, execution_mode="inline")._process(
            media_worker._Job(binary_path=vault / stub.path, sidecar_path=sidecar, media_type="image")
        )

    assert [bool(kwargs.get("scene_frame")) for kwargs in seen] == [False, True]


def _stored_picture(vault: Path, name: str, *, scene_frame: bool) -> tuple[Path, Path]:
    """A picture in the Evidence folder with its sidecar, as a video's scene frame when `scene_frame`."""
    from evermatter import preserve

    Image = pytest.importorskip("PIL.Image")
    picture = vault / "Knowledge Base" / "Evidence" / "Old" / "photos" / name
    picture.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (60, 20), "white").save(picture)
    sidecar, _created = preserve.ensure_media_sidecar(vault, picture)
    if scene_frame:
        sidecar.write_text(
            sidecar.read_text(encoding="utf-8").replace("\n---\n", "\nparent_media: Knowledge Base/Evidence/Old/clips/demo.mp4\n---\n", 1),
            encoding="utf-8",
        )
    return picture, sidecar


def _backfill_ready(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(extract, "_ocr_png", lambda source, *, combined=True, start=None: POOR)
    monkeypatch.setenv("EVERMATTER_TESSERACT_CMD", "tesseract")


def test_a_backfilled_picture_is_read_again_and_a_backfilled_scene_frame_is_not(reader: Harness, vault: Path, monkeypatch) -> None:
    from evermatter import backfill

    _backfill_ready(monkeypatch)
    photo, photo_sidecar = _stored_picture(vault, "photo.png", scene_frame=False)
    frame, frame_sidecar = _stored_picture(vault, "frame.png", scene_frame=True)

    backfill.backfill_media(vault, do_clip=False, log_fn=lambda *a, **k: None)

    assert reader.reads() == ["read japanese,cyrillic"]  # the photo's, and no second read for the frame
    assert "tesseract+rapidocr-" in photo_sidecar.read_text(encoding="utf-8")
    assert "extracted_by: ocr-v1:" in frame_sidecar.read_text(encoding="utf-8")  # Tesseract read it; no second reader label
    assert "rapidocr" not in frame_sidecar.read_text(encoding="utf-8")


def test_a_scene_frame_that_backfill_has_just_written_is_not_read_again(reader: Harness, vault: Path, monkeypatch) -> None:
    from evermatter import backfill

    _backfill_ready(monkeypatch)
    frame, frame_sidecar = _stored_picture(vault, "frame.png", scene_frame=True)

    backfill._ocr_new_scene_frames(vault, [(frame, frame_sidecar)], backfill.BackfillStats(), lambda *a, **k: None)

    assert reader.starts() == 0
    assert "extracted_by: ocr-v1:" in frame_sidecar.read_text(encoding="utf-8") and "rapidocr" not in frame_sidecar.read_text(encoding="utf-8")


# --- The limits ---------------------------------------------------------------------------------------


def test_two_gated_pictures_share_one_reader_process(reader: Harness) -> None:
    reader.regions(japanese=[(JAPANESE, 0.95)])

    _read()
    _read()

    assert reader.starts() == 1 and len(reader.reads()) == 2


@pytest.mark.parametrize(
    "behaviour",
    [
        pytest.param({"mode": "hang"}, id="a read that runs past the timeout"),
        pytest.param({"mode": "exit"}, id="a reader process that exits with an error"),
        pytest.param({"mode": "error"}, id="a reader process that replies with an error, as a recogniser's failure does"),
        pytest.param({"mode": "not-json"}, id="a reply that is not JSON"),
        pytest.param({"mode": "not-regions"}, id="a reply that is not a list of regions"),
        pytest.param({"mode": "oversize", "bytes": 2000}, id="a reply over the size bound"),
    ],
)
def test_a_stopped_read_keeps_tesseracts_text_and_the_next_picture_starts_a_new_reader_process(
    reader: Harness, monkeypatch: pytest.MonkeyPatch, behaviour: dict
) -> None:
    monkeypatch.setattr(ocr_second_reader, "MAX_REPLY_BYTES", 1000)
    reader.entry["timeout_seconds"] = 2.0
    reader.behave(**behaviour)

    stopped = _read()

    assert stopped is not None and stopped.text is None and stopped.engine.endswith("-stopped")
    assert stopped.engine.startswith("tesseract+rapidocr-")
    reader.regions(japanese=[(JAPANESE, 0.95)])
    after = _read()
    assert after is not None and after.text == JAPANESE
    assert reader.starts() == 2


def test_a_reader_process_that_fails_to_start_leaves_the_label_tesseract_and_is_not_respawned_for_each_picture(
    reader: Harness, tmp_path, monkeypatch
) -> None:
    reader.start_behaves(fails=True)

    first = _picture_ocr(reader, tmp_path, monkeypatch)
    second = _read()

    assert first.engine == "tesseract" and first.text == "harbour"
    assert second is None
    assert reader.starts() == 1

    reader.start_behaves()
    reader.regions(japanese=[(JAPANESE, 0.95)])
    monkeypatch.setattr(ocr_second_reader, "_RECHECK_SECONDS", 0.0)  # the time after which the start is tried again
    again = _read()
    assert again is not None and again.text == JAPANESE
    assert reader.starts() == 2


def test_the_reader_process_gets_its_own_time_to_load_its_models(reader: Harness) -> None:
    reader.entry["timeout_seconds"] = 1.0
    reader.start_behaves(delay=2.5)  # longer than a read may take, shorter than a start may
    reader.regions(japanese=[(JAPANESE, 0.95)])

    result = _read()

    assert result is not None and result.text == JAPANESE


def test_a_reader_process_that_does_not_finish_its_start_in_time_leaves_the_label_tesseract(reader: Harness) -> None:
    reader.entry["start_timeout_seconds"] = 1.0
    reader.start_behaves(delay=30)

    assert _read() is None
    assert reader.starts() == 1 and reader.reads() == []


def test_a_recogniser_that_becomes_runnable_joins_a_new_reader_process_after_the_recheck_time(reader: Harness, monkeypatch) -> None:
    served = media_models.artifact_spec(reader.entry)
    model_file = embedding_backend.artifact_dir(reader.entry["model"], served) / "cyrillic.onnx"
    kept = model_file.read_bytes()
    model_file.unlink()
    _read()
    assert reader.reads() == ["read japanese"]

    model_file.write_bytes(kept)
    monkeypatch.setattr(ocr_second_reader, "_RECHECK_SECONDS", 0.0)
    _read()

    assert reader.reads() == ["read japanese", "read japanese,cyrillic"] and reader.starts() == 2


def _process_picture(vault: Path, monkeypatch: pytest.MonkeyPatch, reading: OcrReading = POOR):
    """Run one image job through the worker with `reading` as the always-read pass's reading."""
    Image = pytest.importorskip("PIL.Image")
    import io

    from evermatter import media_jobs, media_worker, preserve

    monkeypatch.setattr(extract, "_ocr_png", lambda source, *, combined=True, start=None: reading)
    monkeypatch.setenv("EVERMATTER_TESSERACT_CMD", "tesseract")
    monkeypatch.delenv("EVERMATTER_DISABLE_MEDIA_EXTRACTION", raising=False)
    buffer = io.BytesIO()
    Image.new("RGB", (60, 20), "white").save(buffer, format="PNG")
    stub = preserve.preserve_bytes(vault, scope="Rental", category="image", filename="label.png", data=buffer.getvalue())
    store = media_jobs.MediaJobStore(vault)
    store.enqueue(media_jobs.MediaJob(binary_path=vault / stub.path, sidecar_path=vault / stub.sidecar_path, media_type="image"))
    job = store.claim_next()
    assert job is not None
    worker = media_worker.MediaWorker(vault, execution_mode="process")
    worker._process(job)
    [pending] = store.pending_results()
    worker._publish_parent_results([pending])
    return store, stub, pending


def test_a_replaced_picture_is_found_by_the_second_readers_words_and_not_by_tesseracts(reader: Harness, vault: Path, monkeypatch) -> None:
    from evermatter import preserve
    from evermatter.find import find

    reader.regions(japanese=[(JAPANESE, 0.95)])

    _store, stub, pending = _process_picture(vault, monkeypatch)

    page = (vault / stub.sidecar_path).read_text(encoding="utf-8")
    body = page.partition(preserve.LOW_CONFIDENCE_OCR_HEADING)
    assert JAPANESE in body[0] and "harbour" not in body[0]
    assert "harbour lantern zyxqv" in body[2]
    assert pending.payload["engine"].startswith("ocr-v1:1:tesseract+rapidocr-")
    assert [hit.path for hit in find(vault, query="展望台", mode="keyword")] == [stub.sidecar_path]
    assert find(vault, query="harbour", mode="keyword") == []


def test_a_stopped_picture_completes_and_queues_no_new_job(reader: Harness, vault: Path, monkeypatch) -> None:
    from evermatter import preserve

    reader.behave("exit")

    store, stub, pending = _process_picture(vault, monkeypatch)

    page = (vault / stub.sidecar_path).read_text(encoding="utf-8")
    assert "harbour" in page.partition(preserve.LOW_CONFIDENCE_OCR_HEADING)[0]
    assert pending.payload["engine"].endswith("-stopped")
    assert store.pending_jobs() == [] and store.next_pending() is None


# --- The pinned entry, its token and the label ---------------------------------------------------------


def test_the_shipped_entry_names_its_licence_sources() -> None:
    entry = media_models.model_spec(ocr_second_reader.KIND)

    assert all(source.startswith("https://") for source in entry["source"]["license_sources"])


@pytest.mark.parametrize(
    ("break_entry", "message"),
    [
        pytest.param(lambda e: e["recognisers"]["cyrillic"].update(script="Cyrk"), "Cyrk", id="a script code with a typo"),
        pytest.param(lambda e: e["recognisers"]["japanese"].update(replaceable_scripts=["Latn", "Latm"]), "Latm", id="a replaceable code with a typo"),
        pytest.param(lambda e: e["recognisers"]["japanese"].update(replaceable_scripts=["Latn", "Cyrl"]), "Cyrl", id="a script another recogniser reads"),
        pytest.param(lambda e: e["recognisers"]["japanese"].update(replaceable_scripts=["Hani"]), "Hani", id="Han"),
        pytest.param(
            lambda e: (e["recognisers"]["japanese"].update(replaceable_scripts=[]), e["recognisers"]["cyrillic"].update(script="Latn")),
            "no recogniser may own",
            id="a recogniser that owns Latin",
        ),
        pytest.param(lambda e: e["recognisers"]["japanese"].update(script="Hani"), "no recogniser may own", id="a recogniser that owns Han"),
        pytest.param(lambda e: e["recognisers"]["cyrillic"].pop("guard"), "guard", id="a recogniser without its guard"),
        pytest.param(lambda e: e["recognisers"]["cyrillic"].pop("characters"), "characters", id="an artifact recogniser without its character list"),
        pytest.param(lambda e: e["decision"].pop("kana_share"), "kana_share", id="a decision without its kana share"),
        pytest.param(lambda e: e.pop("start_timeout_seconds"), "start_timeout_seconds", id="an entry without its start timeout"),
    ],
)
def test_an_entry_that_breaks_a_design_rule_is_refused_where_it_is_read(reader: Harness, break_entry, message: str) -> None:
    entry = copy.deepcopy(reader.entry)
    media_models.check_entry(ocr_second_reader.KIND, entry)  # the entry as the fixture holds it is whole

    break_entry(entry)

    with pytest.raises(ValueError, match=message):
        media_models.check_entry(ocr_second_reader.KIND, entry)


def _token(reader: Harness, scripts: tuple[str, ...] = ("japanese", "cyrillic"), floor: float = 70.0) -> str:
    return ocr_second_reader.version_token(reader.entry, scripts, floor)


def test_the_version_token_changes_when_an_entry_value_the_enabled_scripts_or_the_word_floor_changes(reader: Harness) -> None:
    base = _token(reader)

    assert _token(reader, ("cyrillic",)) != base
    assert _token(reader, floor=60.0) != base
    reader.entry["recognisers"]["japanese"]["threshold"] = 0.45
    assert _token(reader) != base
    reader.entry["recognisers"]["japanese"]["threshold"] = 0.4
    reader.entry["decision"]["region_floor"] = 0.6
    assert _token(reader) != base


def test_the_version_token_ignores_the_limits(reader: Harness) -> None:
    base = _token(reader)
    reader.entry["timeout_seconds"] = 99.0
    reader.entry["threads"] = 4

    assert _token(reader) == base


def test_every_label_reads_as_image_ocr_fits_its_bytes_and_a_release_from_before_reads_it(reader: Harness) -> None:
    token = _token(reader)
    for outcome in ("replaced", "kept", "stopped"):
        label = ocr_second_reader.engine_label(token, outcome)
        for available in (True, False):
            marked = engine_with_ocr_text(label, OcrFacts(text_available=available))
            assert marked.startswith("ocr-v1:") and marked.endswith(label)
            assert len(marked.encode("utf-8")) <= MAX_EXTRACTION_ENGINE_BYTES
            assert ocr_text_available(marked) is available
    # An earlier release reads the OCR facts payload unchanged: no field is added for the second reader.
    payload = OcrFacts(confidence=61.5, low_confidence_text="harbour").as_payload()
    assert set(payload) == {"confidence", "low_confidence_text"}
    assert OcrFacts.from_payload(payload) == OcrFacts(confidence=61.5, low_confidence_text="harbour")


# --- The off switch and the install ---------------------------------------------------------------------


def test_an_unset_setting_changes_nothing(reader: Harness, tmp_path, monkeypatch) -> None:
    monkeypatch.delenv(ocr_second_reader.SETTING_ENV)

    result = _picture_ocr(reader, tmp_path, monkeypatch)

    assert result.engine == "tesseract" and result.text == "harbour" and reader.starts() == 0


def test_a_cloud_cell_ignores_the_setting(reader: Harness, monkeypatch) -> None:
    monkeypatch.setenv(CLOUD_MODE_ENV, "1")

    assert _read() is None
    assert reader.starts() == 0


def test_a_picture_with_the_reader_off_loads_no_entry(reader: Harness, monkeypatch) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(ocr_second_reader, "load_entry", lambda: loaded.append("entry") or reader.entry)
    monkeypatch.delenv(ocr_second_reader.SETTING_ENV)

    assert _read() is None
    assert loaded == []


def test_a_picture_on_a_cloud_cell_loads_no_entry(reader: Harness, monkeypatch) -> None:
    loaded: list[str] = []
    monkeypatch.setattr(ocr_second_reader, "load_entry", lambda: loaded.append("entry") or reader.entry)
    monkeypatch.setenv(CLOUD_MODE_ENV, "1")

    assert _read() is None
    assert loaded == []


def test_a_fault_in_the_second_reader_keeps_tesseracts_text_and_the_label_tesseract(reader: Harness, tmp_path, monkeypatch) -> None:
    def refuse() -> dict:
        raise ValueError("the entry is broken")

    monkeypatch.setattr(ocr_second_reader, "load_entry", refuse)

    result = _picture_ocr(reader, tmp_path, monkeypatch)

    assert result.engine == "tesseract" and result.text == "harbour"


def test_an_entry_that_ships_no_served_artifact_still_loads(monkeypatch) -> None:
    entry = copy.deepcopy(media_models.model_spec(ocr_second_reader.KIND))
    entry.pop("artifact")
    entry.pop("revision")  # `model_spec` adds the revision of the artifact it reads; the manifest holds none
    manifest = SimpleNamespace(joinpath=lambda _name: SimpleNamespace(read_text=lambda encoding: json.dumps({ocr_second_reader.KIND: entry})))
    monkeypatch.setattr(media_models, "files", lambda _package: manifest)

    loaded = ocr_second_reader.load_entry()

    assert "revision" not in loaded and loaded["recognisers"] == entry["recognisers"]


def test_without_a_served_artifact_the_recogniser_that_reads_from_it_does_not_run(reader: Harness) -> None:
    reader.entry.pop("artifact")
    reader.regions(japanese=[(JAPANESE, 0.95)])

    result = _read()

    assert reader.reads() == ["read japanese"]
    assert result is not None and result.text == JAPANESE


def test_a_list_naming_only_cyrillic_runs_no_japanese_recogniser(reader: Harness, monkeypatch) -> None:
    monkeypatch.setenv(ocr_second_reader.SETTING_ENV, "cyrillic")
    reader.regions(japanese=[(JAPANESE, 0.95)])

    result = _read()

    assert reader.reads() == ["read cyrillic"]
    assert result is not None and result.text is None


def test_a_setting_cannot_add_a_script_the_entry_does_not_ship(reader: Harness, monkeypatch) -> None:
    monkeypatch.setenv(ocr_second_reader.SETTING_ENV, "thai")

    assert _read() is None
    assert reader.starts() == 0


def test_without_the_extra_the_picture_keeps_the_label_tesseract(reader: Harness, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ocr_second_reader, "_installed_package", lambda: None)

    assert _picture_ocr(reader, tmp_path, monkeypatch).engine == "tesseract"
    assert reader.starts() == 0


def test_another_rapidocr_version_keeps_the_reader_off(reader: Harness, monkeypatch) -> None:
    monkeypatch.setattr(ocr_second_reader, "_installed_package", lambda: (Path("unused"), "9.9.9"))

    assert _read() is None
    assert reader.starts() == 0


def test_a_wheel_model_file_that_differs_from_the_entry_keeps_the_reader_off(reader: Harness) -> None:
    reader.entry["recognisers"]["japanese"]["model"]["sha256"] = "0" * 64

    assert _read() is None
    assert reader.starts() == 0


def test_a_missing_cyrillic_artifact_stops_only_that_recogniser(reader: Harness) -> None:
    # The entry's artifact has no asset digest, so the served-models release is out of reach and nothing is fetched.
    served = media_models.artifact_spec(reader.entry)
    (embedding_backend.artifact_dir(reader.entry["model"], served) / "cyrillic.onnx").unlink()
    reader.regions(japanese=[(JAPANESE, 0.95)])

    result = _read()

    assert reader.reads() == ["read japanese"]
    assert result is not None and result.text == JAPANESE


# --- The doctor ----------------------------------------------------------------------------------------


@pytest.fixture
def doctor_check(reader: Harness, monkeypatch: pytest.MonkeyPatch):
    from evermatter import doctor

    monkeypatch.setattr(extract, "resolve_tesseract_cmd", lambda: "tesseract")
    return doctor._check_ocr_second_reader


def test_the_doctor_passes_and_names_the_scripts_the_second_reader_reads(doctor_check) -> None:
    [check] = doctor_check()

    assert check.status == "pass" and "japanese, cyrillic" in check.message


def test_the_doctor_says_nothing_when_the_setting_is_unset_or_off(doctor_check, monkeypatch) -> None:
    monkeypatch.delenv(ocr_second_reader.SETTING_ENV)
    assert doctor_check() == []
    monkeypatch.setenv(ocr_second_reader.SETTING_ENV, "off")
    assert doctor_check() == []


def test_the_doctor_names_the_extra_when_it_is_missing(doctor_check, monkeypatch) -> None:
    monkeypatch.setattr(ocr_second_reader, "_installed_package", lambda: None)

    [check] = doctor_check()

    assert check.status == "warn" and ocr_second_reader.EXTRA in check.message and ocr_second_reader.EXTRA in check.remediation


def test_the_doctor_names_both_rapidocr_versions(doctor_check, reader: Harness, monkeypatch) -> None:
    monkeypatch.setattr(ocr_second_reader, "_installed_package", lambda: (Path("unused"), "9.9.9"))

    [check] = doctor_check()

    assert check.status == "warn" and "9.9.9" in check.message and reader.entry["rapidocr"]["version"] in check.message


def test_the_doctor_names_the_model_file_whose_sha256_differs(doctor_check, reader: Harness) -> None:
    reader.entry["recognisers"]["japanese"]["model"]["sha256"] = "0" * 64

    [check] = doctor_check()

    assert check.status == "warn" and "rec.onnx" in check.message and "differs" in check.message


def test_the_doctor_warns_about_a_missing_artifact_without_downloading_it(doctor_check, reader: Harness) -> None:
    served = media_models.artifact_spec(reader.entry)
    (embedding_backend.artifact_dir(reader.entry["model"], served) / "artifact.json").unlink()

    [check] = doctor_check()

    assert check.status == "warn" and "artifact" in check.message and "cyrillic" in check.message
    # The fallback names the value that keeps the script that still runs.
    assert check.remediation.endswith("to `japanese`.")


def test_warm_fetches_a_missing_artifact_so_the_doctor_then_passes(doctor_check, reader: Harness, monkeypatch, capsys) -> None:
    from evermatter.__main__ import _warm_main

    # A lexical-only install loads no search models; the second reader still needs its artifact.
    monkeypatch.setenv("EVERMATTER_DISABLE_EMBEDDINGS", "1")
    marker = embedding_backend.artifact_dir(reader.entry["model"], media_models.artifact_spec(reader.entry)) / "artifact.json"
    kept = marker.read_bytes()
    marker.unlink()
    fetched, installed = [], media_models.ensure_media_model

    def download(kind):  # stands in for the served-models download, which no test reaches
        fetched.append(kind)
        marker.write_bytes(kept)
        return installed(kind)

    monkeypatch.setattr(media_models, "ensure_media_model", download)
    assert doctor_check()[0].status == "warn"

    assert _warm_main([]) == 0
    assert "second OCR reader models: ready" in capsys.readouterr().out
    assert fetched == [ocr_second_reader.KIND]
    assert [check.status for check in doctor_check()] == ["pass"]


def test_the_doctor_says_when_the_entry_ships_no_artifact_for_a_recogniser_that_needs_one(doctor_check, reader: Harness) -> None:
    reader.entry.pop("artifact")

    [check] = doctor_check()

    assert check.status == "warn" and "cyrillic" in check.message and "no served artifact" in check.message


def test_the_doctor_names_the_runtime_modules_the_extra_installs_when_one_is_missing(doctor_check, monkeypatch) -> None:
    monkeypatch.setattr(ocr_second_reader, "_missing_runtime_modules", lambda: ["onnxruntime"])

    [check] = doctor_check()

    assert check.status == "warn" and "onnxruntime" in check.message and ocr_second_reader.EXTRA in check.remediation


def test_a_picture_keeps_the_label_tesseract_when_a_runtime_module_is_missing(reader: Harness, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(ocr_second_reader, "_missing_runtime_modules", lambda: ["cv2"])

    assert _picture_ocr(reader, tmp_path, monkeypatch).engine == "tesseract"
    assert reader.starts() == 0


def test_the_doctor_warns_for_each_script_name_the_entry_does_not_ship(doctor_check, monkeypatch) -> None:
    monkeypatch.setenv(ocr_second_reader.SETTING_ENV, "japanese,thai,hebrew")

    checks = doctor_check()

    assert [check.status for check in checks] == ["warn", "warn", "pass"]
    assert "'thai'" in checks[0].message and "'hebrew'" in checks[1].message
    assert "japanese" in checks[2].message and "thai" not in checks[2].message


def test_the_doctor_names_the_always_read_setting_when_the_list_does_not_apply(doctor_check, monkeypatch) -> None:
    monkeypatch.delenv(ocr_models.ALWAYS_LANGS_ENV)

    [check] = doctor_check()

    assert check.status == "warn" and ocr_models.ALWAYS_LANGS_ENV.removeprefix("EVERMATTER_") in check.remediation


def test_the_doctor_warns_that_a_cloud_cell_ignores_the_setting(doctor_check, monkeypatch) -> None:
    monkeypatch.setenv(CLOUD_MODE_ENV, "1")

    checks = doctor_check()

    assert checks and all(check.status == "warn" for check in checks)
    assert any("Cloud cell" in check.message for check in checks)


# --- The install -------------------------------------------------------------------------------------------


def test_no_extra_the_cloud_image_installs_pulls_in_rapidocr() -> None:
    import re
    import tomllib

    root = Path(__file__).resolve().parents[1]
    extras = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]["optional-dependencies"]
    dockerfile = (root / "Dockerfile").read_text(encoding="utf-8")
    # The two flag shapes the Dockerfile installs extras with: `--extra NAME` for uv export and `.[NAME]` for uv pip.
    installed = set(re.findall(r"--extra ([\w-]+)", dockerfile)) | set(re.findall(r'"\.\[([\w,-]+)\]"', dockerfile))
    installed = {name for group in installed for name in group.split(",")}
    assert {"embeddings", "media-cpu"} <= installed  # the scan found the install lines, so the closure below is not empty

    closure: set[str] = set()
    pending = list(installed)
    while pending:
        name = pending.pop()
        if name not in closure:
            closure.add(name)
            pending += re.findall(r"evermatter\[([\w-]+)\]", " ".join(extras[name]))  # an extra that includes another extra

    requirements = [requirement for name in closure for requirement in extras[name]]
    assert ocr_second_reader.EXTRA not in closure
    assert not any(requirement.lower().startswith("rapidocr") for requirement in requirements)
