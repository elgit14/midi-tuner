// MIDI Tuner - motor de afinado en tiempo real
// Detecta el tono de la voz (YIN) y lo lleva a la nota MIDI que llega por el
// puerto MIDI, usando PSOLA (granos sincronizados con cada pulso de la voz),
// que conserva el timbre y suena natural.
//
// This program is free software: you can redistribute it and/or modify it under
// the terms of the GNU General Public License as published by the Free Software
// Foundation, either version 3 of the License, or (at your option) any later version.

#pragma once
#include <algorithm>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <vector>

namespace mt {

struct Params {
    float strength = 1.0f;    // 0..1
    float retuneMs = 35.0f;   // suavidad: tiempo para llegar a la nota
    float vibrato = 0.15f;    // 0..1 cuanto vibrato natural se conserva
    float mix = 1.0f;         // 0..1 mezcla con la senal original
    bool hold = true;         // sostener la ultima nota hasta la siguiente
    bool autoOctave = true;   // poner el MIDI en la octava de la voz (una sola, estable)
    int octave = 0;           // octavas extra (manual)
    int transpose = 0;        // semitonos
    float fminHz = 70.0f;     // rango de la voz
    float fmaxHz = 1000.0f;
    float gateDb = -55.0f;    // por debajo de esto se considera silencio
    // --- expresion MIDI (slides / pitch bend / vibrato de FL Studio) ---
    float bendRange = 2.0f;   // semitonos del pitch bend (si FL no lo manda por RPN)
    float slideMs = 120.0f;   // duracion del deslizamiento entre notas encimadas
    bool slideOverlap = true; // notas encimadas = slide (deslizar en vez de saltar)
    float modVibDepth = 0.5f; // semitonos de vibrato con la rueda de modulacion (CC1) al maximo
    float modVibRate = 5.5f;  // Hz
};

struct Event {
    int64_t time;   // muestra absoluta de entrada
    uint8_t status, data1, data2;
};

class Tuner {
public:
    static constexpr int N = 1 << 15;        // tamano de los buffers circulares
    static constexpr int MASK = N - 1;
    static constexpr int NH = 512;           // historial de "hops" de analisis
    static constexpr int MAXCH = 2;
    static constexpr float FMIN_ABS = 50.0f; // tono mas grave posible (fija la latencia)

    Params p;

    void prepare(double sampleRate)
    {
        sr = sampleRate;
        D = std::max(1, (int)std::lround(sr / 22050.0));
        H = (int)std::lround(sr * 0.0055);                 // ~5.5 ms entre analisis
        Tmax = (int)std::ceil(sr / FMIN_ABS);
        tauMaxDec = (int)std::ceil(sr / D / FMIN_ABS) + 2;
        wDec = tauMaxDec;                                   // ventana de integracion YIN
        spanHalf = ((wDec + tauMaxDec) * D) / 2 + D;
        L = requiredLatency(sr);
        // Latencia fija en muestras para 44.1 kHz y 48 kHz: el host recibe siempre el
        // mismo valor (al crear el plugin y al activarlo), asi la compensacion de
        // retraso (PDC) del DAW nunca queda desfasada.
        if (sr <= 48000.5) L = std::max(L, requiredLatency(48000.0));
        dec.assign(wDec + tauMaxDec + 4, 0.f);
        diff.assign(tauMaxDec + 2, 0.f);
        // ventana de Hann tabulada (se re-muestrea para cada tamano de grano)
        hannTab.resize(4097);
        for (int i = 0; i <= 4096; ++i)
            hannTab[i] = 0.5f - 0.5f * std::cos(2.0 * M_PI * i / 4096.0);
        reset();
    }

    int latency() const { return L; }

    static int requiredLatency(double rate)
    {
        const int d = std::max(1, (int)std::lround(rate / 22050.0));
        const int h = (int)std::lround(rate * 0.0055);
        const int tmax = (int)std::ceil(rate / FMIN_ABS);
        const int tau = (int)std::ceil(rate / d / FMIN_ABS) + 2;
        const int span = ((tau + tau) * d) / 2 + d;
        return (int)std::ceil(std::max(2.5 * tmax, (double)(tmax + span))) + 2 * h;
    }

    void reset()
    {
        for (int c = 0; c < MAXCH; ++c) {
            std::fill(std::begin(in[c]), std::end(in[c]), 0.f);
            std::fill(std::begin(acc[c]), std::end(acc[c]), 0.f);
        }
        std::fill(std::begin(mono), std::end(mono), 0.f);
        std::fill(std::begin(norm), std::end(norm), 0.f);
        std::fill(std::begin(hopPeriod), std::end(hopPeriod), 0.f);
        std::fill(std::begin(hopRatio), std::end(hopRatio), 1.f);
        iAbs = 0;
        nextHop = 0;
        lastMark = 0;
        markVoiced = false;
        markCount = 0;
        nextS = 0;
        evCount = 0;
        evHead = 0;
        std::fill(std::begin(held), std::end(held), false);
        heldOrderN = 0;
        lastNote = -1;
        octK = 0; octInit = false; octBad = 0; octN = 0; voicedRun = 0;
        voiceCenter = midiCenter = 0.f; octOff = 0; octVoiced = 0;
        prevVoiced = false;
        sm = 0.f; center = 0.f;
        prevNoteForCenter = -2;
        pHist[0] = pHist[1] = 0.f;
        glideFrom = 0.f; glideStart = 0; glideDur = 0; curBase = -1.f;
        bendSemis = 0.f; modDepth = 0.f; portaOn = false; portaMs = 0.f;
        rpnMsb = rpnLsb = 127; rpnRange = -1.f; vibPhase = 0.0;
    }

    // Un evento MIDI que llega en la muestra `frame` del bloque actual
    void addMidi(int frame, uint8_t status, uint8_t d1, uint8_t d2)
    {
        if (evCount >= MAXEV) return;
        int idx = (evHead + evCount) % MAXEV;
        ev[idx] = Event{ iAbs + frame, status, d1, d2 };
        ++evCount;
    }

    void process(const float* const* inputs, float* const* outputs, int nch, int frames)
    {
        nch = std::min(nch, MAXCH);
        for (int n = 0; n < frames; ++n) {
            const int w = (int)(iAbs & MASK);
            float m = 0.f;
            for (int c = 0; c < nch; ++c) {
                in[c][w] = inputs[c][n];
                m += inputs[c][n];
            }
            mono[w] = m / (float)nch;
            ++iAbs;

            while ((int64_t)nextHop * H + spanHalf <= iAbs)
                computeHop(nextHop++);
            placeMarks();
            const int64_t outPos = iAbs - 1 - L;   // retraso exacto = L muestras
            while (nextS <= outPos + Tmax + 1)
                placeGrain(nch);

            for (int c = 0; c < nch; ++c) {
                float y = 0.f, dry = 0.f;
                if (outPos >= 0) {
                    const int o = (int)(outPos & MASK);
                    const float nm = norm[o];
                    y = nm > 1e-4f ? acc[c][o] / std::max(nm, 0.35f) : 0.f;
#ifdef MT_DEBUG3
                    if (outPos > (int64_t)(0.7428 * sr) && outPos < (int64_t)(0.7432 * sr))
                        std::fprintf(stderr, "out=%.5f norm=%.3f acc=%.3f y=%.3f\n", outPos / sr, nm, acc[c][o], y);
#endif
                    dry = in[c][o];
                    acc[c][o] = 0.f;
                }
                outputs[c][n] = p.mix * y + (1.f - p.mix) * dry;
            }
            if (outPos >= 0)
                norm[(int)(outPos & MASK)] = 0.f;
        }
    }

    // informacion para mostrar
    float lastDetectedMidi = 0.f, lastTargetMidi = 0.f;
    int appliedOctave() const { return p.autoOctave ? octK : 0; }

private:
    double sr = 48000.0;
    int D = 2, H = 256, Tmax = 960, tauMaxDec = 500, wDec = 500, spanHalf = 1000, L = 2600;
    float in[MAXCH][N] = {}, acc[MAXCH][N] = {}, mono[N] = {}, norm[N] = {};
    float hopPeriod[NH] = {}, hopRatio[NH] = {};
    std::vector<float> dec, diff, hannTab;
    int64_t iAbs = 0;
    int64_t nextHop = 0;

    // marcas de pulso (analisis)
    static constexpr int NM = 4096;
    int64_t marks[NM] = {};
    int64_t markCount = 0;
    int64_t lastMark = 0;
    bool markVoiced = false;
    int64_t nextS = 0;

    // MIDI
    static constexpr int MAXEV = 1024;
    Event ev[MAXEV];
    int evHead = 0, evCount = 0;
    bool held[128] = {};
    int heldOrder[128] = {};
    int heldOrderN = 0;
    int lastNote = -1;

    // expresion MIDI
    float glideFrom = 0.f;      // nota (con decimales) desde la que se desliza
    int64_t glideStart = 0;     // muestra en que empieza el slide
    int64_t glideDur = 0;       // duracion del slide en muestras (0 = salto)
    float curBase = -1.f;       // ultima nota (con decimales) usada
    float bendSemis = 0.f;      // pitch bend actual en semitonos
    float modDepth = 0.f;       // rueda de modulacion 0..1
    bool portaOn = false;       // CC65
    float portaMs = 0.f;        // CC5
    int rpnMsb = 127, rpnLsb = 127;
    float rpnRange = -1.f;      // rango de pitch bend recibido por RPN 0
    double vibPhase = 0.0;

    // estado del afinado
    int octK = 0; bool octInit = false; int octBad = 0;
    static constexpr int OCT_LEARN = 12;     // ~70 ms de voz para decidir la octava
    float octSamples[OCT_LEARN] = {};
    int octN = 0;
    int voicedRun = 0;
    float voiceCenter = 0.f, midiCenter = 0.f;  // registro general (promedios largos)
    int octOff = 0;                             // tiempo que el registro lleva fuera de la octava actual
    int octVoiced = 0;                          // hops con voz desde el inicio (fase de ajuste)
    bool prevVoiced = false;
    float sm = 0.f, center = 0.f;
    int prevNoteForCenter = -2;
    float pHist[2] = {};

    static float midiOf(float hz) { return 69.f + 12.f * std::log2(hz / 440.f); }

    float periodAt(int64_t s) const
    {
        if (s < 0) return 0.f;
        int64_t h = (s + H / 2) / H;
        if (h >= nextHop) h = nextHop - 1;
        if (h < 0) return 0.f;
        return hopPeriod[h % NH];
    }

    float ratioAt(int64_t s) const
    {
        if (s < 0) return 1.f;
        int64_t h = s / H;
        if (h + 1 >= nextHop) return hopRatio[std::max<int64_t>(0, nextHop - 1) % NH];
        const float f = (float)(s - h * H) / (float)H;
        return hopRatio[h % NH] * (1.f - f) + hopRatio[(h + 1) % NH] * f;
    }

    // ---- notas MIDI ----
    // nota (con decimales) en el instante t, siguiendo el slide si lo hay
    float baseAt(int64_t t, int target) const
    {
        if (target < 0) return -1.f;
        if (glideDur > 0 && t < glideStart + glideDur && t >= glideStart) {
            const float f = (float)(t - glideStart) / (float)glideDur;
            const float c = 0.5f - 0.5f * std::cos((float)M_PI * f);  // curva suave
            return glideFrom + ((float)target - glideFrom) * c;
        }
        return (float)target;
    }

    void startGlideIfSlide(const Event& e, bool overlapped, int newTarget)
    {
        const bool slide = (overlapped && p.slideOverlap) || portaOn;
        const float from = curBase >= 0.f ? baseAt(e.time, (int)std::lround(curBase)) : -1.f;
        if (slide && from >= 0.f && newTarget >= 0) {
            const float ms = portaOn && portaMs > 0.f ? portaMs : p.slideMs;
            glideFrom = from;
            glideStart = e.time;
            glideDur = (int64_t)(std::max(0.f, ms) * 0.001 * sr);
        } else {
            glideDur = 0;
        }
    }

    void applyEvent(const Event& e)
    {
        const uint8_t type = e.status & 0xF0;
        if (type == 0x90 && e.data2 > 0) {
            const int nt = e.data1 & 127;
            const bool overlapped = heldOrderN > 0;   // otra nota sigue sonando: es un slide/legato
            if (!held[nt]) {
                held[nt] = true;
                heldOrder[heldOrderN++] = nt;
            }
            lastNote = nt;
            startGlideIfSlide(e, overlapped, nt);
        } else if (type == 0x80 || (type == 0x90 && e.data2 == 0)) {
            const int nt = e.data1 & 127;
            if (held[nt]) {
                const bool wasTop = heldOrderN > 0 && heldOrder[heldOrderN - 1] == nt;
                held[nt] = false;
                int k = 0;
                for (int i = 0; i < heldOrderN; ++i)
                    if (heldOrder[i] != nt) heldOrder[k++] = heldOrder[i];
                heldOrderN = k;
                if (heldOrderN > 0) {
                    lastNote = heldOrder[heldOrderN - 1]; // legato: vuelve a la anterior
                    if (wasTop) startGlideIfSlide(e, true, lastNote);
                }
            }
        } else if (type == 0xE0) {                       // pitch bend
            const int v = ((int)(e.data2 & 127) << 7 | (e.data1 & 127)) - 8192;
            const float range = rpnRange > 0.f ? rpnRange : p.bendRange;
            bendSemis = (float)v / (v >= 0 ? 8191.f : 8192.f) * range;
        } else if (type == 0xB0) {
            const int cc = e.data1 & 127, val = e.data2 & 127;
            if (cc == 1) modDepth = val / 127.f;                         // rueda de modulacion
            else if (cc == 65) portaOn = val >= 64;                      // portamento on/off
            else if (cc == 5) portaMs = val * 8.f;                       // tiempo de portamento
            else if (cc == 101) rpnMsb = val;
            else if (cc == 100) rpnLsb = val;
            else if (cc == 6 && rpnMsb == 0 && rpnLsb == 0) rpnRange = (float)std::max(1, val); // rango de bend
            else if (cc == 121) { bendSemis = 0.f; modDepth = 0.f; }      // reset controllers
            else if (cc == 123 || cc == 120) {                           // all notes off
                std::fill(std::begin(held), std::end(held), false);
                heldOrderN = 0;
            }
        }
    }

    int currentTarget() const
    {
        if (heldOrderN > 0) return heldOrder[heldOrderN - 1];
        if (p.hold) return lastNote;
        return -1;
    }

    // ---- analisis de un hop: tono detectado y correccion ----
    void computeHop(int64_t h)
    {
        const int64_t t = h * H;
        while (evCount > 0 && ev[evHead].time <= t) {
            applyEvent(ev[evHead]);
            evHead = (evHead + 1) % MAXEV;
            --evCount;
        }

        float period = detect(t);
        const int slot = (int)(h % NH);
        int target = currentTarget();
        if (target >= 0) curBase = baseAt(t, target);
        if (period <= 0.f) {
            hopPeriod[slot] = 0.f;
            hopRatio[slot] = 1.f;
            prevVoiced = false;
            voicedRun = 0;
            return;
        }
        ++voicedRun;
        const float pd = midiOf((float)sr / period);
        lastDetectedMidi = pd;
        hopPeriod[slot] = period;
        if (target < 0 || p.strength <= 0.f || voicedRun < 2) {
            // sin nota, o primer instante de la frase (lectura poco fiable): sin cambios.
            // prevVoiced=false para que la siguiente lectura arranque directo en la nota.
            hopRatio[slot] = 1.f;
            prevVoiced = false;
            lastTargetMidi = 0.f;
            return;
        }

        const float noteF = baseAt(t, target);       // nota con slide
        curBase = noteF;
        const bool gliding = glideDur > 0 && t < glideStart + glideDur;
        float base = noteF + (float)(p.transpose + 12 * p.octave);
        // octava automatica: UNA octava para todo, segun el REGISTRO general de la
        // voz frente al registro general del MIDI (promedios de ~8 s). Una nota
        // aguda de la melodia NO cambia la octava: se canta aguda de verdad.
        if (p.autoOctave) {
            const float hopS = (float)H / (float)sr;
            const float aLong = 1.f - std::exp(-hopS / 8.0f);
            const float d = pd - base;
            if (!octInit) {
                // al empezar: mediana de las primeras lecturas
                octSamples[octN++] = d;
                float tmp[OCT_LEARN];
                std::copy(octSamples, octSamples + octN, tmp);
                std::nth_element(tmp, tmp + octN / 2, tmp + octN);
                octK = (int)std::lround(tmp[octN / 2] / 12.f);
                voiceCenter = pd;
                midiCenter = pd - tmp[octN / 2];
                if (octN >= OCT_LEARN) octInit = true;
            } else {
                ++octVoiced;
                const bool settling = octVoiced * H < sr * 3.0;   // primeros 3 s de voz
                const float a = settling ? 1.f / (float)octVoiced : aLong;  // al inicio: media exacta
                voiceCenter += (pd - voiceCenter) * a;
                midiCenter += (base - midiCenter) * a;
                const float ideal = (voiceCenter - midiCenter) / 12.f;
                if (settling) {
                    // ajuste inicial: se acomoda rapido (con un poco de margen)
                    if (std::fabs(ideal - (float)octK) > 0.6f) octK = (int)std::lround(ideal);
                } else if (std::fabs(ideal - (float)octK) > 1.25f) {
                    // ya bloqueada: solo si TODO el registro queda > 1 octava fuera por 5 s
                    if (++octOff * H > sr * 5.0) {
#ifdef MT_DEBUGOCT
                        std::fprintf(stderr, "cambio octava t=%.2f ideal=%.2f de %d a %ld\n", (double)t / sr, ideal, octK, std::lround(ideal));
#endif
                        octK = (int)std::lround(ideal);
                        octOff = 0;
                    }
                } else {
                    octOff = 0;
                }
            }
            base += 12.f * octK;
        }

        // centro del vibrato (media lenta del tono de la voz en esta nota)
        const float hopSec = (float)H / (float)sr;
        if (!prevVoiced || target != prevNoteForCenter) center = pd;
        else center += (pd - center) * (1.f - std::exp(-hopSec / 0.15f));
        prevNoteForCenter = target;

        const float expr = std::max(-1.0f, std::min(1.0f, pd - center)); // vibrato: max 1 semitono
        const float desired = base + expr * p.vibrato;
        if (!prevVoiced || gliding) sm = desired; // al empezar a cantar o durante un slide: seguir exacto
        else {
            const float tau = std::max(0.f, p.retuneMs) / 1000.f;
            const float a = tau <= 1e-4f ? 1.f : 1.f - std::exp(-hopSec / tau);
            sm += (desired - sm) * a;
        }
        // expresion MIDI encima (sin suavizar, para que el pitch bend y el vibrato
        // de FL se escuchen tal cual)
        vibPhase += 2.0 * M_PI * p.modVibRate * hopSec;
        if (vibPhase > 2.0 * M_PI) vibPhase -= 2.0 * M_PI;
        const float extra = bendSemis + modDepth * p.modVibDepth * (float)std::sin(vibPhase);
        float corr = p.strength * (sm + extra - pd);
        corr = std::max(-24.f, std::min(24.f, corr));
        hopRatio[slot] = std::pow(2.f, corr / 12.f);
        lastTargetMidi = sm + extra;
#ifdef MT_DEBUG
        std::fprintf(stderr, "t=%.3f det=%.2f nota=%d k=%d obj=%.2f corr=%.2f\n", (double)t / sr, pd, target, octK, sm, corr);
#endif
        prevVoiced = true;
    }

    // YIN sobre la senal diezmada alrededor del instante t. Devuelve el periodo
    // en muestras (0 = sin tono / silencio).
    float detect(int64_t t)
    {
        const int nd = wDec + tauMaxDec;
        int64_t start = t - (int64_t)(nd * D) / 2;
        double energy = 0.0;
        for (int j = 0; j < nd; ++j) {
            float s = 0.f;
            for (int k = 0; k < D; ++k)
                s += mono[(int)((start + (int64_t)j * D + k) & MASK)];
            s /= (float)D;
            dec[j] = s;
            energy += (double)s * s;
        }
        const float rmsDb = 10.f * (float)std::log10(energy / nd + 1e-12);
        if (rmsDb < p.gateDb) return 0.f;

        const double srd = sr / D;
        const int tauMin = std::max(2, (int)std::floor(srd / std::max(100.f, p.fmaxHz)));
        const int tauMaxU = std::min(tauMaxDec - 1, (int)std::ceil(srd / std::max(FMIN_ABS, p.fminHz)));
        if (tauMaxU <= tauMin + 2) return 0.f;

        diff[0] = 1.f;
        double run = 0.0;
        for (int tau = 1; tau <= tauMaxU + 1; ++tau) {
            float d = 0.f;
            const float* a = dec.data();
            const float* b = dec.data() + tau;
            for (int j = 0; j < wDec; ++j) {
                const float x = a[j] - b[j];
                d += x * x;
            }
            run += d;
            diff[tau] = run > 0 ? (float)(d * tau / run) : 1.f;
        }
        int best = -1;
        for (int tau = tauMin; tau <= tauMaxU; ++tau) {
            if (diff[tau] < 0.12f) {
                while (tau + 1 <= tauMaxU && diff[tau + 1] < diff[tau]) ++tau;
                best = tau;
                break;
            }
        }
        if (best < 0) {
            float mv = 1e9f;
            for (int tau = tauMin; tau <= tauMaxU; ++tau)
                if (diff[tau] < mv) { mv = diff[tau]; best = tau; }
            if (mv > 0.3f) return 0.f;
        }
        float tr = (float)best;
        if (best > 1 && best < tauMaxU) {
            const float y0 = diff[best - 1], y1 = diff[best], y2 = diff[best + 1];
            const float den = y0 - 2 * y1 + y2;
            if (std::fabs(den) > 1e-9f) tr += 0.5f * (y0 - y2) / den;
        }
        float per = tr * D;
        // mediana de 3 para evitar saltos de octava sueltos
        const float a = pHist[0], b = pHist[1];
        pHist[0] = pHist[1];
        pHist[1] = per;
        if (a > 0 && b > 0) {
            float m = std::max(std::min(a, b), std::min(std::max(a, b), per));
            if (std::fabs(per - m) / m > 0.3f) per = m;
        }
        return per;
    }

    // marcas de pulso: un pico por periodo, siguiendo la forma de onda
    void placeMarks()
    {
        for (;;) {
            const int64_t known = nextHop * H - H;  // hasta donde hay tono calculado
            float T = periodAt(lastMark);
            if (lastMark >= known) return;
            if (T <= 0.f) { lastMark += H / 2; markVoiced = false; continue; }
            const int Ti = (int)std::lround(T);
            const int64_t nominal = lastMark + Ti;
            const int dev = std::max(2, Ti / 4);
            const int halfC = std::max(8, Ti / 2);
            if (nominal + dev + halfC + 2 >= iAbs) return;
            int64_t bi = nominal;
            if (!markVoiced) {
                // primer pulso de la frase: el pico mas alto del periodo
                float bv = -1e9f;
                for (int64_t s = nominal - dev; s <= nominal + dev; ++s) {
                    const float v = mono[(int)(s & MASK)];
                    if (v > bv) { bv = v; bi = s; }
                }
            } else {
                // siguientes: el desplazamiento que mejor se parece al pulso anterior
                // (asi todas las marcas caen en la misma fase de la onda)
                double bc = -1e30;
                for (int dlt = -dev; dlt <= dev; ++dlt) {
                    const int64_t c = nominal + dlt;
                    double sum = 0.0;
                    for (int k = -halfC; k <= halfC; k += 2)
                        sum += (double)mono[(int)((lastMark + k) & MASK)] * mono[(int)((c + k) & MASK)];
                    if (sum > bc) { bc = sum; bi = c; }
                }
            }
            lastMark = bi;
            markVoiced = true;
            marks[markCount % NM] = bi;
            ++markCount;
        }
    }

    int64_t nearestMark(int64_t s, float T) const
    {
        // busqueda binaria en las marcas recientes (estan ordenadas)
        int64_t lo = std::max<int64_t>(0, markCount - NM + 1), hi = markCount - 1;
        if (hi < lo) return -1;
        while (lo < hi) {
            const int64_t mid = (lo + hi) / 2;
            if (marks[mid % NM] < s) lo = mid + 1; else hi = mid;
        }
        int64_t best = marks[lo % NM];
        if (lo > 0 && lo - 1 >= markCount - NM + 1) {
            const int64_t prev = marks[(lo - 1) % NM];
            if (std::llabs(prev - s) < std::llabs(best - s)) best = prev;
        }
        if (std::llabs(best - s) > (int64_t)T) return -1;
        return best;
    }

    inline float hann(int k, int half) const
    {
        // k en [-half, half]
        const float x = (float)(k + half) / (float)(2 * half) * 4096.f;
        const int i = (int)x;
        if (i >= 4096) return 0.f;
        const float f = x - (float)i;
        return hannTab[i] * (1.f - f) + hannTab[i + 1] * f;
    }

    void placeGrain(int nch)
    {
        const float T = periodAt(nextS);
        const float r = ratioAt(nextS);
        int64_t src = -1;
        int half;
        float step;
        if (T > 0.f) src = nearestMark(nextS, T);
        if (src < 0) {
            // sin tono: copia limpia (solapado al 50%, suma exacta)
            half = H;
            src = nextS;
            step = (float)half;
        } else {
            half = (int)std::lround(T);
            step = std::max(8.f, T / std::max(0.25f, std::min(4.f, r)));
        }
#ifdef MT_DEBUG2
        if (nextS > (int64_t)(0.735 * sr) && nextS < (int64_t)(0.75 * sr))
            std::fprintf(stderr, "grano s=%.4f T=%.1f r=%.3f src=%.4f half=%d step=%.1f\n", nextS / sr, T, r, src / sr, half, step);
#endif
        for (int k = -half; k <= half; ++k) {
            if (nextS + k < 0) continue;   // antes del inicio: no escribir (evita basura al dar la vuelta)
            const float w = hann(k, half);
            if (w <= 0.f) continue;
            const int o = (int)((nextS + k) & MASK);
            const int si = (int)((src + k) & MASK);
            for (int c = 0; c < nch; ++c)
                acc[c][o] += in[c][si] * w;
            norm[o] += w;
        }
        nextS += (int64_t)std::lround(step);
    }
};

} // namespace mt
