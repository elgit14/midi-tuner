# MIDI Tuner

Afina una voz (o cualquier instrumento que toque una nota a la vez) a las notas de un **MIDI**, sin que suene robótico.
Usa **PSOLA** (granos sincronizados con cada pulso de la voz), que conserva el timbre.

Son dos herramientas:

| | Qué es | Para qué |
|---|---|---|
| **MIDI Tuner (app)** | Programa para Windows con piano roll | Cargas un audio y un MIDI, ves y editas cómo se afina, y exportas el WAV |
| **MIDI Tuner (plugin)** | VST3 / VST2 / CLAP | Afina en tiempo real dentro de FL Studio (u otro DAW) con las notas de un canal **MIDI Out** |

![Piano roll](docs/piano_roll.png)

## Descargas

En [**Releases**](../../releases) están listos para usar:

- `MIDI-Tuner-Plugin-Windows.zip`: el plugin (VST3, VST2 y CLAP).
- `MIDI-Tuner-App-Windows.zip`: la app (no necesita Python).

---

## El plugin (FL Studio)

1. Copia `MIDI-Tuner.vst3` a `C:\Program Files\Common Files\VST3\` (o agrega su carpeta en *Opciones > Gestionar plugins*) y pulsa **Encontrar plugins instalados**.
2. En el **Mixer**, pon **MIDI Tuner** en la pista de tu voz.
3. En el plugin: **engranaje > MIDI > Input port = 1**.
4. En el Channel Rack: **Añadir > MIDI Out**, con **Port = 1**. Pon la melodía en su piano roll.
5. Reproduce. La latencia (61 ms) la compensa FL automáticamente.

**Controles principales**

- **Fuerza / Suavidad / Conservar vibrato**: qué tan exacto y qué tan natural.
- **Sostener nota**: en los huecos sin nota mantiene la anterior hasta la siguiente (no vuelve de golpe a la voz original).
- **Octava de la voz (auto)**: compara el registro de la voz con el del MIDI en los primeros segundos y fija UNA octava, así la melodía no salta de octava. "Octava aplicada" muestra cuál eligió.
- **Slides de FL**: las notas encimadas se deslizan (Tiempo de slide), y también entiende **pitch bend** (con RPN), **portamento** (CC65/CC5) y la **rueda de modulación** como vibrato.

Natural recomendado: Fuerza 100, Suavidad 40, Vibrato 25. Guía completa: [`plugin/LEEME_FL_STUDIO.txt`](plugin/LEEME_FL_STUDIO.txt).

## La app

![Editor de audio](docs/editor_audio.png)

- Piano roll con el MIDI, la curva de tono original (gris) y la afinada (naranja).
- **Editar notas** como en FL: seleccionar con recuadro, Ctrl+↓/↑ = octava, ↓/↑ = semitono, mover, alargar, borrar.
- **Lápiz de tono**: dibuja el tono a mano.
- **Capas** Todo / Audio / MIDI. En **Audio** hay espectrograma y un editor simple: recortar con asas, cortar/copiar/pegar, fades, normalizar, volumen.
- Volumen por nota, sostener entre notas, octava global, vista general y zoom.
- Exporta WAV / FLAC / AIFF y guarda el MIDI editado.

### Ejecutar desde el código

```
cd app
pip install -r requirements.txt
python midi_tuner.py
```
(o doble clic en `ejecutar_midi_tuner.bat` en Windows). En `app/ejemplo` hay un audio y un MIDI de prueba.

## Compilar el plugin

```
git clone --recursive <este repositorio>
cd plugin
make                                                        # Linux
make CC=x86_64-w64-mingw32-gcc CXX=x86_64-w64-mingw32-g++   # Windows (desde Linux)
```
El motor está en [`plugin/src/TunerEngine.hpp`](plugin/src/TunerEngine.hpp): detección de tono YIN + PSOLA en tiempo real.
`plugin/src/test_cli.cpp` prueba el motor con un audio y eventos MIDI sin DAW.

Al cambiar el archivo `VERSION` (o el código) en `main`, GitHub Actions compila el plugin y la app y los publica en Releases como `v<VERSION>`.

## Créditos y licencia

GPL-3.0. Hecho con [Praat](https://www.fon.hum.uva.nl/praat/) / [parselmouth](https://github.com/YannickJadoul/Parselmouth), [DPF](https://github.com/DISTRHO/DPF), wxPython, matplotlib, mido y sounddevice.
Inspirado en el *Chromatic Scale Generator* (GPL-3.0), que usa parselmouth para cambiar el tono de muestras.
