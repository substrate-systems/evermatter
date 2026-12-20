"""The measurement an agent that cannot hear can read: a spectrogram, band energies and levels (serve-media-moments D7).

Pure arithmetic on decoded samples; `audio_read` decodes them. Every level is in dBFS by the AES17 convention: a
full-scale sine reads 0 dBFS as its peak, its RMS level, its spectrogram line and its band energy alike, so the
image and the numbers agree. The measurement names no instrument, genre or quality grade.
"""

from __future__ import annotations

import dataclasses
import io
import math

import numpy as np

# The spectrogram's fixed level scale. A fixed scale lets a model compare two images; the floor sits below the
# quantisation noise of 16-bit audio, so a 16-bit file's empty band reads as the floor's colour.
SCALE_TOP_DBFS = 0.0
SCALE_FLOOR_DBFS = -120.0
# The spectrogram's window gives bins near this width at any sample rate (D7).
SPECTROGRAM_BIN_HZ = 10.0
# The band transform's bins are at most this wide, so the 20 Hz band (about 4.6 Hz wide) holds several bins.
BAND_BIN_HZ = 1.0
# IEC 61260-1 base-10 bands: the exact midband frequency of band x is 1000 * 10**(x/10) Hz, its edges a factor of
# 10**(1/20) either side. Bands -17 (20 Hz) to 13 (20 kHz) cover the range D7 names.
FIRST_BAND, LAST_BAND = -17, 13
# The nominal midband name of each band is the R10 preferred number (ISO 3, which IEC 61260-1 uses) for its
# exact frequency. R10 rounds by convention, not by a formula (3.15, not 3.16), so the ten mantissas are listed.
R10_MANTISSAS = (1.0, 1.25, 1.6, 2.0, 2.5, 3.15, 4.0, 5.0, 6.3, 8.0)

# The colour map: dark and cool for quiet, bright and warm for loud, rising in lightness at every step so a model
# can rank two levels by brightness alone. Anchor colours, interpolated linearly.
_COLOUR_ANCHORS = ((0, 0, 4), (40, 11, 84), (101, 21, 110), (159, 42, 99), (212, 72, 66), (245, 125, 21),
                   (250, 193, 39), (252, 255, 164))
_LEVELS = 240  # palette entries for the level colours; the rest draw the frame and the labels
_WHITE, _BLACK, _GREY = 250, 251, 252


@dataclasses.dataclass(frozen=True)
class Band:
    nominal_hz: float  # an int where the name is whole (1000, not 1000.0)
    low_hz: float
    high_hz: float
    dbfs: tuple[float | None, ...]  # one per channel; None when the band holds no energy or no transform bin


@dataclasses.dataclass(frozen=True)
class Levels:
    peak_dbfs: tuple[float | None, ...]  # sample peak per channel; None for digital silence
    rms_dbfs: tuple[float | None, ...]


@dataclasses.dataclass(frozen=True)
class Spectrogram:
    png: bytes
    width: int
    height: int
    # The plot inside the image, in pixels (left, top, right, bottom), right and bottom exclusive. The frequency
    # axis runs from 0 Hz at the bottom row to `nyquist_hz` at the top row, linearly.
    plot: tuple[int, int, int, int]
    nyquist_hz: float
    window_samples: int


def _dbfs(mean_square: float) -> float | None:
    """AES17 dBFS of a mean square: a full-scale sine (mean square 1/2) reads 0. None for none at all."""
    return None if mean_square <= 0 else round(10.0 * math.log10(2.0 * mean_square), 1)


def levels(samples: np.ndarray) -> Levels:
    """Each channel's sample peak and RMS level. `samples` is float, shape (channels, frames), full scale 1.0."""
    peaks = []
    rms = []
    for channel in samples:
        peak = float(np.max(np.abs(channel))) if channel.size else 0.0
        # The peak of a full-scale sine is 1.0: 0 dBFS, as its RMS level reads by AES17.
        peaks.append(None if peak <= 0 else round(20.0 * math.log10(peak), 1))
        rms.append(_dbfs(float(np.mean(np.square(channel, dtype=np.float64)))) if channel.size else None)
    return Levels(tuple(peaks), tuple(rms))


def band_edges(sample_rate: int) -> list[tuple[float, float, float]]:
    """(nominal, low, high) Hz of each one-third-octave band whose nominal centre lies below the Nyquist frequency.

    A band that straddles the Nyquist frequency keeps its name: no content can lie above that frequency, so the band
    measures all that the file can hold in it.
    """
    nyquist = sample_rate / 2.0
    bands = []
    for x in range(FIRST_BAND, LAST_BAND + 1):
        exact = 1000.0 * 10.0 ** (x / 10.0)
        decade, step = divmod(x, 10)
        nominal = round(1000.0 * 10.0**decade * R10_MANTISSAS[step], 3)
        nominal = int(nominal) if nominal.is_integer() else nominal
        if nominal >= nyquist:
            break
        bands.append((nominal, exact * 10.0 ** (-1 / 20), exact * 10.0 ** (1 / 20)))
    return bands


def bands(samples: np.ndarray, sample_rate: int) -> tuple[list[Band], float]:
    """Each band's RMS level per channel over the whole range, and the transform's bin width in Hz.

    Its own transform: Hann-windowed segments with bins at most `BAND_BIN_HZ` wide, averaged (Welch), so the lowest
    bands hold several bins; a range shorter than one segment is one segment, and its bins are wider. By Parseval,
    the bins of a band sum to the mean square of the signal within it.
    """
    frames = samples.shape[1]
    segment = min(frames, 2 ** math.ceil(math.log2(sample_rate / BAND_BIN_HZ)))
    hop = max(1, segment // 2)
    starts = list(range(0, frames - segment + 1, hop))
    if starts[-1] + segment < frames:
        starts.append(frames - segment)  # the tail the hop leaves out
    # A Hann window of a few samples is mostly zeros; a range that short gets a rectangular one.
    window = np.hanning(segment) if segment >= 16 else np.ones(segment)
    window_power = float(np.sum(window**2))
    freqs = np.fft.rfftfreq(segment, 1.0 / sample_rate)
    # One-sided: every bin but DC and (for an even segment) the Nyquist bin stands for two.
    fold = np.full(freqs.size, 2.0)
    fold[0] = 1.0
    if segment % 2 == 0:
        fold[-1] = 1.0
    edges = band_edges(sample_rate)
    per_band = [np.flatnonzero((freqs >= low) & (freqs < high)) for _nominal, low, high in edges]
    levels_by_channel = []
    for channel in samples:
        power = np.zeros(freqs.size)
        for start in starts:
            power += np.abs(np.fft.rfft(channel[start:start + segment] * window)) ** 2
        mean_square = power * fold / (len(starts) * segment * window_power)
        levels_by_channel.append([_dbfs(float(mean_square[bins].sum())) if bins.size else None
                                  for bins in per_band])
    result = [Band(nominal, low, high, tuple(channel[index] for channel in levels_by_channel))
              for index, (nominal, low, high) in enumerate(edges)]
    return result, sample_rate / segment


def _colour(level_dbfs: float) -> tuple[int, int, int]:
    """The RGB colour of a level on the fixed scale."""
    share = min(1.0, max(0.0, (level_dbfs - SCALE_FLOOR_DBFS) / (SCALE_TOP_DBFS - SCALE_FLOOR_DBFS)))
    position = share * (len(_COLOUR_ANCHORS) - 1)
    low = min(int(position), len(_COLOUR_ANCHORS) - 2)
    part = position - low
    return tuple(round(a + (b - a) * part) for a, b in zip(_COLOUR_ANCHORS[low], _COLOUR_ANCHORS[low + 1],
                                                            strict=True))


def level_colour(level_dbfs: float) -> tuple[int, int, int]:
    """The colour the spectrogram draws for `level_dbfs`, after its palette's rounding."""
    return _colour(_palette_level(_level_index(np.array([level_dbfs]))[0]))


def _level_index(level_db: np.ndarray) -> np.ndarray:
    share = np.clip((level_db - SCALE_FLOOR_DBFS) / (SCALE_TOP_DBFS - SCALE_FLOOR_DBFS), 0.0, 1.0)
    return np.round(share * (_LEVELS - 1)).astype(np.uint8)


def _palette_level(index: int) -> float:
    return SCALE_FLOOR_DBFS + (SCALE_TOP_DBFS - SCALE_FLOOR_DBFS) * index / (_LEVELS - 1)


def _power_columns(mono_power_of, frames: int, window: int, columns: int) -> np.ndarray:
    """Power spectra at `columns` evenly spaced window positions, shape (bins, columns)."""
    positions = np.round(np.linspace(0, max(0, frames - window), columns)).astype(int)
    unique, inverse = np.unique(positions, return_inverse=True)
    spectra = np.empty((window // 2 + 1, unique.size))
    for at in range(0, unique.size, 128):  # batches bound the memory of one 60-second range
        spectra[:, at:at + 128] = mono_power_of(unique[at:at + 128]).T
    return spectra[:, inverse]


def spectrogram(samples: np.ndarray, sample_rate: int, start_sec: float, *, longest_edge: int) -> Spectrogram:
    """A PNG spectrogram of `samples`: time across from `start_sec`, a linear frequency axis from 0 to Nyquist.

    The level of each pixel is the loudest bin it covers, averaged over the channels' power, on the fixed dBFS
    scale, so a narrow tone stays visible when many bins share one row. Axes are labelled in seconds of the file
    and in kHz; a colour bar labels the dBFS scale.
    """
    from PIL import Image, ImageDraw, ImageFont

    channels, frames = samples.shape
    window = max(16, 2 ** round(math.log2(sample_rate / SPECTROGRAM_BIN_HZ)))
    if frames < window:
        samples = np.pad(samples, ((0, 0), (0, window - frames)))
    hann = np.hanning(window)
    # A full-scale sine's bin magnitude is sum(hann) / 2; dividing by that reads it as 0 dBFS.
    gain = (np.sum(hann) / 2.0) ** 2

    def mono_power_of(positions: np.ndarray) -> np.ndarray:
        power = np.zeros((positions.size, window // 2 + 1))
        offsets = positions[:, None] + np.arange(window)[None, :]
        for channel in samples:
            power += np.abs(np.fft.rfft(channel[offsets] * hann, axis=1)) ** 2
        return power / (channels * gain)

    font_size = max(10, longest_edge // 80)
    width, height = longest_edge, max(1, round(longest_edge * 5 / 8))
    left, right, top, bottom = 5 * font_size, width - 7 * font_size, 2 * font_size, height - 4 * font_size
    plot_width, plot_height = max(1, right - left), max(1, bottom - top)
    power = _power_columns(mono_power_of, max(frames, window), window, plot_width)
    # Rows from the top (Nyquist) down to 0 Hz: each row keeps the loudest bin in its share of the axis.
    bins = power.shape[0]
    row_edges = np.floor(np.linspace(0, bins, plot_height + 1)).astype(int)[:-1]
    rows = np.maximum.reduceat(power, np.minimum(row_edges, bins - 1), axis=0)[::-1]
    with np.errstate(divide="ignore"):
        level = 10.0 * np.log10(rows)

    canvas = np.full((height, width), _WHITE, dtype=np.uint8)
    canvas[top:bottom, left:right] = _level_index(level)
    bar_left, bar_right = right + font_size, right + 2 * font_size
    bar = _level_index(np.linspace(SCALE_TOP_DBFS, SCALE_FLOOR_DBFS, plot_height))
    canvas[top:bottom, bar_left:bar_right] = bar[:, None]
    image = Image.frombytes("P", (width, height), canvas.tobytes())
    palette = [value for index in range(_LEVELS) for value in _colour(_palette_level(index))]
    palette += [255, 255, 255] * (_WHITE - _LEVELS) + [255, 255, 255, 0, 0, 0, 128, 128, 128]
    image.putpalette(palette + [0, 0, 0] * (256 - len(palette) // 3))

    draw = ImageDraw.Draw(image)
    font = ImageFont.load_default(size=font_size)
    nyquist = sample_rate / 2.0
    duration = frames / sample_rate
    draw.rectangle((left - 1, top - 1, right, bottom), outline=_BLACK)
    draw.rectangle((bar_left - 1, top - 1, bar_right, bottom), outline=_BLACK)
    for khz in _ticks(0.0, nyquist / 1000.0, 8):
        y = bottom - 1 - round((khz * 1000.0 / nyquist) * (plot_height - 1))
        draw.line((left - 4, y, left - 1, y), fill=_BLACK)
        draw.text((left - 6, y), _number(khz), fill=_BLACK, font=font, anchor="rm")
    # The top of the axis is the Nyquist frequency, labelled so the axis's reach is read, not inferred.
    draw.text((left - 6, top - 1), _number(round(nyquist / 1000.0, 2)), fill=_BLACK, font=font, anchor="rm")
    draw.text((left, top - font_size // 2), "kHz", fill=_BLACK, font=font, anchor="rb")
    for second in _ticks(start_sec, start_sec + duration, 10):
        x = left + round((second - start_sec) / duration * (plot_width - 1)) if duration > 0 else left
        draw.line((x, bottom, x, bottom + 4), fill=_BLACK)
        draw.text((x, bottom + 6), _number(second), fill=_BLACK, font=font, anchor="mt")
    draw.text(((left + right) // 2, bottom + 2 * font_size + 4), "seconds", fill=_BLACK, font=font, anchor="mt")
    for db in range(int(SCALE_TOP_DBFS), int(SCALE_FLOOR_DBFS) - 1, -20):
        y = top + round((SCALE_TOP_DBFS - db) / (SCALE_TOP_DBFS - SCALE_FLOOR_DBFS) * (plot_height - 1))
        draw.text((bar_right + 4, y), str(db), fill=_BLACK, font=font, anchor="lm")
    draw.text((bar_left, top - font_size // 2), "dBFS", fill=_BLACK, font=font, anchor="lb")
    draw.text((left + font_size * 2, top - font_size // 2),
              f"Spectrogram, {sample_rate} Hz, {_number(round(start_sec, 3))} to "
              f"{_number(round(start_sec + duration, 3))} s", fill=_BLACK, font=font, anchor="lb")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return Spectrogram(buffer.getvalue(), width, height, (left, top, right, bottom), nyquist, window)


def _ticks(low: float, high: float, most: int) -> list[float]:
    """Tick values within [low, high] at whole multiples of 1, 2 or 5 times a power of ten, at most `most` of them."""
    span = high - low
    if span <= 0:
        return [low]
    step = 10.0 ** math.floor(math.log10(span / most))
    for factor in (1, 2, 5, 10):
        if span / (step * factor) <= most:
            step *= factor
            break
    first = math.ceil(low / step - 1e-9)
    return [round(index * step, 9) for index in range(first, math.floor(high / step + 1e-9) + 1)]


def _number(value: float) -> str:
    return f"{value:g}"
