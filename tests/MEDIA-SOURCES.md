# Public speech fixture sources

The speech fixtures verify the offline audio and video extraction boundary.
They are exposed integration fixtures, not held-out quality or model-selection data.

## Source and licence

Google FLEURS supplies the English validation recording under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/).
The [pinned dataset](https://huggingface.co/datasets/google/fleurs/tree/70bb2e84b976b7e960aa89f1c648e09c59f894dd) provides the recording and its transcript.
The [dataset card](https://huggingface.co/datasets/google/fleurs/blob/70bb2e84b976b7e960aa89f1c648e09c59f894dd/README.md) records the licence.

- Dataset: `google/fleurs`; configuration: `en_us`; split: `validation`.
- Dataset revision: `70bb2e84b976b7e960aa89f1c648e09c59f894dd`.
- Source utterance ID: `1530`; zero-based Parquet row: `31`.
- Source audio member: `11030046932175288954.wav`.
- Source audio bytes SHA-256: `3f5c0411675dc52be329d9fb9da5d971220a15d60b41e99f775a7170af3c062c`.
- Source Parquet: `parquet-data/en_us/validation-00000-of-00001.parquet`.
- Source Parquet SHA-256: `7c3eeb11a9597bd52cdc1b0d637e85389fe094cfd8763913e7bf4fdf7a853959`.

## Derived fixtures

`sample.wav` copies the verified PCM16 validation cache without another audio change.
The cache preserves the original rate and samples within one PCM16 quantisation unit.
It contains 78720 mono samples at 16000 Hz, for 4.92 seconds.

`sample.mkv` contains that same audio as lossless PCM16 and five generated grey frames.
PyAV 18.1.0 encoded the 64 by 64 pixel frames with the native CPU MPEG-4 encoder at one frame per second.
The decoded video audio matches all 78720 WAV samples exactly.
No model produced or selected the expected phrase in `fixtures/media-samples/expected.json`.
That phrase is a contiguous substring of the publisher's transcript.

| Fixture | Bytes | SHA-256 |
|---|---:|---|
| `sample.wav` | 157484 | `c8b37e1bd791f59dd3f3584ae71e40badc3ab9cce9329523ecc0f95c3705c53f` |
| `sample.mkv` | 158879 | `e8734145296706cc1fb296d1a9d95e94c49d00e7d640346b5c7957b48f8fa1f9` |

## Three-language speech fixture

`fixtures/media-samples/speech-languages.ogg` checks that the speech engines name the language of each stretch of a recording that changes language.
It is an exposed integration fixture, not held-out quality or model-selection data.

- Dataset: `google/fleurs`, under [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); revision `70bb2e84b976b7e960aa89f1c648e09c59f894dd`.
- Split: the FLEURS `dev` split, which the Hugging Face Parquet files name `validation`. No `test` utterance is used.
- Source files: `data/<configuration>/dev.tsv` and `data/<configuration>/audio/dev.tar.gz` of each configuration below.
- German (`de_de`, passage 0-53 s): utterance IDs `1616`, `1551`, `1512`, `1555`, `1564`.
- Greek (`el_gr`, passage 55-105 s): utterance IDs `1558`, `1518`, `1561`, `1519`, `1583`.
- French (`fr_fr`, passage 107-161 s): utterance IDs `1646`, `1589`, `1529`, `1598`, `1533`.

Each passage holds five utterances in source order, with 0.6 s of silence between them and 1.5 s between passages.
Every utterance is decoded to 16 kHz mono and joined as float samples, then encoded once as Ogg Opus at 24 kbit/s with PyAV 18.1.0 (libopus).
The file holds 162.4 s of audio, 443012 bytes.
The lossy encoding is part of the fixture: both engines read the encoded file.
Each expected phrase in `fixtures/media-samples/expected.json` is a contiguous substring of the publisher's transcript of its passage's middle utterance.
The author chose the substring after one engine's first reading of the clip, to avoid proper names, compound words that the engines spell differently, and apostrophes, which the lexical presence check does not match.
No model wrote any phrase.

| Fixture | Bytes | SHA-256 |
|---|---:|---|
| `speech-languages.ogg` | 443012 | `84ca2805cd0954463bc76b30aacb9c90a353edbed79e142dc86a7c6bf2d4cbac` |

## Image vector fixture

`fixtures/clip/photo.jpg` checks that the image tower keeps the stored vector space.
It is an integration fixture, not image-retrieval quality data.

- Source: [File:Bicycle 02.jpg](https://commons.wikimedia.org/wiki/File:Bicycle_02.jpg) on Wikimedia Commons, under [CC0 1.0](https://creativecommons.org/publicdomain/zero/1.0/).
- Derivation: the 1024-pixel Commons thumbnail was downscaled to 320 by 240 pixels with Lanczos and saved as JPEG quality 85.
- Fixture SHA-256: `1a1ddebc7024ad83adb264b431b50be93455774c817c19c2a1dd4f1d42041900`.

`fixtures/clip/reference.json` holds the fixture's 512-dimensional vector from the sentence-transformers `clip-ViT-B-32` model on CPU, rounded to seven decimals.
The Cloud image gate requires its ONNX image tower to reproduce that vector at cosine 0.9999 or above.
