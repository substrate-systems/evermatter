"""The reader process of the second OCR reader: RapidOCR on ONNX Runtime, one detector pass for every recogniser.

`python -m evermatter.ocr_second_reader_process` loads its models once and then reads one picture at a time, so
a stop that works on every platform is the media child killing this process (`ocr_second_reader`). It
speaks one JSON object per line on its standard streams and exits when the media child closes its input.

1. The first input line is the configuration: the detector and each recogniser's model path, character
   list, RapidOCR model selection, the side limit and the thread count. The reply is `{"ready": true}`.
2. Each later line is `{"image": PATH, "recognisers": [NAME, ...]}`. The reply is
   `{"regions": {NAME: [{"text": ..., "score": ...}, ...]}}`, each recogniser's regions in the
   detector's order.

A reply may add `peak_rss_kib`: the process's peak resident memory so far in KiB, by the stage that last
ended, in the order the stages first ended. The stages are `load:<model>` for each model's load and
`read:<model>` for the detector's and each recogniser's read of a picture, where `<model>` is `detector` or
a recogniser's name. The load proof (task 4 of `add-ocr-second-reader`) drives this process directly and
reads that field from each reply; the media child does not keep it.
RapidOCR gets every path explicitly, so it never downloads a model, and the text-direction classifier is
never loaded. The detector pass calls RapidOCR methods that are not public API, which is why
`ocr_second_reader` refuses any RapidOCR version other than the entry's.
"""

from __future__ import annotations

import copy
import json
import os
import sys
from typing import Any

#: RapidOCR's own text score is applied by the caller, from the entry, so it keeps every region here.
_KEEP_EVERY_REGION = 0.0


def _peak_rss_kib() -> int | None:
    """Peak resident memory so far in KiB; None where the platform offers no cheap reading."""
    try:
        import resource
    except ImportError:  # Windows has no `resource`
        return None
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    return peak // 1024 if sys.platform == "darwin" else peak  # macOS counts bytes, Linux KiB


class Reader:
    """RapidOCR with one detector shared by several recognisers, as the screens ran it."""

    def __init__(self, config: dict[str, Any]) -> None:
        import cv2
        from rapidocr import LangRec, ModelType, OCRVersion, RapidOCR

        cv2.setNumThreads(1)
        self.memory: dict[str, int | None] = {}
        self.engines: dict[str, Any] = {}
        for name, rec in config["recognisers"].items():
            params: dict[str, Any] = {
                "Global.use_cls": False,
                "Global.text_score": _KEEP_EVERY_REGION,
                "Global.log_level": "error",
                "Global.max_side_len": config["side_limit"],
                "EngineConfig.onnxruntime.intra_op_num_threads": config["threads"],
                "EngineConfig.onnxruntime.inter_op_num_threads": 1,
                "EngineConfig.onnxruntime.use_cuda": False,
                "Det.model_path": config["detector"],
                "Rec.model_path": rec["model"],
                "Rec.lang_type": LangRec(rec["lang_type"]),
                "Rec.ocr_version": OCRVersion(rec["ocr_version"]),
                "Rec.model_type": ModelType(rec["model_type"]),
            }
            if rec.get("characters"):
                params["Rec.rec_keys_path"] = rec["characters"]
            engine = RapidOCR(params=params)
            engine._load_rec_model()
            self.engines[name] = engine
            self.memory[f"load:{name}"] = _peak_rss_kib()
        self.detector = next(iter(self.engines.values()))
        self.detector._load_det_model()  # one detector, shared by every recogniser
        self.memory["load:detector"] = _peak_rss_kib()

    def read(self, image: str, names: list[str]) -> dict[str, list[dict[str, Any]]]:
        from rapidocr.ch_ppocr_cls import TextClsOutput
        from rapidocr.main import RapidOCRError

        original = self.detector.load_img(image)
        prepared, operations = self.detector.preprocess_img(original)
        try:
            crops, detected = self.detector.detect_and_crop(prepared, operations)
        except RapidOCRError:  # no text region is a result, not a failure
            crops, detected = [], None
        self.memory["read:detector"] = _peak_rss_kib()
        regions: dict[str, list[dict[str, Any]]] = {}
        for name in names:
            regions[name] = []
            if not crops:
                continue
            engine = self.engines[name]
            # A RapidOCRError here is a recogniser failing, not a picture without text: it stops the read.
            recognised = engine.recognize_txt(crops)
            result = engine.build_final_output(
                original, copy.deepcopy(detected), TextClsOutput(), recognised, list(crops), copy.deepcopy(operations)
            )
            texts = list(getattr(result, "txts", None) or [])
            scores = [float(score) for score in (getattr(result, "scores", None) or [])]
            regions[name] = [{"text": text, "score": score} for text, score in zip(texts, scores, strict=True)]
            self.memory[f"read:{name}"] = _peak_rss_kib()
        return regions


def _memory(reader: Reader) -> dict[str, Any]:
    known = {stage: peak for stage, peak in reader.memory.items() if peak is not None}
    return {"peak_rss_kib": known} if known else {}


def main() -> int:
    # The reply channel is a copy of the original standard output; whatever a library prints afterwards goes to stderr.
    channel = os.fdopen(os.dup(sys.stdout.fileno()), "wb")
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())

    def reply(payload: dict[str, Any]) -> None:
        channel.write(json.dumps(payload, separators=(",", ":")).encode("ascii") + b"\n")
        channel.flush()

    requests = sys.stdin.buffer
    first = requests.readline()
    if not first:
        return 0
    try:
        reader = Reader(json.loads(first))
    except Exception as error:  # noqa: BLE001 - the media child reads the reason from the reply
        reply({"error": f"{type(error).__name__}: {error}"})
        return 1
    reply({"ready": True, **_memory(reader)})
    for line in iter(requests.readline, b""):
        try:
            request = json.loads(line)
            regions = reader.read(request["image"], request["recognisers"])
        except Exception as error:  # noqa: BLE001 - one picture's failure stops that read, reported to the media child
            reply({"error": f"{type(error).__name__}: {error}"})
            return 1
        reply({"regions": regions, **_memory(reader)})
    return 0


if __name__ == "__main__":
    sys.exit(main())
