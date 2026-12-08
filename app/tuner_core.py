#This program is free software: you can redistribute it and/or modify it under the terms of the GNU General Public License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.

#This program is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the GNU General Public License for more details.

#You should have received a copy of the GNU General Public License along with this program. If not, see <https://www.gnu.org/licenses/>.

"""Motor de afinado: lleva el tono de un audio a las notas de un MIDI.

Usa parselmouth (Praat): se extrae la curva de tono
(PitchTier), se reemplaza por la curva corregida y se resintetiza con
overlap-add (PSOLA), que conserva el timbre y la duracion del audio.
"""

from dataclasses import dataclass, field
import bisect
import os
import tempfile

import numpy as np
import mido
import parselmouth
from parselmouth.praat import call

GRID = 0.01  # rejilla (s) del tono dibujado a mano
NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def note_name(midi_num):
    midi_num = int(round(midi_num))
    return f"{NOTE_NAMES[midi_num % 12]}{midi_num // 12 - 1}"


def midi_to_hz(m):
    return 440.0 * 2.0 ** ((np.asarray(m, dtype=float) - 69.0) / 12.0)


def hz_to_midi(f):
    return 69.0 + 12.0 * np.log2(np.asarray(f, dtype=float) / 440.0)


# ---------------------------------------------------------------- MIDI ----

@dataclass
class Note:
    start: float   # segundos
    end: float     # segundos
    pitch: int     # numero MIDI (60 = C4)
    velocity: int = 100
    gain_db: float = 0.0  # volumen de esta nota en el audio
    exact: bool = False   # True si el usuario la movio: se afina a esa octava exacta


@dataclass
class MidiTrack:
    index: int
    name: str
    notes: list = field(default_factory=list)

    def label(self):
        rango = ""
        if self.notes:
            lo = min(n.pitch for n in self.notes)
            hi = max(n.pitch for n in self.notes)
            rango = f"  [{note_name(lo)}-{note_name(hi)}]"
        return f"{self.index}: {self.name or 'Pista'} ({len(self.notes)} notas){rango}"


def _tempo_map(mf):
    """Lista ordenada de (tick, tempo) a partir de todas las pistas."""
    changes = []
    for track in mf.tracks:
        tick = 0
        for msg in track:
            tick += msg.time
            if msg.type == "set_tempo":
                changes.append((tick, msg.tempo))
    changes.sort(key=lambda c: c[0])
    if not changes or changes[0][0] != 0:
        changes.insert(0, (0, 500000))  # 120 BPM por defecto
    # tiempo acumulado (segundos) al inicio de cada cambio
    seconds = [0.0]
    for i in range(1, len(changes)):
        dt = changes[i][0] - changes[i - 1][0]
        seconds.append(seconds[-1] + mido.tick2second(dt, mf.ticks_per_beat, changes[i - 1][1]))
    ticks = [c[0] for c in changes]
    tempos = [c[1] for c in changes]

    def tick_to_sec(t):
        i = bisect.bisect_right(ticks, t) - 1
        return seconds[i] + mido.tick2second(t - ticks[i], mf.ticks_per_beat, tempos[i])

    return tick_to_sec


def load_midi(path):
    """Devuelve las pistas del MIDI que tienen notas (tiempos en segundos)."""
    mf = mido.MidiFile(path)
    tick_to_sec = _tempo_map(mf)
    tracks = []
    for ti, track in enumerate(mf.tracks):
        name = track.name.strip() if track.name else ""
        tick = 0
        active = {}
        notes = []
        for msg in track:
            tick += msg.time
            if msg.type == "note_on" and msg.velocity > 0:
                active.setdefault((msg.channel, msg.note), []).append((tick, msg.velocity))
            elif msg.type in ("note_off", "note_on"):
                stack = active.get((msg.channel, msg.note))
                if stack:
                    t0, vel = stack.pop(0)
                    notes.append(Note(tick_to_sec(t0), tick_to_sec(tick), msg.note, vel))
        if notes:
            notes.sort(key=lambda n: (n.start, n.pitch))
            tracks.append(MidiTrack(ti, name, notes))
    return tracks


def monophonic(notes):
    """Si hay acordes, se queda con la nota mas aguda en cada momento
    (una voz solo puede seguir una nota a la vez) y recorta solapamientos."""
    if not notes:
        return []
    notes = sorted(notes, key=lambda n: (n.start, -n.pitch))
    out = []
    for n in notes:
        if out and n.start < out[-1].end - 1e-6:
            prev = out[-1]
            if abs(n.start - prev.start) < 1e-3:
                continue  # misma entrada: acorde, ya tenemos la mas aguda
            prev.end = n.start  # legato: la nota nueva corta a la anterior
        out.append(Note(n.start, n.end, n.pitch, n.velocity, n.gain_db, n.exact))
    return [n for n in out if n.end > n.start]


# --------------------------------------------------------------- AUDIO ----

def load_audio(path):
    snd = parselmouth.Sound(path)
    if snd.n_channels > 1:
        snd = call(snd, "Convert to mono")
    return snd


def sound_to_array(snd):
    return snd.values[0].astype(np.float32), int(snd.sampling_frequency)


@dataclass
class TuneSettings:
    strength: float = 1.0        # 0..1  cuanto se acerca a la nota
    expression: float = 0.0      # 0..1  cuanto vibrato/variacion natural se conserva
    retune_ms: float = 20.0      # suavizado de la correccion (0 = robotico)
    offset_ms: float = 0.0       # mueve el MIDI en el tiempo (+ = mas tarde)
    transpose: int = 0           # semitonos aplicados al MIDI
    octave_fix: bool = True      # si la voz esta a otra octava, no la fuerza
    hold: bool = True            # en los huecos sin nota, sostener la nota anterior hasta la siguiente
    pitch_floor: float = 60.0
    pitch_ceiling: float = 800.0


@dataclass
class TuneResult:
    tuned: parselmouth.Sound
    times: np.ndarray        # tiempos de los puntos de tono
    orig_midi: np.ndarray    # curva original (en numeros MIDI, con decimales)
    tuned_midi: np.ndarray   # curva corregida
    target_midi: np.ndarray  # nota objetivo por punto (nan si no hay nota)
    notes: list              # notas usadas (ya con offset/transposicion)
    octave_shift: int = 0    # octavas que se movio el MIDI para encajar con la voz


def _active_note_index(notes, t):
    starts = [n.start for n in notes]
    i = bisect.bisect_right(starts, t) - 1
    if i >= 0 and notes[i].start <= t < notes[i].end:
        return i
    return -1


def _smooth(times, values, window_s, step=0.002):
    """Suavizado gaussiano en el tiempo, vectorizado (rejilla uniforme + convolucion)."""
    if window_s <= 0 or len(values) < 2:
        return values
    grid = np.arange(times[0], times[-1] + step, step)
    g = np.interp(grid, times, values)
    sigma = window_s / 2.0 / step
    half = int(3 * sigma) + 1
    k = np.exp(-0.5 * (np.arange(-half, half + 1) / sigma) ** 2)
    k /= k.sum()
    pad = np.pad(g, half, mode="edge")
    sm = np.convolve(pad, k, mode="valid")
    return np.interp(times, grid, sm)


def _read_tier(tier):
    """Lee todos los puntos de un PitchTier de una vez (mucho mas rapido que
    pedirlos uno por uno)."""
    fd, path = tempfile.mkstemp(suffix=".PitchTier")
    os.close(fd)
    try:
        call(tier, "Save as short text file", path)
        with open(path, "rb") as fh:
            raw = fh.read()
    finally:
        os.remove(path)
    text = raw.decode("utf-16") if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else raw.decode("utf-8", "replace")
    nums = []
    for line in text.splitlines()[3:]:
        line = line.strip()
        if line:
            try:
                nums.append(float(line))
            except ValueError:
                pass
    # xmin, xmax, n, t1, f1, t2, f2, ...
    n = int(nums[2]) if len(nums) >= 3 else 0
    pts = np.array(nums[3:3 + 2 * n], dtype=float).reshape(-1, 2)
    return pts[:, 0], pts[:, 1]


def _make_tier(xmin, xmax, times, freqs):
    """Crea un PitchTier con muchos puntos de una vez."""
    fd, path = tempfile.mkstemp(suffix=".PitchTier")
    os.close(fd)
    try:
        with open(path, "w", encoding="utf-8") as fh:
            fh.write('File type = "ooTextFile"\nObject class = "PitchTier"\n\n')
            fh.write(f"{xmin!r}\n{xmax!r}\n{len(times)}\n")
            fh.write("".join(f"{t!r}\n{f!r}\n" for t, f in zip(times.tolist(), freqs.tolist())))
        return parselmouth.read(path)
    finally:
        os.remove(path)


def analyze(snd, settings):
    manipulation = call(snd, "To Manipulation", 0.01, settings.pitch_floor, settings.pitch_ceiling)
    tier = call(manipulation, "Extract pitch tier")
    times, freqs = _read_tier(tier)
    return manipulation, tier, times, freqs


def tune(snd, notes, settings, analysis=None, manual=None):
    """Afina `snd` hacia `notes`. `analysis` permite reusar el analisis.
    `manual` = {indice de rejilla de 10 ms: tono MIDI} dibujado a mano; manda
    sobre todo lo demas."""
    if analysis is None:
        analysis = analyze(snd, settings)
    manipulation, tier, times, freqs = analysis

    shift = settings.offset_ms / 1000.0
    notes = monophonic([Note(n.start + shift, n.end + shift, n.pitch + settings.transpose, n.velocity, n.gain_db,
                             n.exact) for n in notes])

    if len(freqs) == 0:
        tuned = call(manipulation, "Get resynthesis (overlap-add)")
        e = np.array([])
        return TuneResult(tuned, times, e, e, e, notes)
    orig = hz_to_midi(freqs)
    target = np.full_like(orig, np.nan)
    owner = np.full(len(orig), -1)
    if notes:
        starts = np.array([n.start for n in notes])
        ends = np.array([n.end for n in notes])
        if settings.hold:
            # sostener cada nota hasta que empiece la siguiente (la ultima, hasta el final)
            ends = np.append(starts[1:], np.inf)
        pitches = np.array([n.pitch for n in notes], dtype=float)
        idx = np.searchsorted(starts, times, side="right") - 1
        ok = (idx >= 0) & (times < ends[np.clip(idx, 0, None)])
        owner[ok] = idx[ok]
        target[ok] = pitches[idx[ok]]

    # Arreglo de octava: si el cantante esta en otra octava que el MIDI,
    # se mueve el objetivo a la octava del cantante en lugar de forzar 12 st.
    groups = {}
    has = owner >= 0
    if has.any():
        order = np.argsort(owner[has], kind="stable")
        ids = np.where(has)[0][order]
        own = owner[ids]
        cuts = np.flatnonzero(np.diff(own)) + 1
        for chunk in np.split(ids, cuts):
            groups[owner[chunk[0]]] = chunk

    # Respetar la octava de la voz: UNA sola octava para toda la cancion (la que
    # mejor encaja con la voz en conjunto). Todo el MIDI se mueve junto, asi la
    # melodia no salta de octava entre notas.
    octave_shift = 0
    if settings.octave_fix and groups:
        diffs = np.concatenate([orig[sel] - target[sel] for sel in groups.values()])
        octave_shift = int(np.round(np.median(diffs) / 12))
        if octave_shift:
            has = owner >= 0
            target[has] += 12 * octave_shift

    # tono deseado en cada punto: la nota (+ algo de vibrato si se pide);
    # fuera de las notas, el tono original
    desired = orig.copy()
    for i, sel in groups.items():
        center = np.median(orig[sel])
        expr = (orig[sel] - center) * settings.expression
        desired[sel] = target[sel] + expr

    # se suaviza el DESTINO (velocidad de reafinado), no la correccion: asi un
    # salto brusco de la voz original no se cuela como un "piquito" en el resultado
    desired = _smooth(times, desired, settings.retune_ms / 1000.0)
    new = orig + (desired - orig) * settings.strength

    if manual:
        keys = np.fromiter(manual.keys(), dtype=np.int64, count=len(manual))
        vals = np.fromiter(manual.values(), dtype=float, count=len(manual))
        o = np.argsort(keys)
        keys, vals = keys[o], vals[o]
        g = np.rint(times / GRID).astype(np.int64)
        pos = np.clip(np.searchsorted(keys, g), 0, len(keys) - 1)
        hit = keys[pos] == g
        new[hit] = vals[pos[hit]]

    new_tier = _make_tier(snd.xmin, snd.xmax, times, midi_to_hz(new))
    call([new_tier, manipulation], "Replace pitch tier")
    tuned = call(manipulation, "Get resynthesis (overlap-add)")
    # devolver el pitch tier original para poder volver a afinar
    call([tier, manipulation], "Replace pitch tier")

    return TuneResult(tuned, times, orig, new, target, notes, octave_shift)


def measure_pitch(snd, floor=60.0, ceiling=800.0):
    """Tono medido (en MIDI) de un sonido, para comprobar el resultado."""
    pitch = call(snd, "To Pitch", 0.01, floor, ceiling)
    vals = pitch.selected_array["frequency"]
    t = pitch.xs()
    m = np.where(vals > 0, hz_to_midi(np.where(vals > 0, vals, 1.0)), np.nan)
    return t, m


# ------------------------------------------------------------ GUIA MIDI --

def synth_notes(notes, duration, sr=48000, volume=0.25):
    """Sintetiza el MIDI con un tono suave, para escucharlo como guia."""
    n_samples = int(duration * sr) + 1
    out = np.zeros(n_samples, dtype=np.float32)
    for n in notes:
        a = int(max(n.start, 0) * sr)
        b = min(int(n.end * sr), n_samples)
        if b <= a:
            continue
        t = np.arange(b - a) / sr
        f = float(midi_to_hz(n.pitch))
        wave = np.sin(2 * np.pi * f * t) + 0.3 * np.sin(4 * np.pi * f * t) + 0.1 * np.sin(6 * np.pi * f * t)
        env = np.minimum(1.0, np.minimum(t / 0.01, (t[-1] - t) / 0.03 + 1e-9))
        out[a:b] += (wave * env * (n.velocity / 127.0)).astype(np.float32)
    peak = np.max(np.abs(out)) or 1.0
    return out / peak * volume


# ------------------------------------------------------- VOLUMEN Y EDICION --

def _new_sound(values, sr):
    return parselmouth.Sound(np.asarray(values, dtype=np.float64), sampling_frequency=sr)


def apply_gains(snd, notes, global_db=0.0, fade_s=0.015):
    """Aplica el volumen general y el de cada nota (con rampas suaves)."""
    sr = snd.sampling_frequency
    v = snd.values[0].copy()
    env = np.ones(len(v))
    for n in notes:
        if abs(n.gain_db) < 1e-6:
            continue
        a = max(0, int(n.start * sr))
        b = min(len(v), int(n.end * sr))
        if b > a:
            env[a:b] *= 10 ** (n.gain_db / 20.0)
    w = max(1, int(fade_s * sr))
    if w > 1 and np.any(env != 1.0):
        env = np.convolve(env, np.ones(w) / w, mode="same")
    env *= 10 ** (global_db / 20.0)
    return _new_sound(v * env, sr)


def delete_range(snd, a, b):
    """Quita el tramo [a, b] y junta lo que queda."""
    sr = snd.sampling_frequency
    v = snd.values[0]
    i, j = sorted((max(0, int(a * sr)), min(len(v), int(b * sr))))
    return _new_sound(np.concatenate([v[:i], v[j:]]), sr)


def crop_range(snd, a, b):
    sr = snd.sampling_frequency
    v = snd.values[0]
    i, j = sorted((max(0, int(a * sr)), min(len(v), int(b * sr))))
    return _new_sound(v[i:j], sr)


def silence_range(snd, a, b, fade_s=0.005):
    sr = snd.sampling_frequency
    v = snd.values[0].copy()
    i, j = sorted((max(0, int(a * sr)), min(len(v), int(b * sr))))
    env = np.ones(len(v))
    env[i:j] = 0.0
    w = max(1, int(fade_s * sr))
    env = np.convolve(env, np.ones(w) / w, mode="same")
    return _new_sound(v * env, sr)


def shift_audio(snd, d):
    """d > 0 mete silencio al inicio (el audio empieza mas tarde); d < 0 corta el inicio."""
    sr = snd.sampling_frequency
    v = snd.values[0]
    n = int(abs(d) * sr)
    if d >= 0:
        return _new_sound(np.concatenate([np.zeros(n), v]), sr)
    return _new_sound(v[min(n, len(v) - 1):], sr)


def save_midi(notes, path, bpm=120.0):
    """Guarda notas (en segundos) como MIDI de una pista."""
    tpb = 480
    tempo = mido.bpm2tempo(bpm)
    mf = mido.MidiFile(ticks_per_beat=tpb)
    tr = mido.MidiTrack()
    mf.tracks.append(tr)
    tr.append(mido.MetaMessage("track_name", name="MIDI Tuner", time=0))
    tr.append(mido.MetaMessage("set_tempo", tempo=tempo, time=0))
    events = []
    for n in notes:
        s = max(0.0, n.start)
        e = max(s + 0.01, n.end)
        p = int(min(127, max(0, n.pitch)))
        vel = int(min(127, max(1, n.velocity)))
        events.append((int(round(mido.second2tick(s, tpb, tempo))), 1, mido.Message("note_on", note=p, velocity=vel)))
        events.append((int(round(mido.second2tick(e, tpb, tempo))), 0, mido.Message("note_off", note=p, velocity=0)))
    events.sort(key=lambda x: (x[0], x[1]))
    last = 0
    for tick, _, msg in events:
        msg.time = tick - last
        last = tick
        tr.append(msg)
    mf.save(path)


# ------------------------------------------------- EDITOR DE AUDIO SIMPLE --

def _idx(snd, a, b):
    sr = snd.sampling_frequency
    n = len(snd.values[0])
    i, j = sorted((int(round(a * sr)), int(round(b * sr))))
    return max(0, min(n, i)), max(0, min(n, j))


def get_range(snd, a, b):
    i, j = _idx(snd, a, b)
    return snd.values[0][i:j].copy()


def insert_audio(snd, at, values):
    """Inserta `values` en el segundo `at` (lo de despues se corre)."""
    sr = snd.sampling_frequency
    v = snd.values[0]
    i = max(0, min(len(v), int(round(at * sr))))
    return _new_sound(np.concatenate([v[:i], values, v[i:]]), sr)


def fade_range(snd, a, b, kind="in"):
    sr = snd.sampling_frequency
    v = snd.values[0].copy()
    i, j = _idx(snd, a, b)
    if j - i > 1:
        ramp = np.linspace(0.0, 1.0, j - i) ** 2  # curva suave
        v[i:j] *= ramp if kind == "in" else ramp[::-1]
    return _new_sound(v, sr)


def gain_range(snd, a, b, db, ramp_s=0.005):
    sr = snd.sampling_frequency
    v = snd.values[0].copy()
    i, j = _idx(snd, a, b)
    env = np.ones(len(v))
    env[i:j] = 10 ** (db / 20.0)
    w = max(1, int(ramp_s * sr))
    env = np.convolve(env, np.ones(w) / w, mode="same")
    return _new_sound(v * env, sr)


def normalize_range(snd, a, b, peak=0.95):
    v = get_range(snd, a, b)
    m = float(np.max(np.abs(v))) if len(v) else 0.0
    if m < 1e-9:
        return snd
    return gain_range(snd, a, b, 20 * np.log10(peak / m))


def envelope(values, sr, t0, t1, nbins=1500):
    """Forma de onda para dibujar: (tiempos, minimo, maximo) del tramo visible."""
    n = len(values)
    i = max(0, int(t0 * sr))
    j = min(n, int(np.ceil(t1 * sr)) + 1)
    if j - i < 2:
        return np.array([]), np.array([]), np.array([])
    seg = values[i:j]
    per = max(1, (j - i) // nbins)
    if per <= 2:
        t = (i + np.arange(len(seg))) / sr
        return t, seg, seg
    m = len(seg) // per
    blk = seg[:m * per].reshape(m, per)
    t = (i + (np.arange(m) + 0.5) * per) / sr
    return t, blk.min(axis=1), blk.max(axis=1)


def spectrogram(snd, pmin=24.0, pmax=108.0, step=0.25, n_fft=4096, hop=512):
    """Espectrograma en escala de notas MIDI (asi se alinea con el piano roll).
    Devuelve (imagen 0..1 [filas=notas, columnas=tiempo], (t0, t1, pmin, pmax))."""
    sr = snd.sampling_frequency
    x = snd.values[0].astype(np.float32)
    if len(x) < n_fft:
        x = np.pad(x, (0, n_fft - len(x)))
    pad = n_fft // 2
    x = np.pad(x, (pad, pad))
    n_frames = 1 + (len(x) - n_fft) // hop
    win = np.hanning(n_fft).astype(np.float32)
    freqs = np.fft.rfftfreq(n_fft, 1.0 / sr)
    P = np.arange(pmin, pmax + step / 2, step)
    F = midi_to_hz(P)
    k = np.clip(np.searchsorted(freqs, F) - 1, 0, len(freqs) - 2)
    w = ((F - freqs[k]) / (freqs[k + 1] - freqs[k])).astype(np.float32)
    out = np.empty((len(P), n_frames), dtype=np.float32)
    frames = np.lib.stride_tricks.sliding_window_view(x, n_fft)[::hop]
    for c in range(0, n_frames, 1500):
        blk = frames[c:c + 1500] * win
        mag = np.abs(np.fft.rfft(blk, axis=1)).astype(np.float32)
        sel = mag[:, k] * (1 - w) + mag[:, k + 1] * w
        out[:, c:c + len(blk)] = sel.T
    db = 20 * np.log10(out + 1e-6)
    top = np.percentile(db, 99.7)
    img = np.clip((db - (top - 75.0)) / 75.0, 0, 1)
    t1 = (n_frames - 1) * hop / sr
    return img, (0.0, t1, pmin - step / 2, pmax + step / 2)
