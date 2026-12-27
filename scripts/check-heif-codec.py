"""Fail unless this image decodes a HEIC photo with its own decode-only libheif.

Usage: python check-heif-codec.py <sample.heic> <library directory>

The image builds run this with networking off, in every image that reads HEIC. It prints
the versions of the libraries that the process loaded, opens the sample through the
product's own decoder, and fails when

- libheif or libde265 is older than its entry in MINIMUM,
- libheif offers an encoder, or a decoder other than libde265,
- libheif or libde265 was loaded from anywhere but <library directory>, where a user can
  replace them, or
- the installed packages hold a library of the PyPI pillow-heif wheel, or x265 or x264. That
  wheel has the same name and version as the image's own build, and its metadata names only
  its BSD licence, so neither the package list nor the licence check tells the two apart.
"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

MINIMUM = {"libheif": (1, 23, 7), "libde265": (1, 1, 3)}
# libheif always lists its own writer of region masks as an encoder. It compresses nothing.
REGION_MASK_WRITER = "mask"


def problems(info: dict, versions: dict[str, str], loaded: list[Path], directory: Path, bundled: list[Path]) -> list[str]:
    """What is wrong with the codecs in `info`, the library `versions`, and the files in `loaded` and `bundled`."""
    found = []
    for name, minimum in MINIMUM.items():
        if tuple(int(part) for part in versions[name].split(".")) < minimum:
            found.append(f"{name} {versions[name]} is older than {'.'.join(map(str, minimum))}")
    encoders = sorted(set(info["encoders"]) - {REGION_MASK_WRITER})
    if encoders:
        found.append(f"libheif holds encoders: {', '.join(encoders)}")
    if sorted(info["decoders"]) != ["libde265"]:
        found.append(f"libheif's decoders are {sorted(info['decoders'])}, not libde265 alone")
    for name in MINIMUM:
        paths = [path for path in loaded if path.name.startswith(f"{name}.so")]
        if [path.parent for path in paths] != [directory]:
            found.append(f"{name} was not loaded once from {directory}, but from {[str(path) for path in paths]}")
    if bundled:
        found.append(f"the installed packages hold {', '.join(map(str, bundled))}")
    return found


def bundled_libraries(packages: Path) -> list[Path]:
    """The files under `packages` that only the PyPI pillow-heif wheel or an encoder brings."""
    return sorted(
        path.relative_to(packages) for path in packages.rglob("*")
        if path.parent.name == "pillow_heif.libs" or path.name.startswith(("libx264", "libx265"))
    )


def loaded_libraries() -> list[Path]:
    """The shared libraries that this process has mapped."""
    lines = Path("/proc/self/maps").read_text(encoding="utf-8").splitlines()
    fields = (line.split(maxsplit=5) for line in lines)
    return sorted({Path(field[5]) for field in fields if len(field) == 6 and ".so" in field[5]})


def libde265_version(loaded: list[Path]) -> str:
    """The version that the loaded libde265 itself reports; 0 when none is loaded under that name."""
    paths = [path for path in loaded if path.name.startswith("libde265")]
    if not paths:
        return "0"
    library = ctypes.CDLL(str(paths[0]))
    library.de265_get_version.restype = ctypes.c_char_p
    return library.de265_get_version().decode("ascii")


def main(sample: Path, directory: Path) -> int:
    import pillow_heif

    from evermatter.image_codecs import open_image

    info, loaded = pillow_heif.libheif_info(), loaded_libraries()
    versions = {"libheif": pillow_heif.libheif_version(), "libde265": libde265_version(loaded)}
    print(f"pillow-heif {pillow_heif.__version__}: libheif {versions['libheif']}, libde265 {versions['libde265']}, "
          f"decoders {sorted(info['decoders'])}, encoders {sorted(info['encoders'])}")
    found = problems(info, versions, loaded, directory.resolve(), bundled_libraries(Path(pillow_heif.__file__).parents[1]))
    if not found:  # the product refuses to open a photo with an older libheif
        with open_image(sample) as image:
            image.load()
            size, extrema = image.size, image.convert("L").getextrema()
        if extrema[0] == extrema[1]:
            found.append(f"{sample.name} decoded to one flat colour")
    for problem in found:
        print(f"FAIL {problem}", file=sys.stderr)
    if not found:
        print(f"ok {sample.name} {size[0]}x{size[1]}")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(Path(sys.argv[1]), Path(sys.argv[2])))
