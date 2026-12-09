// MIDI Tuner - plugin de efecto: afina la voz a las notas que llegan por MIDI
// (por ejemplo desde un canal "MIDI Out" de FL Studio).
//
// This program is free software: you can redistribute it and/or modify it under
// the terms of the GNU General Public License as published by the Free Software
// Foundation, either version 3 of the License, or (at your option) any later version.

#include "DistrhoPlugin.hpp"
#include "TunerEngine.hpp"
#include <memory>

START_NAMESPACE_DISTRHO

enum Params {
    pStrength = 0,
    pRetune,
    pVibrato,
    pHold,
    pAutoOctave,
    pOctave,
    pTranspose,
    pVoice,
    pGate,
    pMix,
    pDetected,   // salida: nota detectada
    pTarget,     // salida: nota objetivo
    // expresion MIDI (al final para no cambiar los indices de proyectos guardados)
    pSlideOverlap,
    pSlideMs,
    pBendRange,
    pModVibDepth,
    pModVibRate,
    pOctOut,     // salida: octava aplicada por "Octava de la voz (auto)"
    pCount
};

class MidiTunerPlugin : public Plugin
{
public:
    MidiTunerPlugin()
        : Plugin(pCount, 0, 0),
          engine(new mt::Tuner())
    {
        values[pStrength] = 100.f;
        values[pRetune] = 35.f;
        values[pVibrato] = 15.f;
        values[pHold] = 1.f;
        values[pAutoOctave] = 1.f;
        values[pOctave] = 0.f;
        values[pTranspose] = 0.f;
        values[pVoice] = 1.f;
        values[pGate] = -55.f;
        values[pMix] = 100.f;
        values[pDetected] = 0.f;
        values[pTarget] = 0.f;
        values[pSlideOverlap] = 1.f;
        values[pSlideMs] = 120.f;
        values[pBendRange] = 2.f;
        values[pModVibDepth] = 50.f;
        values[pModVibRate] = 5.5f;
        values[pOctOut] = 0.f;
        applyParams();
        engine->prepare(getSampleRate());
        setLatency(engine->latency());
    }

protected:
    const char* getLabel() const override { return "MIDITuner"; }
    const char* getDescription() const override
    {
        return "Afina la voz en tiempo real a las notas MIDI que recibe (PSOLA, suena natural).";
    }
    const char* getMaker() const override { return "MIDI Tuner"; }
    const char* getLicense() const override { return "GPL-3.0-or-later"; }
    uint32_t getVersion() const override { return d_version(1, 2, 1); }

    void initParameter(uint32_t index, Parameter& p) override
    {
        p.hints = kParameterIsAutomatable;
        switch (index)
        {
        case pStrength:
            p.name = "Fuerza"; p.symbol = "fuerza"; p.unit = "%";
            p.ranges.def = 100.f; p.ranges.min = 0.f; p.ranges.max = 100.f;
            break;
        case pRetune:
            p.name = "Suavidad"; p.symbol = "suavidad"; p.unit = "ms";
            p.ranges.def = 35.f; p.ranges.min = 0.f; p.ranges.max = 300.f;
            break;
        case pVibrato:
            p.name = "Conservar vibrato"; p.symbol = "vibrato"; p.unit = "%";
            p.ranges.def = 15.f; p.ranges.min = 0.f; p.ranges.max = 100.f;
            break;
        case pHold:
            p.name = "Sostener nota"; p.symbol = "sostener";
            p.hints |= kParameterIsBoolean | kParameterIsInteger;
            p.ranges.def = 1.f; p.ranges.min = 0.f; p.ranges.max = 1.f;
            break;
        case pAutoOctave:
            p.name = "Octava de la voz (auto)"; p.symbol = "octava_auto";
            p.hints |= kParameterIsBoolean | kParameterIsInteger;
            p.ranges.def = 1.f; p.ranges.min = 0.f; p.ranges.max = 1.f;
            break;
        case pOctave:
            p.name = "Octava"; p.symbol = "octava";
            p.hints |= kParameterIsInteger;
            p.ranges.def = 0.f; p.ranges.min = -3.f; p.ranges.max = 3.f;
            break;
        case pTranspose:
            p.name = "Transponer"; p.symbol = "transponer"; p.unit = "st";
            p.hints |= kParameterIsInteger;
            p.ranges.def = 0.f; p.ranges.min = -12.f; p.ranges.max = 12.f;
            break;
        case pVoice: {
            p.name = "Tipo de voz"; p.symbol = "voz";
            p.hints |= kParameterIsInteger;
            p.ranges.def = 1.f; p.ranges.min = 0.f; p.ranges.max = 3.f;
            ParameterEnumerationValue* const v = new ParameterEnumerationValue[4];
            v[0].value = 0.f; v[0].label = "Grave (55-400 Hz)";
            v[1].value = 1.f; v[1].label = "Normal (70-1000 Hz)";
            v[2].value = 2.f; v[2].label = "Aguda (100-1200 Hz)";
            v[3].value = 3.f; v[3].label = "Instrumento (55-1500 Hz)";
            p.enumValues.count = 4;
            p.enumValues.restrictedMode = true;
            p.enumValues.values = v;
            break;
        }
        case pGate:
            p.name = "Umbral de silencio"; p.symbol = "umbral"; p.unit = "dB";
            p.ranges.def = -55.f; p.ranges.min = -80.f; p.ranges.max = -20.f;
            break;
        case pMix:
            p.name = "Mezcla"; p.symbol = "mezcla"; p.unit = "%";
            p.ranges.def = 100.f; p.ranges.min = 0.f; p.ranges.max = 100.f;
            break;
        case pDetected:
            p.name = "Nota detectada"; p.symbol = "detectada";
            p.hints = kParameterIsOutput;
            p.ranges.def = 0.f; p.ranges.min = 0.f; p.ranges.max = 127.f;
            break;
        case pTarget:
            p.name = "Nota objetivo"; p.symbol = "objetivo";
            p.hints = kParameterIsOutput;
            p.ranges.def = 0.f; p.ranges.min = 0.f; p.ranges.max = 127.f;
            break;
        case pSlideOverlap:
            p.name = "Slide en notas encimadas"; p.symbol = "slide_encimadas";
            p.hints |= kParameterIsBoolean | kParameterIsInteger;
            p.ranges.def = 1.f; p.ranges.min = 0.f; p.ranges.max = 1.f;
            break;
        case pSlideMs:
            p.name = "Tiempo de slide"; p.symbol = "tiempo_slide"; p.unit = "ms";
            p.ranges.def = 120.f; p.ranges.min = 0.f; p.ranges.max = 1000.f;
            break;
        case pBendRange:
            p.name = "Rango pitch bend"; p.symbol = "rango_bend"; p.unit = "st";
            p.hints |= kParameterIsInteger;
            p.ranges.def = 2.f; p.ranges.min = 1.f; p.ranges.max = 48.f;
            break;
        case pModVibDepth:
            p.name = "Vibrato mod wheel"; p.symbol = "vibrato_mod"; p.unit = "cents";
            p.ranges.def = 50.f; p.ranges.min = 0.f; p.ranges.max = 200.f;
            break;
        case pOctOut:
            p.name = "Octava aplicada"; p.symbol = "octava_aplicada";
            p.hints = kParameterIsOutput | kParameterIsInteger;
            p.ranges.def = 0.f; p.ranges.min = -6.f; p.ranges.max = 6.f;
            break;
        case pModVibRate:
            p.name = "Velocidad vibrato"; p.symbol = "velocidad_vibrato"; p.unit = "Hz";
            p.ranges.def = 5.5f; p.ranges.min = 2.f; p.ranges.max = 10.f;
            break;
        }
    }

    float getParameterValue(uint32_t index) const override { return values[index]; }

    void setParameterValue(uint32_t index, float value) override
    {
        if (index == pDetected || index == pTarget || index == pOctOut || index >= pCount) return;
        values[index] = value;
        applyParams();
    }

    void activate() override
    {
        engine->prepare(getSampleRate());
        setLatency(engine->latency());
    }

    void sampleRateChanged(double) override
    {
        engine->prepare(getSampleRate());
        setLatency(engine->latency());
    }

    void run(const float** inputs, float** outputs, uint32_t frames,
             const MidiEvent* midiEvents, uint32_t midiEventCount) override
    {
        for (uint32_t i = 0; i < midiEventCount; ++i) {
            const MidiEvent& e = midiEvents[i];
            if (e.size < 1 || e.size > 4) continue;
            const uint8_t* d = e.size > MidiEvent::kDataSize ? e.dataExt : e.data;
            engine->addMidi((int)e.frame, d[0], e.size > 1 ? d[1] : 0, e.size > 2 ? d[2] : 0);
        }
        engine->process(inputs, outputs, 2, (int)frames);
        values[pDetected] = engine->lastDetectedMidi;
        values[pTarget] = engine->lastTargetMidi;
        values[pOctOut] = (float)engine->appliedOctave();
    }

private:
    std::unique_ptr<mt::Tuner> engine;
    float values[pCount];

    void applyParams()
    {
        mt::Params& p = engine->p;
        p.strength = values[pStrength] / 100.f;
        p.retuneMs = values[pRetune];
        p.vibrato = values[pVibrato] / 100.f;
        p.hold = values[pHold] > 0.5f;
        p.autoOctave = values[pAutoOctave] > 0.5f;
        p.octave = (int)std::lround(values[pOctave]);
        p.transpose = (int)std::lround(values[pTranspose]);
        switch ((int)std::lround(values[pVoice])) {
        case 0: p.fminHz = 55.f; p.fmaxHz = 400.f; break;
        case 2: p.fminHz = 100.f; p.fmaxHz = 1200.f; break;
        case 3: p.fminHz = 55.f; p.fmaxHz = 1500.f; break;
        default: p.fminHz = 70.f; p.fmaxHz = 1000.f; break;
        }
        p.gateDb = values[pGate];
        p.mix = values[pMix] / 100.f;
        p.slideOverlap = values[pSlideOverlap] > 0.5f;
        p.slideMs = values[pSlideMs];
        p.bendRange = values[pBendRange];
        p.modVibDepth = values[pModVibDepth] / 100.f;
        p.modVibRate = values[pModVibRate];
    }

    DISTRHO_DECLARE_NON_COPYABLE_WITH_LEAK_DETECTOR(MidiTunerPlugin)
};

Plugin* createPlugin()
{
    return new MidiTunerPlugin();
}

END_NAMESPACE_DISTRHO
