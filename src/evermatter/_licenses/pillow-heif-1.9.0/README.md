# Image codec distribution notices

Evermatter's `image-codecs` extra installs `pillow-heif` 1.9 or later, below 2, and Pillow 13.0.0 or later.
The Python wrapper uses BSD-3-Clause.
The adjacent `LICENSE.txt` and `LICENSES_bundled.txt` preserve the notices of the 1.9.0 wheel unchanged.

The container images do not ship this wheel. They build `pillow-heif` from source without an encoder, and the notices of that build are in the image under `/usr/share/doc/heif-lgpl/`.

The PyPI wheels of 1.9.0 bundle these native libraries.
Evermatter only decodes HEIF and never calls the x265 encoder.

| Library | Version | Upstream wheel notice | Corresponding source |
| --- | --- | --- | --- |
| libheif | 1.23.7 | LGPLv3 | https://github.com/strukturag/libheif/tree/v1.23.7 |
| libde265 | 1.1.3 | LGPLv3 | https://github.com/strukturag/libde265/tree/v1.1.3 |
| x265 | 4.3 | GPLv2 | https://github.com/Multicorewareinc/x265/tree/4.3 |

The Windows wheels also bundle the MinGW-w64 runtime, which `LICENSES_bundled.txt` lists.
These licence facts do not establish patent clearance.

The Python source and release files are available from https://github.com/bigcat88/pillow_heif and https://pypi.org/project/pillow-heif/1.9.0/.
